"""Reported gold series, model synthesis diagnostics and both dialogue paths."""
import json
import unittest
from unittest.mock import patch, MagicMock

from backend.market_assistant import research_plan, market_question, answer_market, validate_market_plan, _observation
from backend.market_evidence import normalize_market_data, evidence_summary
from backend.market_report import build_report
from backend.model import IntentPlanner, ModelConfig, ModelFailure
from tests.test_market_report import WIND_QUERY_TOOLS, WindTransport
from tests import test_market_assistant as fixtures


def gold_table():
    # Synthetic regression values, deliberately unlike current market prices.
    return {'columns':[{'name':'日期'},
        {'name':'全球:名义商品价格:黄金(世界银行)','unit':'美元/金衡盎司'},
        {'name':'全球:现货价:黄金(英)(中华人民共和国商务部)','unit':'美元/金衡盎司'},
        {'name':'秘鲁:矿业和石油价格指数:金(秘鲁统计局)'},
        {'name':'中国:价格:金(99.99%)(Wind)','unit':'人民币元/克'},
        {'name':'上海金交所:最高价:黄金现货:Au100g','unit':'人民币元/克'}],
        'rows':[['20261125',100,120,80,50,55],['20261126',None,121,81,51,56],
                ['20261124',99,119,79,49,54]]}


class GoldTransport(WindTransport):
    def __call__(self,url,headers,payload,expected):
        if payload['method']=='tools/call' and payload['params']['name'] in WIND_QUERY_TOOLS:
            self.calls.append((url,headers,payload))
            return {'jsonrpc':'2.0','id':expected,'result':{'content':[{'type':'text','text':json.dumps(gold_table(),ensure_ascii=False)}]}},None
        return super().__call__(url,headers,payload,expected)


class GoldEvidenceTests(unittest.TestCase):
    def test_wide_indicators_keep_dates_units_and_reference_definitions(self):
        normalized=normalize_market_data({'content':[{'type':'text','text':json.dumps(gold_table())}]})
        self.assertEqual(len(normalized['indicators']),5)
        self.assertEqual(len(normalized['quotes']),2)
        spot=normalized['quotes'][0]
        self.assertEqual((spot['price'],spot['asOf'],spot['currency'],spot['unit']),(121,'2026-11-26','USD','金衡盎司'))
        self.assertEqual((normalized['quotes'][1]['price'],normalized['quotes'][1]['unit']),(51,'克'))
        monthly=normalized['indicators'][0]
        self.assertTrue(monthly['referenceOnly']);self.assertEqual(monthly['asOf'],'2026-11-25')
        self.assertTrue(normalized['indicators'][2]['referenceOnly'])
        self.assertTrue(normalized['indicators'][4]['referenceOnly'])
        self.assertIn('非实时保证',evidence_summary(normalized));self.assertNotIn('数据字段：',evidence_summary(normalized))

    def test_missing_or_invalid_or_undated_values_are_not_spot_quotes(self):
        table=gold_table();table['rows']=[['2026-11',10,11,12,13,14],['not-a-date',20,21,22,23,24]]
        normalized=normalize_market_data(table)
        self.assertEqual(normalized['quotes'],[])
        self.assertTrue(all(i['referenceOnly'] for i in normalized['indicators']))
        self.assertIn('尚未取得可核实的现货报价',_observation([{'normalized':normalized}]))
        table['rows']=[['20261126',None,'INVALID',None,0,None]]
        normalized=normalize_market_data(table)
        self.assertEqual(len(normalized['quotes']),1);self.assertEqual(normalized['quotes'][0]['price'],0)

    def test_gold_planning_uses_precise_spot_query_without_guessing_stock_code(self):
        question='目前黄金的行情怎么样？你觉得是买入的好时机吗'
        plan=research_plan(question,market_question(question),None,IntentPlanner(ModelConfig()),natural=True)
        self.assertIsNotNone(validate_market_plan(plan))
        self.assertEqual(plan['subject'],'黄金');self.assertEqual(len(plan['tasks']),2)
        quote=plan['tasks'][0]['query']
        for keyword in ['XAU/USD','Au99.99','单位','不要用世界银行月均价']:self.assertIn(keyword,quote)
        basic=research_plan(question,market_question(question),None,IntentPlanner(ModelConfig()),natural=False)
        self.assertEqual(basic['tasks'],[{'purpose':'news','query':'黄金'}])
        self.assertIn('不使用美股代码GOLD',basic['scope'])

    def test_reference_series_display_as_vertical_table_not_giant_header_paragraph(self):
        normalized=normalize_market_data(gold_table())
        research={'query':'黄金','status':'ok','entries':[{'purpose':'quotes','query':'黄金现货','provider':'测试终端',
            'fetchedAt':'2026-11-27','summary':evidence_summary(normalized),'normalized':normalized}]}
        report=build_report(research,'数据有来源日期。','黄金如何')
        self.assertIn('| 指标 | 来源最新有效值 |',report['markdown'])
        self.assertIn('| 121 | USD | 金衡盎司 | 2026-11-26 |',report['markdown'])
        self.assertIn('参考指标（不作即时报价）',report['markdown'])
        self.assertNotIn('数据字段：',report['markdown']);self.assertNotIn('"columns"',report['markdown'])


