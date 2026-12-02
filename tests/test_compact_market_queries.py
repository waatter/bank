"""Compact provider requests, bounded replies, and per-turn deduplication."""
import copy
import io
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock,patch

from backend.integrations import _post,LIMIT,ANALYTICAL_RESPONSE_LIMIT,TerminalMarket
from backend.ifind_market import IfindMarket
from backend.market_requests import TurnMarketRequests,missing_product_fields
from backend.market_requests import narrow_result_query
from backend.market_semantics import validate_understanding,compile_understanding
from backend.provider_routes import EASTMONEY_URL,question_arguments
from backend.service import BankError
from tests.test_vendor_formats import ifind
from tests.test_market_semantics import meaning,SemanticPlanner,ResearchSources
from backend.market_assistant import answer_market


class Reply:
    status=200
    def __init__(self,raw,sse=False):self.stream=io.BytesIO(raw);self.sse=sse;self.requested=[]
    def getheader(self,key):return 'text/event-stream' if key=='Content-Type' and self.sse else None
    def read(self,size):self.requested.append(size);return self.stream.read(size)
    def readline(self,size):self.requested.append(size);return self.stream.readline(size)


class CompactQueryTests(unittest.TestCase):
    def test_information_coverage_distinguishes_not_queried_and_missing(self):
        from backend.market_requests import information_coverage
        entry={'normalized':{'quotes':[{'symbol':'TEST','price':100,'pe':18}],'news':[]}}
        product={'name':'测试ETF','symbol':'FUND','fee':'','size':'','liquidity':''}
        fast=information_coverage([entry],[product],[{'purpose':'quotes','query':'市盈率'},{'purpose':'products','query':'仅名称代码'}])
        states={row['label']:row['status'] for row in fast}
        self.assertEqual(states['估值 PE'],'已取得');self.assertEqual(states['产品费率'],'未查询')
        deep=information_coverage([entry],[product],[{'purpose':'products','query':'费率、规模、收益'}])
        states={row['label']:row['status'] for row in deep}
        self.assertEqual(states['产品费率'],'未取得');self.assertEqual(states['规模或成交'],'未取得')

    def test_semiconductor_overview_retains_directions_with_short_requests_and_one_fund_search_per_market(self):
        concepts=[{'label':label,'terms':terms,'relation':'subtheme'} for label,terms in [
            ('半导体设备与材料',['半导体设备','晶圆制造设备','光刻机','半导体材料']),
            ('芯片设计与算力芯片',['芯片设计','GPU','AI芯片','CPU']),
            ('晶圆制造与封测',['晶圆代工','先进制程','封装测试','IDM']),
            ('半导体行业景气与政策',['半导体周期','库存周期','出口管制','产业政策'])]]
        raw=meaning('中美半导体行业行情与投资机会',concepts,metrics=['涨跌幅','估值','营收增速','毛利率','资本开支','库存周转'])
        text='中美半导体行情如何？有什么投资建议吗？'
        plan=compile_understanding(validate_understanding(raw,text),text)
        self.assertEqual(len(plan['tasks']),10)
        self.assertEqual(len(plan['interpretation']['concepts']),4)
        self.assertTrue(all(len(t['query'])<110 for t in plan['tasks']))
        self.assertFalse(any('库存周转' in t['query'] for t in plan['tasks']))
        for region in ('美国','中国A股'):
            self.assertEqual(len([t for t in plan['tasks'] if t['purpose']=='products' and region in t['query']]),1)
        events=[];sources=ResearchSources(events)
        result=answer_market(sources,'u',text,[],SemanticPlanner(raw,events))
        self.assertLessEqual(len(sources.queries),12)
        self.assertEqual(len(result['marketResearch']['coverage']),10)
        self.assertEqual(events.count('understand'),1);self.assertEqual(events.count('answer'),1)

    def test_explicit_metrics_and_historical_constraints_are_not_trimmed_to_make_requests_short(self):
        text='分析美国半导体2024-01-01至2024-03-01行情，同时比较营收、毛利率和资本开支'
        raw=meaning(regions=['us'])
        plan=compile_understanding(validate_understanding(raw,text),text)
        queries=' '.join(t['query'] for t in plan['tasks'] if t['purpose']=='quotes')
        for field in ('营收','毛利率','资本开支','2024-01-01','2024-03-01'):self.assertIn(field,queries)

    def test_row_caps_use_only_advertised_contract_fields_and_respect_schema_bounds(self):
        tool={'name':'mx_finance_search_news','inputSchema':{'properties':{
            'query':{'type':'string'},'size':{'type':'integer','minimum':1,'maximum':20},
            'chunkType':{'type':'string','enum':['doc','chunk']}},'required':['query']}}
        result=question_arguments(tool,'半导体新闻 最多5条摘要')
        self.assertEqual(result,{'query':'半导体新闻 最多5条摘要','size':5,'chunkType':'chunk'})
        plain=copy.deepcopy(tool);plain['inputSchema']['properties'].pop('size')
        self.assertNotIn('size',question_arguments(plain,'最多5条摘要'))
        tool['inputSchema']['properties']['size']['maximum']=2
        self.assertEqual(question_arguments(tool,'最多5条摘要')['size'],2)
        self.assertNotIn('size',question_arguments(tool,'查询2024年全部新闻'))

    def test_official_analytical_replies_between_one_and_four_mb_remain_complete_json(self):
        raw=json.dumps({'id':1,'result':{'content':[{'type':'text','text':'x'*(LIMIT+128)}]}}).encode()
        for sse in (False,True):
            body=b'data: '+raw+b'\n\n' if sse else raw
            reply=Reply(body,sse);connection=MagicMock();connection.getresponse.return_value=reply
            with patch('backend.integrations._public_connection',return_value=(connection,'/mcp')):
                result,_=_post(EASTMONEY_URL,{}, {'method':'tools/call'},1)
            self.assertEqual(len(result['result']['content'][0]['text']),LIMIT+128)
            self.assertEqual(reply.requested[0],ANALYTICAL_RESPONSE_LIMIT+1)
            connection.close.assert_called_once()

    def test_custom_and_official_responses_still_have_hard_byte_limits(self):
        for url,size in [('https://custom.example/mcp',LIMIT),(EASTMONEY_URL,ANALYTICAL_RESPONSE_LIMIT)]:
            reply=Reply(b'x'*(size+32));connection=MagicMock();connection.getresponse.return_value=reply
            with patch('backend.integrations._public_connection',return_value=(connection,'/mcp')):
                with self.assertRaises(BankError) as error:_post(url,{}, {'method':'tools/call'},1)
            self.assertEqual(error.exception.code,'MCP_RESPONSE_TOO_LARGE')
            self.assertEqual(reply.requested,[size+1]);connection.close.assert_called_once()

    def test_oversize_reply_is_retried_once_with_fewer_rows_and_success_stops_other_tools(self):
        for provider in ('eastmoney','ifind'):
            calls=[]
            def transport(url,headers,payload,expected):
                method=payload['method']
                if method=='initialize':result={'protocolVersion':'2025-11-25'}
                elif method=='notifications/initialized':return {},None
                elif method=='tools/list':
                    names=['fund_data'] if provider=='ifind' else ['mx_us_finance_data','mx_fund_finance_data','mx_comprehensive_finance_data']
                    result={'tools':[{'name':n,'description':'金融数据查询','inputSchema':{'properties':{
                        'query':{'type':'string'},'limit':{'type':'integer','minimum':1}},'required':['query']}} for n in names]}
                else:
                    args=payload['params']['arguments'];calls.append(args)
                    if len(calls)==1:raise BankError(502,'MCP_RESPONSE_TOO_LARGE','返回内容过大')
                    result=ifind('|基金代码|基金名称|跟踪指数名称|\n|---|---|---|\n|SMH.O|测试半导体ETF|半导体指数|')
                return {'id':expected,'result':result},None
            adapter=IfindMarket({'apiKey':'TEST'},transport) if provider=='ifind' else TerminalMarket({'provider':provider,'apiKey':'TEST'},transport)
            result=adapter.query({'_purpose':'products'},'美国半导体ETF 名称代码 最多5只')
            self.assertEqual(len(calls),2)
            self.assertEqual(calls[0]['limit'],5);self.assertEqual(calls[1]['limit'],3)
            self.assertTrue(any(o['status']=='recovered' for o in result['toolOutcomes']))
            self.assertFalse(result['structuredContent']['notice'])

    def test_turn_cache_deduplicates_inflight_requests_but_not_a_fresh_question(self):
        calls=[];started=threading.Event();release=threading.Event()
        class Source:
            def market_request(self,user,source,purpose,query):
                calls.append((user,source,purpose,query));started.set();release.wait(2)
                return {'data':{'price':1},'source':source}
        source=Source();request=TurnMarketRequests(source,'u')
        with ThreadPoolExecutor(3) as pool:
            futures=[pool.submit(request,'a','products','同一基金代码') for _ in range(3)]
            self.assertTrue(started.wait(1));release.set()
            self.assertEqual([f.result() for f in futures],[{'data':{'price':1},'source':'a'}]*3)
        self.assertEqual(len(calls),1)
        request('b','products','同一基金代码');self.assertEqual(len(calls),2)
        TurnMarketRequests(source,'u')('a','products','同一基金代码');self.assertEqual(len(calls),3)
        TurnMarketRequests(source,'other')('a','products','同一基金代码');self.assertEqual(calls[-1][0],'other')

    def test_complete_product_data_does_not_trigger_a_full_metrics_followup(self):
        product={'price':10,'nav':9,'fee':'0.2%','size':'10亿元','currency':'CNY'}
        self.assertEqual(missing_product_fields([product],'有哪些投资参考'),[])
        self.assertEqual(missing_product_fields([{}],'只要基金名称和代码'),[])
        missing=missing_product_fields([{'nav':9}],'比较费率与近1月收益')
        self.assertIn('费率',missing);self.assertIn('近1月收益',missing)
        self.assertNotIn('单位净值',missing)

    def test_resizing_never_increases_an_existing_one_or_two_row_limit(self):
        self.assertIn('最多1',narrow_result_query('美国基金 最多2只','products'))
        self.assertIsNone(narrow_result_query('美国基金 最多1只','products'))

    def test_broad_quotes_screen_once_then_query_only_source_confirmed_codes(self):
        calls=[]
        def transport(url,headers,payload,expected):
            method=payload['method']
            if method=='initialize':result={'protocolVersion':'2025-11-25'}
            elif method=='notifications/initialized':return {},None
            elif method=='tools/list':result={'tools':[{'name':n,'inputSchema':{'properties':{'query':{'type':'string'}},'required':['query']}} for n in ['mx_stocks_screener','mx_us_finance_data','mx_comprehensive_finance_data']]}
            else:
                name=payload['params']['name'];q=payload['params']['arguments']['query'];calls.append((name,q))
                if name=='mx_stocks_screener':result=ifind('|证券代码|证券简称|\n|---|---|\n|STOR.O|测试储能公司|')
                else:
                    self.assertIn('STOR.O',q)
                    result=ifind('|证券代码|证券简称|收盘价|日期|\n|---|---|---|---|\n|STOR.O|测试储能公司|100|20261128|')
            return {'id':expected,'result':result},None
        result=TerminalMarket({'provider':'eastmoney','apiKey':'TEST'},transport).query({'_purpose':'quotes'},'美国 储能 收盘价、涨跌幅；最多5个相关标的')
        self.assertEqual(len(calls),2)
        self.assertEqual([n for n,q in calls],['mx_stocks_screener','mx_us_finance_data'])
        self.assertEqual(result['retrievalScope'],'resolved_samples')


if __name__=='__main__':unittest.main()
