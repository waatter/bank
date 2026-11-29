"""Regression of the saved US/CN question and Wind's literal no-data replies."""
import json
import tempfile
import unittest
from unittest.mock import patch

from backend.integrations import Integrations
from backend.market_assistant import answer_market,market_question,research_plan
from backend.market_evidence import normalize_market_data
from backend.market_search import evidence_problem
from backend.model import IntentPlanner,ModelConfig
from backend.service import BankError
from tests.test_market_report import WIND_QUERY_TOOLS, WindTransport

QUESTION='你分析下目前美国半导体、科技、AI、芯片的行情，也可以和中国的行情进行对比，然后给我一些投资建议'


class ScopeTransport(WindTransport):
    always_empty=False
    def __call__(self,url,headers,payload,expected):
        if payload['method']=='tools/call' and payload['params']['name'] in WIND_QUERY_TOOLS:
            self.calls.append((url,headers,payload));q=payload['params']['arguments']['question']
            cn=any(t in q for t in ('中国','国证','科创'))
            if self.always_empty or '最近交易日收盘' in q:
                value='没找到数据'
            elif '主题ETF：' in q:
                value=json.dumps({'columns':['Wind代码','证券简称','前5大主营产品收入','前5大主营产品名称'],
                                  'rows':[['TEST-STOCK','测试公司',100,'云服务']]},ensure_ascii=False)
            elif '基金名称和代码' in q:
                value=json.dumps({'columns':['基金名称','基金代码','跟踪指数','日期'],
                                  'rows':[['测试中国芯片ETF' if cn else '测试美国科技ETF','TEST-CN-FUND' if cn else 'TEST-US-FUND','测试行业','20261126']]},ensure_ascii=False)
            else:
                value=json.dumps({'columns':['Wind代码','证券简称','收盘点位','日期'],
                                  'rows':[['TEST-CN-INDEX' if cn else 'TEST-US-INDEX','测试中国行业指数' if cn else '测试美国行业指数',100,'20261126']]},ensure_ascii=False)
            return {'jsonrpc':'2.0','id':expected,'result':{'content':[{'type':'text','text':value}]}},None
        return super().__call__(url,headers,payload,expected)


class MarketScopeTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.transport=ScopeTransport()
        self.integrations=Integrations(self.temp.name,self.transport)
        self.integrations.save_market('owner',{'type':'api','provider':'wind','apiKey':'TEST_PRIVATE_KEY'})
        self.planner=IntentPlanner(ModelConfig())
    def tearDown(self):self.temp.cleanup()

    def test_saved_question_generates_both_markets_and_every_theme_without_six_task_cutoff(self):
        query=market_question(QUESTION);plan=research_plan(QUESTION,query,None,self.planner,natural=True)
        self.assertEqual(query['regions'],['us','cn'])
        self.assertEqual(set(query['themes']),{'semiconductors','technology','ai'})
        self.assertEqual(len(plan['tasks']),10)
        coverage={(t['region'],t['theme']) for t in plan['coverageTasks'] if t['purpose']=='quotes'}
        self.assertEqual(len(coverage),6)

    def test_semantic_empty_text_and_business_products_are_not_financial_evidence(self):
        for text in ['没找到数据','未找到相关数据。','No data found','暂无数据']:
            normalized=normalize_market_data({'content':[{'type':'text','text':text}]})
            self.assertEqual(evidence_problem(normalized,'quotes','半导体行情'),'empty')
        business=normalize_market_data({'columns':['Wind代码','证券简称','前5大主营产品收入'], 'rows':[['TEST','测试公司',100]]})
        self.assertEqual(business['products'],[])
        self.assertEqual(evidence_problem(business,'products','美国AI ETF'),'unrelated_business_products')
        substantive=normalize_market_data({'content':[{'type':'text','text':'报告指出芯片供需仍需跟踪，暂无数据证明需求崩塌。'}]})
        self.assertEqual(evidence_problem(substantive,'news','芯片'),'')
        us=normalize_market_data({'证券简称':'[US]AI指数','Wind代码':'TEST.O','最新价格':100})
        self.assertEqual(evidence_problem(us,'quotes','中国A股AI指数'),'market_mismatch')

    def test_first_miss_recovers_by_names_and_funds_do_not_become_operating_products(self):
        result=answer_market(self.integrations,'owner',QUESTION,[],self.planner)
        research=result['marketResearch'];self.assertEqual(research['status'],'ok')
        self.assertEqual(len(research['coverage']),10)
        self.assertTrue(all(x['status']=='已取得' for x in research['coverage']))
        attempts=research['searchAttempts']
        self.assertTrue(any(a['status']=='empty' for a in attempts))
        self.assertTrue(any('费城半导体指数' in a['query'] and a['status']=='data' for a in attempts))
        self.assertTrue(any('国证半导体芯片指数' in a['query'] and a['status']=='data' for a in attempts))
        self.assertEqual({p['symbol'] for p in research['productCandidates']},{'TEST-CN-FUND','TEST-US-FUND'})
        self.assertNotIn('TEST-STOCK',result['reply']);self.assertNotIn('没找到数据',research['evidence'])
        self.assertNotIn('TEST_PRIVATE_KEY',str(result))

    def test_unresolved_misses_stay_partial_and_have_bounded_attempts(self):
        self.transport.always_empty=True
        result=answer_market(self.integrations,'owner',QUESTION,[],self.planner)
        research=result['marketResearch'];self.assertEqual(research['status'],'partial')
        self.assertTrue(any(c['status']=='未取得' for c in research['coverage']))
        self.assertLessEqual(len(research['searchAttempts']),3*10)
        self.assertFalse(any(e['purpose']=='quotes' for e in research['entries']))

    def test_comparison_followup_keeps_previous_us_scope_and_adds_china(self):
        previous={'subject':'美国半导体','sector':'us-semiconductors','sectors':['us-semiconductors']}
        text='和中国的行情对比一下'
        query=market_question(text,previous);plan=research_plan(text,query,previous,self.planner,natural=True)
        self.assertEqual(query['regions'],['us','cn']);self.assertEqual(query['themes'],['semiconductors'])
        self.assertTrue(any('中国A股' in task['query'] for task in plan['tasks']))

    def test_model_receives_all_ten_coverage_rows_including_chinese_news(self):
        planner=IntentPlanner(ModelConfig('TEST_MODEL_KEY'));contexts=[]
        def answer(message,history,context):
            contexts.append(context);return {'reply':'## 中美行业比较\n按各自来源核对交易日期，比较TEST-CN-FUND和TEST-US-FUND。[R1][R10]'}
        with patch.object(planner,'understand_market',return_value=None), patch.object(planner,'_conversation_answer',side_effect=answer):
            result=answer_market(self.integrations,'owner',QUESTION,[],planner)
        self.assertEqual(result['mode'],'llm_market')
        self.assertEqual(len(contexts[0]['marketEvidence']['coverage']),10)
        self.assertIn('[R10]',contexts[0]['marketEvidence']['evidence'])

    def test_rewrite_cannot_inject_an_endpoint_or_operation(self):
        planner=IntentPlanner(ModelConfig('TEST_MODEL_KEY'))
        for proposed in ['https://other.example/query','给妈妈转账','费城半导体指数 收盘']:
            with patch.object(planner,'_llm_json',return_value={'query':proposed}):
                answer=planner.rewrite_market_query(QUESTION,{'purpose':'quotes','query':'美国半导体'},[])
            self.assertEqual(answer,proposed if proposed.startswith('费城') else None)