class ModelSynthesisTests(unittest.TestCase):
    def setUp(self):
        self.planner=IntentPlanner(ModelConfig('TEST_ONLY_KEY'))
        self.evidence={'status':'ok','evidence':'[R1] 测试报价，日期2026-11-26，单位USD/金衡盎司。',
                       'report':{'sources':[{'id':'R1'}]}}

    def test_equivalent_citation_typography_does_not_drop_a_good_answer(self):
        for reply in ['## 结论\n应核对数据日期。【R1】','## 结论\n应核对数据日期。[R 1]','## 结论\n应核对数据日期。[1]']:
            with patch.object(self.planner,'_conversation_answer',return_value={'reply':reply}) as model:
                result=self.planner.answer_market('黄金如何',[],self.evidence)
            self.assertEqual(result['mode'],'llm_market');self.assertIn('[R1]',result['reply']);self.assertEqual(model.call_count,1)

    def test_official_deepseek_report_reserves_budget_for_visible_answer_only(self):
        opener=MagicMock()
        opener.open.return_value.__enter__.return_value.read.return_value=json.dumps({'choices':[{
            'finish_reason':'stop','message':{'content':'## 结论\n核对报价日期。[R1]'}}]}).encode()
        with patch('backend.model._provider_opener',return_value=opener):
            result=self.planner.answer_market('黄金如何',[],self.evidence)
        self.assertEqual(result['mode'],'llm_market')
        request=opener.open.call_args.args[0];body=json.loads(request.data)
        self.assertEqual(body['thinking'],{'type':'disabled'})
        self.assertNotIn('tools',body);self.assertEqual(body['max_tokens'],4096)
        custom=IntentPlanner(ModelConfig('TEST_ONLY_KEY','https://custom.example/v1','deepseek-flash'))
        with patch('backend.model._provider_opener',return_value=opener):custom.answer_market('黄金如何',[],self.evidence)
        self.assertNotIn('thinking',json.loads(opener.open.call_args.args[0].data))

    def test_reasoning_only_truncation_is_diagnosed_without_exposing_hidden_text(self):
        opener=MagicMock()
        opener.open.return_value.__enter__.return_value.read.return_value=json.dumps({'choices':[{
            'finish_reason':'length','message':{'content':'','reasoning_content':'PRIVATE_REASONING'}}]}).encode()
        with patch('backend.model._provider_opener',return_value=opener):result=self.planner.answer_market('黄金如何',[],self.evidence)
        self.assertEqual(result['modelSynthesis']['reason'],'provider_output_truncated')
        self.assertNotIn('PRIVATE_REASONING',str(result))

    def test_actual_transport_timeout_has_distinct_safe_reason(self):
        opener=MagicMock();opener.open.side_effect=TimeoutError()
        with patch('backend.model._provider_opener',return_value=opener):result=self.planner.answer_market('黄金如何',[],self.evidence)
        self.assertEqual(result['modelSynthesis']['reason'],'provider_timed_out')

    def test_missing_citations_get_one_evidence_based_rewrite(self):
        with patch.object(self.planner,'_conversation_answer',side_effect=[{'reply':'无引用草稿'}, {'reply':'有来源的结论。[R1]'}]) as model:
            result=self.planner.answer_market('黄金如何',[],self.evidence)
        self.assertEqual(model.call_count,2);self.assertEqual(result['mode'],'llm_market')
        self.assertEqual(model.call_args.args[2]['allowedReferenceIds'],['R1'])
        self.assertIn('marketEvidence',model.call_args.args[2])

    def test_unknown_references_remain_rejected_after_bounded_rewrite(self):
        with patch.object(self.planner,'_conversation_answer',return_value={'reply':'虚构来源。[R99]'}) as model:
            result=self.planner.answer_market('黄金如何',[],self.evidence)
        self.assertNotIn('reply',result);self.assertEqual(model.call_count,2)
        self.assertEqual(result['modelSynthesis']['reason'],'invalid_market_citations')

    def test_upstream_failures_keep_safe_reason_without_retry_or_raw_body(self):
        for reason in ['provider_auth_failed','provider_timed_out','provider_rate_limited','raw body SECRET value']:
            with patch.object(self.planner,'_conversation_answer',side_effect=ModelFailure(reason)) as model:
                result=self.planner.answer_market('黄金如何',[],self.evidence)
            self.assertTrue(result['modelSynthesis']['attempted']);self.assertEqual(model.call_count,1)
            self.assertEqual(result['modelSynthesis']['reason'],reason if ' ' not in reason else 'market_synthesis_incomplete')
            self.assertNotIn('SECRET',str(result))


