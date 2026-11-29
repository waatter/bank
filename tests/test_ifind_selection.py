"""iFinD portal credential contract and shared, account-scoped source choice."""
import tempfile
import unittest

from backend.integrations import Integrations
from backend.market_evidence import normalize_market_data
from backend.provider_routes import IFIND_URLS
from backend.service import BankError
from tests import test_market_assistant as http_fixtures
from tests.test_provider_capabilities import ProviderTransport


class IfindTransport:
    def __init__(self):self.calls=[];self.denied=False
    def __call__(self,url,headers,payload,expected):
        self.calls.append((url,headers,payload))
        if self.denied:raise BankError(502,'MCP_ACCESS_DENIED','iFinD Key 未授权')
        if payload['method']=='initialize':raise AssertionError('Official portal uses stateless MCP')
        if payload['method']=='tools/list':
            names=['stock_data','global_stock_data','fund_data','index_data','bond_data','edb_data','futures_data','news_search']
            tools=[{'name':n,'description':'金融数据查询','inputSchema':{'type':'object','properties':{'query':{'type':'string'}},'required':['query']}}
                   for n in names]
            tools+=[{'name':'execute_fund_trade','annotations':{'readOnlyHint':True},'inputSchema':{'properties':{'query':{'type':'string'}}}},
                    {'name':'get_watchlist','annotations':{'destructiveHint':True},'inputSchema':{'properties':{'query':{'type':'string'}}}}]
            result={'tools':tools}
        elif payload['method']=='tools/call':
            name=payload['params']['name']
            if name=='fund_data':result={'structuredContent':{'基金代码':'TEST-FUND','基金名称':'测试芯片ETF','单位净值':1.1,'净值日期':'20261127'}}
            elif name=='index_data':result={'structuredContent':{'symbol':'TEST.GI','name':'测试行业指数','price':100,'currency':'USD','交易时间':'2026-11-27'}}
            elif name=='news_search':result={'structuredContent':{'title':'测试芯片资讯','summary':'测试资料','url':'https://example.com/test-news'}}
            else:result={'structuredContent':{'symbol':'NVDA','name':'测试股票','price':100,'currency':'USD','交易时间':'2026-11-27'}}
        else:raise AssertionError(payload['method'])
        return {'id':expected,'result':result},None


class IfindPresetTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.transport=IfindTransport()
        self.integrations=Integrations(self.temp.name,self.transport)
        self.saved=self.integrations.save_market('a',{'type':'api','provider':'ifind','apiKey':'PRIVATE_IFIND_PORTAL_KEY'})
        self.ident=self.saved['markets'][0]['id']
    def tearDown(self):self.temp.cleanup()
    def names(self):return [c[2]['params']['name'] for c in self.transport.calls if c[2]['method']=='tools/call']

    def test_key_only_configuration_presets_every_query_purpose_without_advanced_fields(self):
        source=self.saved['markets'][0]
        self.assertEqual(set(source['api']),{'news','quotes','products'})
        self.assertTrue(all(b['url']==IFIND_URLS['finance'] for b in source['api'].values()))
        self.assertEqual((source['authMode'],source['keyName']),('header','Authorization'))
        result=self.integrations.market_request('a',self.ident,'quotes','美国 NVDA 行情')
        self.assertEqual(self.names(),['global_stock_data'])
        self.assertTrue(normalize_market_data(result['data'])['quotes'])
        for url,headers,payload in self.transport.calls:
            self.assertEqual(url,IFIND_URLS['finance'])
            self.assertEqual(headers['Authorization'],'PRIVATE_IFIND_PORTAL_KEY')
        self.assertNotIn('PRIVATE_IFIND_PORTAL_KEY',str(result)+str(self.saved))

    def test_discovery_returns_financial_modules_and_blocks_mutating_tools(self):
        result=self.integrations.market_request('a',self.ident)
        self.assertEqual(len(result['tools']),8)
        self.assertNotIn('execute_fund_trade',str(result))
        self.assertFalse(self.names())

    def test_stock_fund_index_edb_and_news_questions_choose_respective_tools(self):
        for purpose,query,expected in [('quotes','中国A股股票行情','stock_data'),('products','芯片ETF基金','fund_data'),
            ('quotes','半导体行业指数','index_data'),('quotes','黄金与利率','edb_data'),('news','半导体新闻','news_search'),
            ('quotes','黄金期货主力合约','futures_data')]:
            before=len(self.names());self.integrations.market_request('a',self.ident,purpose,query)
            self.assertEqual(self.names()[before:],[expected])

    def test_auth_failure_is_clear_and_does_not_retry_all_domains(self):
        self.transport.denied=True
        with self.assertRaises(BankError) as error:self.integrations.market_request('a',self.ident,'quotes','NVDA')
        self.assertEqual(error.exception.code,'MCP_ACCESS_DENIED');self.assertEqual(len(self.transport.calls),1)

    def test_legacy_custom_ifind_rest_configuration_is_preserved(self):
        calls=[]
        integrations=Integrations(self.temp.name,api_post_transport=lambda u,h,p:(calls.append((u,h,p)) or {'data':{'price':10,'symbol':'TEST'}}))
        source=integrations.save_market('legacy',{'type':'api','provider':'ifind','apiKey':'LEGACY_ACCESS_TOKEN','authMode':'header','keyName':'access_token',
            'api':{'quotes':{'url':'https://quantapi.51ifind.com/api/test','method':'POST','queryKey':'codes','arguments':{}}}})['markets'][0]
        integrations.market_request('legacy',source['id'],'quotes','600519.SH')
        self.assertEqual(calls[0][1]['access_token'],'LEGACY_ACCESS_TOKEN')


