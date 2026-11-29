"""Research planning, terminal boundaries and real HTTP dialogue; no vendor calls."""
import copy
import tempfile
import unittest

from backend.integrations import Integrations, https_url
from backend.market_assistant import answer_market, validate_market_plan
from backend.model import IntentPlanner, ModelConfig
from backend.service import BankError
from tests.test_market_assistant import SinaTransport
from tests import test_market_assistant as fixtures


class SectorTransport(SinaTransport):
    def __init__(self, fail_symbol=None):
        super().__init__()
        self.fail_symbol = fail_symbol

    def __call__(self, url, headers, payload, expected):
        args = payload.get('params', {}).get('arguments', {})
        if payload['method'] == 'tools/call' and payload['params']['name'] == 'globalStockQuoteRealtime':
            symbol = args['symbol'].upper()
            if symbol == self.fail_symbol:
                raise BankError(502, 'TEST_UNAVAILABLE', '模拟行情模块不可用')
            result = super().__call__(url, headers, payload, expected)
            quote = result[0]['result']['structuredContent']['data']
            quote.update(symbol=symbol, name=symbol, percent={'SOXX':1, 'NVDA':2, 'AMD':-1, 'AVGO':0}.get(symbol, 1))
            return result
        return super().__call__(url, headers, payload, expected)


class MarketResearchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.transport = SectorTransport()
        self.integration = Integrations(self.temp.name, self.transport)
        self.integration.save_market('a', {'type':'api','provider':'sina','apiKey':'FAKE_SINA_KEY'})
        self.planner = IntentPlanner(ModelConfig())

    def tearDown(self):
        self.temp.cleanup()

    def test_sector_question_collects_quotes_news_and_honest_observation(self):
        result = answer_market(self.integration,'a','美国半导体市场行情如何',[],self.planner)
        entries = result['marketResearch']['entries']
        self.assertEqual({e['quote']['symbol'] for e in entries if e.get('quote')}, {'SOXX','NVDA','AMD','AVGO'})
        self.assertTrue(any(e['purpose']=='news' for e in entries))
        self.assertIn('2 个上涨、1 个下跌',result['reply'])
        self.assertIn('不代表整个行业',result['reply'])
        self.assertEqual(result['marketQuery']['sector'],'us-semiconductors')
        self.assertNotIn('FAKE_SINA_KEY',str(result))

    def test_industry_followup_retains_scope_and_queries_fresh_data(self):
        first = answer_market(self.integration,'a','美国半导体市场行情如何',[],self.planner)
        count = len(self.transport.calls)
        second = answer_market(self.integration,'a','这个行业还有哪些风险',[],self.planner,first['marketQuery'])
        self.assertGreater(len(self.transport.calls),count)
        self.assertEqual(second['marketQuery']['sector'],'us-semiconductors')
        self.assertEqual(second['marketResearch']['query'],'美国半导体')

    def test_partial_failure_preserves_other_quotes_and_news(self):
        self.transport.fail_symbol='AMD'
        result=answer_market(self.integration,'a','美国半导体市场行情如何',[],self.planner)
        self.assertEqual(result['marketResearch']['status'],'partial')
        self.assertEqual(len(result['marketResearch']['entries']),4)
        self.assertIn('模拟行情模块不可用',result['marketResearch']['notice'])

    def test_model_plan_is_validated_and_never_selects_tools_or_addresses(self):
        valid={'subject':'能源板块','scope':'仅查询给定标的','tasks':[{'purpose':'quotes','query':'AAPL'}]}
        self.assertIsNotNone(validate_market_plan(valid))
        for invalid in [dict(valid,url='https://evil.example'), dict(valid,tasks=[{'purpose':'transfer','query':'AAPL'}]),
                        dict(valid,tasks=[{'purpose':'quotes','query':'https://evil.example'}]),
                        dict(valid,tasks=[{'purpose':'quotes','query':'AAPL','tool':'buy'}]), dict(valid,tasks=valid['tasks']*7)]:
            self.assertIsNone(validate_market_plan(invalid))
        class Planner:
            config=type('Config',(),{'api_key':'MODEL_FAKE_KEY'})()
            def plan_market(self,*args): return valid
            def answer_market(self,*args): return {'mode':'llm_market','reply':'依据来源作答。'}
        result=answer_market(self.integration,'a','能源板块最近行情如何',[],Planner())
        self.assertEqual(result['marketResearch']['query'],'能源板块')
        self.assertEqual(result['marketResearch']['entries'][0]['query'],'AAPL')

    def test_selected_source_is_user_scoped(self):
        source=self.integration.status('a')['markets'][0]['id']
        with self.assertRaises(BankError):
            answer_market(self.integration,'b','美国半导体市场行情如何',[],self.planner,source_ids=[source])
        self.assertEqual(self.transport.calls,[])

    def test_wind_and_eastmoney_use_separate_official_read_calls(self):
        from tests.test_provider_capabilities import ProviderTransport
        self.integration.transport=ProviderTransport()
        for provider, expected_header, expected_tool in [('wind','Authorization','get_stock_price_indicators'),('eastmoney','em_api_key','mx_us_finance_data')]:
            uid='user-'+provider
            saved=self.integration.save_market(uid,{'type':'api','provider':provider,'apiKey':'VENDOR_PRIVATE_KEY'})
            source=saved['markets'][0]['id']
            result=self.integration.market_request(uid,source,'quotes','NVDA')
            url, headers, payload=next(c for c in self.integration.transport.calls if c[2]['method']=='tools/call' and c[2]['params']['name']==expected_tool)
            self.assertIn(expected_header,headers)
            self.assertEqual(payload['params']['name'],expected_tool)
            self.assertTrue(url.startswith('https://mcp.wind.com.cn/' if provider=='wind' else 'https://mxapi.eastmoney.com/'))
            self.assertNotIn('VENDOR_PRIVATE_KEY',str(result))
            if provider=='eastmoney': self.assertNotIn('Authorization',headers)

    def test_custom_mcp_header_and_destination_change_do_not_forward_old_key(self):
        saved=self.integration.save_market('m',{'name':'iFinD模块','url':'https://api-mcp.51ifind.com:8643/example','token':'MCP_PRIVATE',
                                              'provider':'ifind','authMode':'header','keyName':'Authorization','tools':{}})
        config=copy.deepcopy(saved['markets'][0]);config.pop('persistent');config['url']='https://another.example/mcp'
        with self.assertRaises(BankError): self.integration.save_market('m',config)
        https_url('https://api-mcp.51ifind.com:8643/example')
        with self.assertRaises(BankError): https_url('https://other.example:8643/example')

    def test_custom_ifind_post_query_has_key_in_header_and_inputs_in_json(self):
        calls=[]
        def post(url,headers,payload):
            calls.append((url,headers,payload));return {'data':{'value':100}}
        integration=Integrations(self.temp.name,api_post_transport=post)
        source=integration.save_market('post',{'type':'api','provider':'ifind','apiKey':'IFIND_PRIVATE','authMode':'header','keyName':'access_token',
                    'api':{'quotes':{'url':'https://quantapi.51ifind.com/api/test','method':'POST','queryKey':'codes','arguments':{'indicators':'latest'}}}})['markets'][0]
        integration.market_request('post',source['id'],'quotes','600519.SH')
        self.assertEqual(calls[0][1]['access_token'],'IFIND_PRIVATE')
        self.assertEqual(calls[0][2],{'codes':'600519.SH','indicators':'latest'})
        self.assertNotIn('IFIND_PRIVATE',calls[0][0])