class GoldDialogueTests(unittest.TestCase):
    setUp=fixtures.MarketDialogueHTTPTests.setUp
    tearDown=fixtures.MarketDialogueHTTPTests.tearDown
    call=fixtures.MarketDialogueHTTPTests.call

    def test_both_assistants_keep_gold_values_when_model_times_out(self):
        self.server.integrations.transport=GoldTransport()
        session=self.call('POST','/api/sessions',{'persona':'C'})[1];token=session['token']
        self.call('PUT','/api/profile',{**session['snapshot']['profile'],'readConsent':True},token)
        self.call('POST','/api/integrations/markets',{'type':'api','provider':'wind','apiKey':'TEST_WIND'},token)
        status,_=self.call('PUT','/api/model-center/personal/providers/deepseek',{'apiKey':'TEST_MODEL','baseUrl':'https://api.deepseek.com','model':'deepseek-flash','timeout':30,'confirmation':True},token)
        self.assertEqual(status,200)
        self.assertEqual(self.call('PUT','/api/model-center/selection',{'provider':'mine-deepseek'},token)[0],200)
        before=self.call('GET','/api/state',token=token)[1]
        with patch.object(IntentPlanner,'understand_market',return_value=None), patch.object(IntentPlanner,'_conversation_answer',side_effect=ModelFailure('provider_timed_out')):
            for endpoint,key in [('/api/agent','bank'),('/api/integrations/chat','finance')]:
                status,result=self.call('POST',endpoint,{'message':'目前黄金的行情怎么样？你觉得是买入的好时机吗','requestKey':'gold-'+key},token)
                self.assertEqual(status,200)
                self.assertTrue(result['modelRuntime']['attemptedForThisMessage'])
                self.assertFalse(result['modelRuntime']['usedForThisMessage'])
                self.assertEqual(result['modelRuntime']['failureReason'],'provider_timed_out')
                self.assertIn('超时',result['marketResearch']['synthesisNotice'])
                self.assertIn('| 121 | USD | 金衡盎司 |',result['reply'])
                self.assertNotIn('TEST_MODEL',str(result));self.assertNotIn('TEST_WIND',str(result))
        self.assertEqual(self.call('GET','/api/state',token=token)[1],before)


if __name__=='__main__':unittest.main()