class SharedSelectionHTTPTests(unittest.TestCase):
    setUp=http_fixtures.MarketDialogueHTTPTests.setUp
    tearDown=http_fixtures.MarketDialogueHTTPTests.tearDown
    call=http_fixtures.MarketDialogueHTTPTests.call

    def prepare(self):
        owner=self.call('POST','/api/sessions',{'persona':'C'})[1]
        token=owner['token']
        self.call('PUT','/api/profile',{**owner['snapshot']['profile'],'readConsent':True},token)
        self.server.integrations=Integrations(self.temp.name,bank=self.server.service)
        self.provider=ProviderTransport();self.ifind=IfindTransport()
        self.server.integrations.transport=lambda url,*args:self.ifind(url,*args) if url in IFIND_URLS.values() else self.provider(url,*args)
        sources={}
        for provider in ('wind','eastmoney','ifind'):
            status,value=self.call('POST','/api/integrations/markets',{'type':'api','provider':provider,'apiKey':'PRIVATE_'+provider,'name':'测试-'+provider},token)
            self.assertEqual(status,200)
            sources[provider]=next(s['id'] for s in value['markets'] if s['provider']==provider)
        return owner,token,sources

    def select(self,token,ident):
        status,value=self.call('POST','/api/integrations/selection',{'sourceId':ident},token)
        self.assertEqual(status,200);self.assertEqual(value['selection']['sourceId'],ident)
        return value

    def test_bank_and_finance_follow_shared_selection_even_in_existing_conversation(self):
        _,token,sources=self.prepare()
        self.select(token,sources['wind'])
        status,first=self.call('POST','/api/agent',{'message':'NVDA 最新股票行情','requestKey':'bank-wind'},token)
        self.assertEqual(status,200)
        self.assertEqual({e['sourceId'] for e in first['marketResearch']['entries']},{sources['wind']})
        self.select(token,sources['eastmoney'])
        status,second=self.call('POST','/api/agent',{'message':'NVDA 最新股票行情','requestKey':'bank-eastmoney',
            'conversationId':first['conversation']['id'],'conversationVersion':first['conversation']['version']},token)
        self.assertEqual(status,200)
        self.assertEqual({e['sourceId'] for e in second['marketResearch']['entries']},{sources['eastmoney']})
        self.select(token,sources['ifind'])
        status,third=self.call('POST','/api/integrations/chat',{'message':'美国 NVDA 最新股价','requestKey':'finance-ifind'},token)
        self.assertEqual(status,200)
        self.assertEqual({e['sourceId'] for e in third['marketResearch']['entries']},{sources['ifind']})
        self.assertNotIn('PRIVATE_',str(third))

    def test_selection_survives_relogin_and_isolated_from_another_account(self):
        _,token,sources=self.prepare();self.select(token,sources['wind'])
        renewed=self.call('POST','/api/sessions',{'persona':'C'})[1]['token']
        self.assertEqual(self.call('GET','/api/integrations',token=renewed)[1]['selection']['sourceId'],sources['wind'])
        other=self.call('POST','/api/sessions',{'persona':'B'})[1]['token']
        self.assertIsNone(self.call('GET','/api/integrations',token=other)[1]['selection']['sourceId'])
        self.assertEqual(self.call('POST','/api/integrations/selection',{'sourceId':sources['wind']},other)[0],404)
        # Preferences persist, but a missing in-memory key must not cause a
        # silent switch to some other provider after service restart.
        self.server.integrations=Integrations(self.server.root,bank=self.server.service)
        selected=self.call('GET','/api/integrations',token=renewed)[1]['selection']
        self.assertEqual(selected['sourceId'],sources['wind']);self.assertFalse(selected['available'])

    def test_removing_selected_source_clears_choice_and_preserves_other_sources(self):
        _,token,sources=self.prepare();self.select(token,sources['wind'])
        status,value=self.call('DELETE','/api/integrations/markets/'+sources['wind'],{},token)
        self.assertEqual(status,200);self.assertIsNone(value['selection']['sourceId'])
        self.assertEqual({s['id'] for s in value['markets']},{sources['eastmoney'],sources['ifind']})

    def test_retry_replays_original_answer_after_selection_changes(self):
        _,token,sources=self.prepare();self.select(token,sources['wind'])
        body={'message':'NVDA 最新股票行情','requestKey':'keep-original-source'}
        first=self.call('POST','/api/agent',body,token)[1]
        self.select(token,sources['eastmoney']);before=len(self.provider.calls)
        status,replayed=self.call('POST','/api/agent',body,token)
        self.assertEqual(status,200);self.assertTrue(replayed['replayed'])
        self.assertEqual(len(self.provider.calls),before)
        self.assertEqual(replayed['marketResearch']['provider'],first['marketResearch']['provider'])

    def test_explicit_finance_source_is_request_scoped_while_shared_choice_remains(self):
        _,token,sources=self.prepare();self.select(token,sources['wind'])
        status,result=self.call('POST','/api/integrations/chat',{'message':'NVDA 股价','requestKey':'explicit-ifind','sourceIds':[sources['ifind']]},token)
        self.assertEqual(status,200)
        self.assertEqual({e['sourceId'] for e in result['marketResearch']['entries']},{sources['ifind']})
        self.assertEqual(self.call('GET','/api/integrations',token=token)[1]['selection']['sourceId'],sources['wind'])
