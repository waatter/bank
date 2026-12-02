"""No live traffic: reuse discovery, keep fresh data, and bound concurrent reads."""
import collections
import threading
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

from backend.integrations import MarketMCP
from backend.market_requests import TurnMarketRequests
from backend.market_runtime import CURRENT_MARKET_RUNTIME,MarketTurnRuntime
from backend.service import BankError


class RuntimeTests(unittest.TestCase):
    def test_wind_fund_metric_queries_really_overlap_and_keep_their_fields(self):
        from backend.integrations import Integrations
        from backend.market_evidence import normalize_market_data
        from tests.test_provider_capabilities import ProviderTransport
        barrier=threading.Barrier(3)
        class ParallelProvider(ProviderTransport):
            def __call__(self,url,headers,payload,expected):
                if payload['method']=='tools/call' and payload['params']['name'] in {'get_fund_info','get_fund_performance','get_fund_holders'}:
                    barrier.wait(3)
                return super().__call__(url,headers,payload,expected)
        with tempfile.TemporaryDirectory() as directory:
            integration=Integrations(directory,ParallelProvider())
            ident=integration.save_market('owner',{'type':'api','provider':'wind','apiKey':'TEST_ONLY'})['markets'][0]['id']
            request=TurnMarketRequests(integration,'owner')
            result=request(ident,'products','中国芯片ETF 名称、费率、规模和收益；最多3只。')
            fund=normalize_market_data(result['data'])['products'][0]
            self.assertEqual((fund['nav'],fund['fee'],fund['size']),(1.23,'0 %','12 亿元'))
            self.assertEqual(request.runtime.stats()['toolRequests'],4)

    def test_parallel_questions_share_discovery_only_and_fresh_turn_rediscovers(self):
        calls=[];guard=threading.Lock()
        def transport(url,headers,payload,expected):
            with guard:calls.append((payload['method'],expected,headers.get('Authorization')))
            method=payload['method']
            if method=='initialize':result={'protocolVersion':'2025-11-25'}
            elif method=='notifications/initialized':return {},'session'
            elif method=='tools/list':result={'tools':[{'name':'read_quote','annotations':{'readOnlyHint':True},'inputSchema':{'required':['query']}}]}
            else:result={'structuredContent':{'price':100,'query':payload['params']['arguments']['query']}}
            return {'id':expected,'result':result},'session'
        class Source:
            def market_request(self,user,source,purpose,query):
                client=MarketMCP({'url':'https://example.test/mcp','token':'TEST_KEY'},transport)
                return client.query({'name':'read_quote','queryKey':'query'},query)
        request=TurnMarketRequests(Source(),'owner')
        with ThreadPoolExecutor(3) as pool:
            results=list(pool.map(lambda q:request('s','quotes',q),['one','two','three']))
        counts=collections.Counter(c[0] for c in calls)
        self.assertEqual(counts,{'initialize':1,'notifications/initialized':1,'tools/list':1,'tools/call':3})
        self.assertEqual([r['structuredContent']['query'] for r in results],['one','two','three'])
        ids=[c[1] for c in calls if c[1] is not None];self.assertEqual(len(ids),len(set(ids)))
        self.assertEqual(request.runtime.stats()['discoveryReuses'],6)
        TurnMarketRequests(Source(),'owner')('s','quotes','one')
        self.assertEqual(sum(c[0]=='initialize' for c in calls),2)
        self.assertIsNone(CURRENT_MARKET_RUNTIME.get())

    def test_discovery_isolated_by_credential_and_wrong_wire_reply_is_rejected(self):
        runtime=MarketTurnRuntime();calls=[]
        def transport(url,headers,payload,expected):
            calls.append(headers['Authorization'])
            return {'id':expected,'result':{'tools':[]}},None
        payload={'method':'tools/list','params':{},'id':1}
        for secret in ('first','second','first'):
            runtime.request(transport,'https://example.test/mcp',{'Authorization':secret},payload,1)
        self.assertEqual(calls,['first','second'])
        def wrong(url,headers,payload,expected):return {'id':999,'result':{}},None
        with self.assertRaises(BankError):runtime.request(wrong,'https://example.test/mcp',{},payload,1)

    def test_shared_client_handles_out_of_order_replies_during_parallel_reads(self):
        release=threading.Event();started=threading.Event()
        def transport(url,headers,payload,expected):
            if payload['params']['arguments']['query']=='first':
                started.set();self.assertTrue(release.wait(2))
            else:release.set()
            return {'id':expected,'result':{'query':payload['params']['arguments']['query']}},None
        client=MarketMCP({'url':'https://example.test/mcp'},transport)
        with ThreadPoolExecutor(2) as pool:
            first=pool.submit(client.rpc,'tools/call',{'name':'read','arguments':{'query':'first'}})
            self.assertTrue(started.wait(1))
            second=pool.submit(client.rpc,'tools/call',{'name':'read','arguments':{'query':'second'}})
            self.assertEqual(second.result()['query'],'second');self.assertEqual(first.result()['query'],'first')

    def test_independent_supplements_overlap_with_network_cap(self):
        runtime=MarketTurnRuntime();barrier=threading.Barrier(3);guard=threading.Lock();active=0;maximum=0
        def transport(url,headers,payload,expected):
            nonlocal active,maximum
            with guard:active+=1;maximum=max(maximum,active)
            barrier.wait(2)
            with guard:active-=1
            return {'id':expected,'result':{}},None
        token=CURRENT_MARKET_RUNTIME.set(runtime)
        try:
            def read():
                return MarketMCP({'url':'https://example.test/mcp'},transport).rpc('tools/call',{'name':'read'})
            self.assertEqual(len(runtime.independent([read,read,read])),3)
        finally:CURRENT_MARKET_RUNTIME.reset(token)
        self.assertEqual(maximum,3)

if __name__=='__main__':unittest.main()
