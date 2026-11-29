"""Multi-theme research and sparse but usable product evidence, without vendor calls."""
import itertools
import json
import tempfile
import unittest
from unittest.mock import patch, MagicMock

from backend.integrations import Integrations, _post
from backend.market_assistant import answer_market, market_question, research_plan, validate_market_plan
from backend.market_evidence import normalize_market_data
from backend.market_report import wants_products
from backend.model import IntentPlanner, ModelConfig
from backend.service import BankError
from tests.test_market_report import WIND_QUERY_TOOLS, WindTransport, wind_table
from tests import test_market_assistant as fixtures

QUESTION='我比较关注美股的半导体、芯片和AI行业，你有什么投资建议吗？'


class MultiThemeTransport(WindTransport):
    fail_ai_products=False

    def __call__(self,url,headers,payload,expected):
        if payload['method']=='tools/call' and payload['params']['name'] in WIND_QUERY_TOOLS:
            self.calls.append((url,headers,payload))
            query=payload['params']['arguments']['question']
            ai='美国AI行业' in query
            if 'ETF候选' in query:
                if ai and self.fail_ai_products:raise BankError(502,'TEST_UNAVAILABLE','模拟AI产品权限未覆盖')
                table={'columns':[{'name':'基金名称'},{'name':'基金代码'},{'name':'跟踪对象'},
                                  {'name':'管理费率','unit':'%'},{'name':'交易币种'},{'name':'日期'}],
                       'rows':[['测试AI基金ETF' if ai else '测试芯片ETF','TEST-AI' if ai else 'TEST-CHIP',
                                'AI基础设施与应用' if ai else '半导体行业',None if ai else 0.2,'USD','20261126']]}
            else:
                table=wind_table('TEST-AI-STOCK' if ai else 'TEST-CHIP-STOCK')
            return {'jsonrpc':'2.0','id':expected,'result':{'content':[{'type':'text','text':json.dumps(table,ensure_ascii=False)}]}},None
        return super().__call__(url,headers,payload,expected)


class MultiIndustryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.transport=MultiThemeTransport()
        self.integrations=Integrations(self.temp.name,self.transport)
        self.integrations.save_market('owner',{'type':'api','provider':'wind','apiKey':'PRIVATE_TEST_WIND'})
        self.planner=IntentPlanner(ModelConfig())

    def tearDown(self):self.temp.cleanup()

    def test_reported_question_keeps_ai_and_queries_products_for_both_themes(self):
        query=market_question(QUESTION)
        plan=research_plan(QUESTION,query,None,self.planner,natural=True)
        self.assertIsNotNone(validate_market_plan(plan));self.assertEqual(len(plan['tasks']),6)
        self.assertEqual(query['sectors'],['us-semiconductors','us-ai'])
        for topic in ['美国半导体','美国AI行业']:
            tasks=[t for t in plan['tasks'] if topic in t['query']]
            self.assertEqual({t['purpose'] for t in tasks},{'quotes','news','products'})
        self.assertIn('芯片',plan['scope'])
        text='美股半导体、芯片、AI的估值如何，有什么投资建议？'
        plan=research_plan(text,market_question(text),None,self.planner,natural=True)
        self.assertEqual(len(plan['tasks']),6);self.assertIn('AI',plan['subject'])

    def test_investment_advice_triggers_product_lookup_but_explicit_news_only_does_not(self):
        self.assertTrue(wants_products('有什么投资建议吗'))
        for text in ['只看新闻，不要推荐产品','仅行情，不用推荐','不要产品推荐']:self.assertFalse(wants_products(text))
        message='美国半导体行业有什么投资建议'
        plan=research_plan(message,market_question(message),None,self.planner,natural=True)
        self.assertIn('products',{t['purpose'] for t in plan['tasks']})
        message='美股半导体和AI，只看新闻，不要推荐产品'
        plan=research_plan(message,market_question(message),None,self.planner,natural=True)
        self.assertEqual([t['purpose'] for t in plan['tasks']],['news','news'])

    def test_sparse_products_remain_visible_with_units_and_actual_dates(self):
        result=answer_market(self.integrations,'owner',QUESTION,[],self.planner)
        research=result['marketResearch'];self.assertEqual(len(research['entries']),6)
        candidates=research['productCandidates'];self.assertEqual(len(candidates),2)
        self.assertEqual(candidates[0]['fee'],'0.2 %');self.assertEqual(candidates[1]['fee'],'')
        self.assertEqual(candidates[1]['asOf'],'2026-11-26')
        self.assertIn('TEST-AI',result['reply']);self.assertIn('TEST-CHIP',result['reply'])
        self.assertIn('候选名称',result['reply']);self.assertIn('未提供',result['reply'])
        self.assertEqual(len(research['coverage']),6)
        self.assertTrue(all(row['status']=='已取得' for row in research['coverage']))
        self.assertNotIn('PRIVATE_TEST_WIND',str(result))

    def test_etf_quote_rows_also_keep_product_identity_and_unknown_units(self):
        data={'基金名称':'测试ETF','基金代码':'TEST','最新价格':100,'管理费率':0,'跟踪指数':'测试指数'}
        normalized=normalize_market_data(data)
        self.assertEqual(normalized['products'][0]['symbol'],'TEST')
        self.assertEqual(normalized['products'][0]['fee'],'0（来源未标单位）')
        self.assertEqual(normalized['quotes'][0]['price'],100)

    def test_followup_retains_both_topics(self):
        first=answer_market(self.integrations,'owner',QUESTION,[],self.planner)
        follow=answer_market(self.integrations,'owner','这些行业的产品再比较一下',[],self.planner,first['marketQuery'])
        self.assertEqual(follow['marketQuery']['sectors'],['us-semiconductors','us-ai'])
        self.assertEqual(len(follow['marketResearch']['productCandidates']),2)

    def test_one_product_module_failure_does_not_erase_other_theme(self):
        self.transport.fail_ai_products=True
        result=answer_market(self.integrations,'owner',QUESTION,[],self.planner)
        research=result['marketResearch'];self.assertEqual(research['status'],'partial')
        self.assertIn('TEST-CHIP',result['reply'])
        coverage={(x['topic'],x['purpose']):x['status'] for x in research['coverage']}
        self.assertEqual(coverage['美国AI行业','products'],'未取得')
        self.assertEqual(coverage['美国AI行业','quotes'],'已取得')
        self.assertEqual(coverage['美国半导体','products'],'已取得')

    def test_queued_tasks_are_not_skipped_because_earlier_queries_used_the_round_budget(self):
        class SerialPool:
            def __init__(self,**kwargs):pass
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def map(self,fn,items):return map(fn,items)
        # Each task starts after a slow preceding task. Its own window remains
        # available; an old global 35-second gate skipped later products/AI.
        clock=iter(itertools.chain.from_iterable((i*50,i*50) for i in range(8)))
        with patch('backend.market_assistant.ThreadPoolExecutor',SerialPool),patch('backend.market_assistant.time.monotonic',side_effect=lambda:next(clock,400)):
            result=answer_market(self.integrations,'owner',QUESTION,[],self.planner)
        self.assertEqual(len(result['marketResearch']['entries']),6)
        self.assertEqual(len(result['marketResearch']['productCandidates']),2)

    def test_model_context_keeps_both_topics_candidates_and_missing_fields(self):
        captured=[]
        planner=IntentPlanner(ModelConfig('TEST_MODEL_KEY'))
        def answer(message,history,context):
            captured.append(context)
            return {'reply':'## 核心判断\n分开比较半导体与AI。[R1]\n\n## 产品参考\nTEST-CHIP与TEST-AI的跟踪方向不同。[R3][R4]'}
        with patch.object(planner,'understand_market',return_value=None), patch.object(planner,'_conversation_answer',side_effect=answer):
            result=answer_market(self.integrations,'owner',QUESTION,[],planner)
        self.assertEqual(result['mode'],'llm_market')
        evidence=captured[0]['marketEvidence']
        self.assertEqual({x['topic'] for x in evidence['coverage']},{'美国半导体','美国AI行业'})
        self.assertEqual({x['symbol'] for x in evidence['productCandidates']},{'TEST-CHIP','TEST-AI'})
        self.assertTrue(evidence['productRequested'])
        self.assertIn('不能因部分字段缺失',captured[0]['instructions'])
        self.assertIn('[R6]',evidence['evidence']);self.assertNotIn('PRIVATE_TEST_WIND',json.dumps(captured))
        huge={**captured[0],'marketEvidence':{**evidence,'evidence':'x'*20000}}
        decoded=json.loads(planner._context_json(huge))
        self.assertEqual(len(decoded['marketEvidence']['productCandidates']),2)

    def test_official_analytical_read_has_longer_response_window_and_timeout_is_distinct(self):
        connection=MagicMock();reply=connection.getresponse.return_value
        reply.status=200;reply.getheader.return_value=None
        reply.read.return_value=b'{"id":1,"result":{}}'
        with patch('backend.integrations._public_connection',return_value=(connection,'/mcp/')):
            _post('https://mcp.wind.com.cn/vserver_analytics_data/mcp/',{},
                  {'method':'tools/call','params':{'name':'get_financial_data'}},1)
        connection.sock.settimeout.assert_called_once_with(120)
        def timeout(*args):raise TimeoutError()
        self.integrations.transport=timeout
        source=self.integrations.status('owner')['markets'][0]['id']
        with self.assertRaises(BankError) as error:self.integrations.market_request('owner',source,'quotes','TEST')
        self.assertEqual(error.exception.code,'API_TIMEOUT')
        self.assertIn('超时',error.exception.message)


class MultiIndustryHTTPTests(unittest.TestCase):
    setUp=fixtures.MarketDialogueHTTPTests.setUp
    tearDown=fixtures.MarketDialogueHTTPTests.tearDown
    call=fixtures.MarketDialogueHTTPTests.call

    def test_both_assistants_query_every_requested_theme_without_changing_money(self):
        self.server.integrations.transport=MultiThemeTransport()
        session=self.call('POST','/api/sessions',{'persona':'C'})[1];token=session['token']
        self.call('PUT','/api/profile',{**session['snapshot']['profile'],'readConsent':True},token)
        self.call('POST','/api/integrations/markets',{'type':'api','provider':'wind','apiKey':'HTTP_TEST_WIND'},token)
        before=self.call('GET','/api/state',token=token)[1]
        for endpoint,key in [('/api/agent','bank'),('/api/integrations/chat','finance')]:
            status,result=self.call('POST',endpoint,{'message':QUESTION,'requestKey':'multi-'+key},token)
            self.assertEqual(status,200);self.assertEqual(len(result['marketResearch']['coverage']),6)
            self.assertIn('TEST-CHIP',result['reply']);self.assertIn('TEST-AI',result['reply'])
        self.assertEqual(self.call('GET','/api/state',token=token)[1],before)


if __name__=='__main__':unittest.main()
