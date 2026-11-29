"""Verified candidate enrichment and retained demand across geographic follow-ups."""
import json
import unittest
from unittest.mock import patch
from tests import test_market_scope as scope_fixtures
from tests.test_market_scope import ScopeTransport,QUESTION
from backend.market_assistant import answer_market,research_plan,market_question
from backend.model import IntentPlanner,ModelConfig
from backend.market_evidence import normalize_market_data


class MetricsTransport(ScopeTransport):
    def __call__(self,url,headers,payload,expected):
        if payload['method']=='tools/call' and payload['params']['name']=='get_fund_performance':
            self.calls.append((url,headers,payload));q=payload['params']['arguments']['question']
            code='TEST-CN-FUND' if 'TEST-CN-FUND' in q else 'TEST-US-FUND'
            table={'columns':['基金代码','基金名称','跟踪指数名称','单位净值','净值日期','基金规模','管理费率','折溢价率','日期'],
                   'rows':[[code,'测试基金ETF','测试半导体指数',1.2,'20261125',100,'0.2%','1%','20261126'],
                           ['OTHER','无关基金ETF','其他',9,'20261126',900,'9%','90%','20261126']]}
            return {'jsonrpc':'2.0','id':expected,'result':{'content':[{'type':'text','text':json.dumps(table,ensure_ascii=False)}]}},None
        return super().__call__(url,headers,payload,expected)


class ProductAnalysisTests(unittest.TestCase):
    setUp=scope_fixtures.MarketScopeTests.setUp
    tearDown=scope_fixtures.MarketScopeTests.tearDown
    def test_china_followup_retains_investment_product_request_and_fetches_metrics(self):
        self.integrations.transport=MetricsTransport()
        first=answer_market(self.integrations,'owner',QUESTION,[],self.planner)
        follow=answer_market(self.integrations,'owner','那如果是中国的行情呢？',[],self.planner,first['marketQuery'])
        self.assertTrue(follow['marketResearch']['productRequested'])
        candidates=follow['marketResearch']['productCandidates']
        self.assertEqual({x['symbol'] for x in candidates},{'TEST-US-FUND','TEST-CN-FUND'})
        for p in candidates:
            self.assertEqual(p['tracking'],'测试半导体指数');self.assertEqual(p['nav'],1.2)
            self.assertEqual(p['navDate'],'2026-11-25');self.assertEqual(p['premium'],'1%')
        self.assertNotIn('OTHER',{x['symbol'] for x in candidates})
        self.assertIn('get_fund_performance',str(follow['marketResearch']['report']['sources']))

    def test_explicit_market_only_cancels_inherited_products(self):
        previous={'regions':['us'],'themes':['semiconductors'],'productRequested':True}
        q=market_question('只看中国的行情，不要推荐产品',previous)
        plan=research_plan('只看中国的行情，不要推荐产品',q,previous,self.planner,natural=True)
        self.assertFalse(any(t['purpose']=='products' for t in plan['tasks']))

    def test_returned_wind_tracking_index_alias_is_preserved(self):
        n=normalize_market_data({'columns':['Wind代码','证券简称','基金全称','跟踪指数名称'],
          'rows':[['TEST.O','测试ETF','测试基金全称','测试指数']]})
        self.assertEqual(n['products'][0]['tracking'],'测试指数')

    def test_stock_request_adds_separate_market_stock_lookups(self):
        text='中美芯片、AI有什么基金、股票推荐？'
        plan=research_plan(text,market_question(text),None,self.planner,natural=True)
        self.assertEqual(len([t for t in plan['coverageTasks'] if t['theme']=='stocks']),2)

    def test_model_cannot_silently_deny_existing_products(self):
        planner=IntentPlanner(ModelConfig('TEST_ONLY_MODEL'))
        with patch.object(planner,'_conversation_answer',return_value={'reply':'未返回任何具体产品资料。[R1]'}):
            result=planner.answer_market('推荐基金',[],{'report':{'sources':[{'id':'R1'}]},'productRequested':True,
                'productCandidates':[{'name':'测试ETF','symbol':'TEST-FUND'}]})
        self.assertEqual(result['modelSynthesis']['reason'],'invalid_market_product_coverage')