class ResearchDialogueHTTPTests(unittest.TestCase):
    setUp = fixtures.MarketDialogueHTTPTests.setUp
    tearDown = fixtures.MarketDialogueHTTPTests.tearDown
    call = fixtures.MarketDialogueHTTPTests.call
    def test_market_panel_dialogue_is_persistent_replayable_and_read_only(self):
        session=self.call('POST','/api/sessions',{'persona':'C'})[1];token=session['token']
        self.call('PUT','/api/profile',{**session['snapshot']['profile'],'readConsent':True},token)
        source=self.call('POST','/api/integrations/markets',{'type':'api','provider':'sina','apiKey':'TEST_KEY'},token)[1]['markets'][0]['id']
        before=self.call('GET','/api/state',token=token)[1]
        body={'message':'美国半导体市场行情如何','requestKey':'panel-sector','sourceIds':[source]}
        status,first=self.call('POST','/api/integrations/chat',body,token)
        self.assertEqual(status,200);self.assertEqual(len(first['marketResearch']['entries']),5)
        count=len(self.transport.calls)
        replay=self.call('POST','/api/integrations/chat',body,token)[1]
        self.assertTrue(replay['replayed']);self.assertEqual(len(self.transport.calls),count)
        changed={**body,'sourceIds':[]}
        self.assertEqual(self.call('POST','/api/integrations/chat',changed,token)[0],409)
        next_body={'message':'这个行业还有哪些风险','requestKey':'panel-followup','sourceIds':[source],
                   'conversationId':first['conversation']['id'],'conversationVersion':first['conversation']['version']}
        status,second=self.call('POST','/api/integrations/chat',next_body,token)
        self.assertEqual(status,200);self.assertEqual(second['marketQuery']['sector'],'us-semiconductors')
        count=len(self.transport.calls)
        self.call('POST','/api/integrations/chat',{'message':'给妈妈转账500元','requestKey':'no-execution'},token)
        self.assertEqual(len(self.transport.calls),count)
        self.assertEqual(self.call('GET','/api/state',token=token)[1],before)


if __name__=='__main__': unittest.main()
