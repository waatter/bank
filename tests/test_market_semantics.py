"""Model-first meaning -> financial retrieval -> grounded answer, no live keys."""
import copy
import json
import io
import tempfile
import unittest
from unittest.mock import patch,MagicMock

from backend.market_assistant import answer_market
from backend.market_semantics import validate_understanding,compile_understanding
from backend.model import IntentPlanner,ModelConfig
from backend.provider_routes import IFIND_URLS,wind_route
from backend.integrations import TerminalMarket,Integrations
from backend.ifind_market import IfindMarket
from backend.market_evidence import normalize_market_data
from tests.test_vendor_formats import ifind
from tests.test_us_market_capabilities import tool


def meaning(subject='中美人工智能研究',concepts=None,**changes):
    value={'subject':subject,'precision':'exploratory','regions':['us','cn'],'entities':[],
        'concepts':concepts or [
            {'label':'算力基础设施','terms':['算力','数据中心','AI芯片'],'relation':'subtheme'},
            {'label':'大模型与应用','terms':['大模型','生成式AI','智能体'],'relation':'subtheme'},
            {'label':'具身智能','terms':['具身智能','机器人','自动化'],'relation':'related'}],
        'metrics':['价格','涨跌幅','市盈率'],'timeframe':'最近交易日','requestedData':['quotes','news'],
        'assumptions':[],'clarification':''}
    value.update(changes);return value


class ResearchSources:
    def __init__(self,events):self.events=events;self.queries=[]
    def _markets(self,user):
        return {'source':{'name':'测试财经来源','provider':'ifind','type':'api',
                'api':{p:{'url':IFIND_URLS['finance']} for p in ('quotes','products','news')}}}
    def market_request(self,user,ident,purpose,query):
        self.events.append('source');self.queries.append((purpose,query))
        symbol='TEST.O' if '美国' in query else '688000.SH'
        if purpose=='news':data={'title':'测试产业新闻','summary':'公开资料示例','url':'https://example.com/research','publishedAt':'2026-11-27'}
        elif purpose=='products':data={'基金代码':symbol,'基金名称':'测试相关主题ETF','跟踪指数名称':query.split('；')[0],'单位净值':1,'净值日期':'20261127'}
        else:data={'symbol':symbol,'name':query.split('；')[0],'price':100,'currency':'USD' if '美国' in query else 'CNY','日期':'20261127'}
        return {'data':{'structuredContent':data},'source':'测试财经来源','fetchedAt':'2026-11-27T01:00:00Z','resultRef':'test-result'}


class SemanticPlanner:
    config=type('Config',(),{'api_key':'TEST_ONLY_MODEL'})()
    def __init__(self,interpretation,events):self.interpretation=interpretation;self.events=events;self.contexts=[];self.evidence=None
    def understand_market(self,message,previous):
        self.events.append('understand');self.contexts.append(copy.deepcopy(previous))
        return copy.deepcopy(self.interpretation)
    def plan_market(self,*args):raise AssertionError('Legacy planning must not precede or repeat semantic understanding')
    def answer_market(self,message,history,evidence):
        self.events.append('answer');self.evidence=evidence
        return {'mode':'llm_market','reply':'依据已取得的研究方向与实际来源进行分析。[R1]'}


class MarketSemanticsTests(unittest.TestCase):
    def test_fast_research_reduces_reads_and_keeps_both_markets_and_products(self):
        text='中美人工智能行业发展如何，有哪些投资机会？'
        results={};sources={}
        for depth in ('fast','deep'):
            events=[];sources[depth]=ResearchSources(events)
            results[depth]=answer_market(sources[depth],'u',text,[],SemanticPlanner(meaning(),events),research_depth=depth)
            self.assertEqual(events[0],'understand');self.assertEqual(events[-1],'answer')
        self.assertLess(len(sources['fast'].queries),len(sources['deep'].queries))
        for region in ('美国','中国A股'):
            for purpose in ('quotes','products','news'):
                self.assertTrue(any(p==purpose and region in q for p,q in sources['fast'].queries))
        research=results['fast']['marketResearch']
        self.assertEqual(research['researchDepth'],'fast')
        self.assertTrue(research['productCandidates'])
        self.assertEqual(len(research['interpretation']['concepts']),3)
        self.assertTrue(all(len(q)<=200 for _,q in sources['fast'].queries))
        self.assertTrue(all(v>=0 for v in research['timings'].values()))

    def test_fast_exact_queries_keep_requested_entities_dates_and_metrics(self):
        text='比较英伟达和AMD在2024-01-01至2024-03-01的收盘价和市盈率'
        raw=meaning(precision='exact',entities=['英伟达','AMD'],regions=['us'],metrics=['收盘价','市盈率'])
        intent=validate_understanding(raw,text)
        fast=compile_understanding(intent,text,research_depth='fast')
        deep=compile_understanding(intent,text,research_depth='deep')
        self.assertEqual(fast['tasks'],deep['tasks'])
        for term in ('英伟达','AMD','2024-01-01','2024-03-01','收盘价','市盈率'):
            self.assertIn(term,str(fast['tasks']))

    def test_fast_products_still_enrich_explicitly_requested_fees(self):
        events=[];sources=ResearchSources(events)
        answer_market(sources,'u','中美人工智能有什么投资机会？比较ETF费率和规模。',[],SemanticPlanner(meaning(),events),research_depth='fast')
        self.assertTrue(any(p=='products' and '基金：' in q and '费率' in q for p,q in sources.queries))

    def test_investment_opportunities_request_products_in_both_markets(self):
        events=[];sources=ResearchSources(events);planner=SemanticPlanner(meaning(),events)
        result=answer_market(sources,'u','目前中美人工智能行业发展的如何？有哪些投资机会？',[],planner)
        research=result['marketResearch']
        self.assertTrue(research['productRequested'])
        self.assertEqual(research['productQueryCount'],2)
        self.assertTrue(research['productCandidates'])
        for region in ('美国','中国A股'):
            self.assertTrue(any(p=='products' and region in q for p,q in sources.queries))
        self.assertEqual(events[0],'understand');self.assertEqual(events[-1],'answer')

    def test_semantic_product_intent_is_not_overridden_by_keyword_gate(self):
        events=[];sources=ResearchSources(events)
        planner=SemanticPlanner(meaning(requestedData=['quotes','news','products']),events)
        result=answer_market(sources,'u','这些赛道可以怎样布局？',[],planner)
        self.assertTrue(result['marketResearch']['productRequested'])
        self.assertEqual(result['marketResearch']['productQueryCount'],2)
        self.assertTrue(planner.evidence['productCandidates'])

    def test_plain_industry_overview_is_not_reported_as_failed_product_lookup(self):
        events=[];sources=ResearchSources(events);planner=SemanticPlanner(meaning(),events)
        result=answer_market(sources,'u','你觉得中美人工智能行业目前发展如何？',[],planner)
        self.assertFalse(result['marketResearch']['productRequested'])
        self.assertEqual(result['marketResearch']['productQueryCount'],0)
        self.assertFalse(any(p=='products' for p,_ in sources.queries))

    def test_explicit_product_exclusion_overrides_model_and_previous_intent(self):
        events=[];sources=ResearchSources(events)
        planner=SemanticPlanner(meaning(requestedData=['quotes','news','products']),events)
        result=answer_market(sources,'u','中美人工智能有哪些投资机会？不需要推荐产品。',[],planner,{'productRequested':True})
        self.assertFalse(result['marketResearch']['productRequested'])
        self.assertEqual(result['marketResearch']['productQueryCount'],0)
        self.assertFalse(any(p=='products' for p,_ in sources.queries))

    def test_selected_model_understands_first_then_both_markets_collect_every_ai_direction(self):
        events=[];sources=ResearchSources(events);planner=SemanticPlanner(meaning(),events)
        result=answer_market(sources,'u','中美人工智能板块行情怎么样，有什么投资建议？',[],planner)
        self.assertEqual(events[0],'understand');self.assertEqual(events[-1],'answer')
        self.assertIn('source',events[1:-1])
        for region in ('美国','中国A股'):
            for term in ('算力','大模型','具身智能'):
                self.assertTrue(any(p=='quotes' and region in q and term in q for p,q in sources.queries))
            self.assertEqual(len([q for p,q in sources.queries if p=='products' and region in q and '主题ETF' in q]),1)
        self.assertEqual(len(result['marketResearch']['coverage']),10)
        self.assertEqual(result['marketQuery']['semanticIntent']['generatedBy'],'model')
        self.assertIn('具身智能',str(planner.evidence['interpretation']))
        self.assertTrue(all(len(q)<=200 for _,q in sources.queries))

    def test_unlisted_industry_concepts_are_not_limited_to_ai_or_a_fixed_dictionary(self):
        concepts=[{'label':'储能与电网','terms':['长时储能','虚拟电厂'],'relation':'related'},
                  {'label':'电池技术','terms':['固态电池','钠离子电池'],'relation':'subtheme'}]
        events=[];sources=ResearchSources(events)
        planner=SemanticPlanner(meaning('能源转型研究',concepts,regions=['cn']),events)
        result=answer_market(sources,'u','新能源最近有什么机会，帮我研究一下',[],planner)
        self.assertTrue(any('储能与电网' in q for _,q in sources.queries))
        self.assertTrue(any('电池技术' in q for _,q in sources.queries))
        self.assertIn('虚拟电厂',str(result['marketResearch']['interpretation']))
        self.assertIn('钠离子电池',str(result['marketResearch']['interpretation']))
        self.assertEqual(result['marketResearch']['query'],'能源转型研究')
        self.assertEqual(events.count('understand'),1)

    def test_nonfinancial_model_routing_never_calls_financial_sources(self):
        events=[];sources=ResearchSources(events)
        result=answer_market(sources,'u','帮我写一首关于春天的诗',[],SemanticPlanner({'route':'chat'},events))
        self.assertIsNone(result);self.assertFalse(sources.queries)

    def test_semantic_assumptions_cannot_supply_market_facts_before_retrieval(self):
        raw=meaning(assumptions=['美国AI本月上涨30%','未指定日期，先看最近可得资料'])
        value=validate_understanding(raw,'分析中美人工智能市场')
        self.assertNotIn('30%',str(value['assumptions']))
        self.assertIn('未指定日期',str(value['assumptions']))

    def test_malformed_model_lists_and_tags_are_rejected_without_server_errors(self):
        for field,value in [('precision',[]),('regions',[{}]),('requestedData',[{}]),('timeframe',[]),('clarification',{})]:
            raw=meaning();raw[field]=value
            self.assertIsNone(validate_understanding(raw,'中美行业行情'))
        raw=meaning();raw['concepts'][0]['relation']=[]
        self.assertIsNone(validate_understanding(raw,'中美行业行情'))

    def test_exact_question_preserves_literal_entity_dates_metrics_and_adjustment(self):
        text='查询美国NVDA在2024-01-01至2024-03-01的每日收盘价，使用美元、不复权'
        events=[];sources=ResearchSources(events)
        planner=SemanticPlanner(meaning('英伟达历史行情',precision='exact',regions=['cn'],entities=['NVDA'],concepts=[],
             metrics=['市盈率'],timeframe='今天',requestedData=['quotes']),events)
        result=answer_market(sources,'u',text,[],planner)
        quote_queries=[q for p,q in sources.queries if p=='quotes']
        self.assertTrue(quote_queries)
        self.assertTrue(all(text in q for q in quote_queries))
        interpretation=result['marketResearch']['interpretation']
        self.assertEqual(interpretation['regions'],['us'])
        self.assertIn('2024-01-01',interpretation['timeframe']);self.assertIn('收盘价',interpretation['metrics'])
        self.assertNotIn('市盈率',interpretation['metrics'])
        route=wind_route('quotes',quote_queries[0])
        self.assertEqual(route[0][0],'get_stock_kline')
        self.assertEqual(route[0][1]['begin_date'],'2024-01-01')
        self.assertEqual(route[0][1]['end_date'],'2024-03-01')

    def test_followup_inherits_entity_but_replaces_the_previous_period(self):
        events=[];sources=ResearchSources(events)
        planner=SemanticPlanner(meaning('英伟达历史行情',precision='exact',regions=['us'],entities=['NVDA'],
             metrics=['收盘价'],requestedData=['quotes']),events)
        first=answer_market(sources,'u','美国NVDA在2024-01-01的收盘价是多少',[],planner)
        planner.interpretation=meaning('英伟达近期表现',precision='exact',regions=['us'],entities=['NVDA'],metrics=['涨跌幅'],requestedData=['quotes'])
        sources.queries.clear()
        second=answer_market(sources,'u','那它过去一个月的表现呢',[],planner,first['marketQuery'])
        self.assertEqual(planner.contexts[-1]['entities'],['NVDA'])
        self.assertTrue(any('NVDA' in q and '过去一个月' in q for _,q in sources.queries))
        self.assertFalse(any('2024-01-01' in q for _,q in sources.queries))
        self.assertEqual(second['marketResearch']['interpretation']['precision'],'exact')

    def test_explicit_market_and_topic_exclusions_override_model_expansion(self):
        text='只看中国的具身智能行情，不要算力，不要推荐产品'
        raw=meaning()
        validated=validate_understanding(raw,text,{'regions':['us','cn']})
        self.assertEqual(validated['regions'],['cn'])
        self.assertEqual([c['label'] for c in validated['concepts']],['具身智能'])
        plan=compile_understanding(validated,text)
        self.assertFalse(any(t['purpose']=='products' for t in plan['tasks']))
        self.assertFalse(any('美国' in t['query'] or '算力' in t['query'] for t in plan['tasks']))

    def test_only_missing_referents_require_clarification_without_querying_sources(self):
        events=[];sources=ResearchSources(events)
        raw=meaning('基金比较',precision='ambiguous',entities=[],concepts=[],clarification='想比较哪两只基金？请提供名称或代码。')
        # meaning() supplies defaults for [], so set the intended empty list.
        raw['concepts']=[]
        result=answer_market(sources,'u','这两只基金哪个好？',[],SemanticPlanner(raw,events))
        self.assertEqual(result['reply'],raw['clarification']);self.assertEqual(events,['understand'])
        self.assertEqual(result['mode'],'llm_market_clarification')
        self.assertEqual(result['marketQuery']['semanticIntent']['originalQuestion'],'这两只基金哪个好？')
        raw=meaning(precision='ambiguous',clarification='你的风险承受能力是多少？')
        events=[];sources=ResearchSources(events)
        result=answer_market(sources,'u','分析中美人工智能板块行情',[],SemanticPlanner(raw,events))
        self.assertTrue(sources.queries);self.assertIn('marketResearch',result)

    def test_unsafe_or_failed_understanding_falls_back_without_repeating_model_planning(self):
        events=[];sources=ResearchSources(events)
        bad=meaning();bad['concepts'][0]['terms']=['https://evil.example/tools/call']
        planner=SemanticPlanner(bad,events)
        result=answer_market(sources,'u','中美人工智能行情如何',[],planner)
        self.assertTrue(sources.queries)
        self.assertNotIn('evil.example',str(result));self.assertEqual(events.count('understand'),1)
        self.assertIn('基础查询',str(result['trace']))

    def test_selected_deepseek_kimi_and_qwen_use_the_same_semantic_contract(self):
        for base,model in [('https://api.deepseek.com','deepseek-flash'),
                           ('https://api.moonshot.cn/v1','kimi-k2'),
                           ('https://dashscope.aliyuncs.com/compatible-mode/v1','qwen-plus')]:
            planner=IntentPlanner(ModelConfig('TEST_ONLY_KEY',base,model))
            with patch.object(planner,'_llm_json',return_value=meaning()) as call:
                result=planner.understand_market('市场有哪些机会',{'subject':'新能源'})
            self.assertEqual(result['precision'],'exploratory')
            self.assertIn('不局限于任何行业词表',call.call_args.args[0])
            self.assertEqual(call.call_args.args[2]['subject'],'新能源')
            self.assertEqual(call.call_args.args[2]['timeZone'],'Asia/Shanghai')
            self.assertRegex(call.call_args.args[2]['currentDate'],r'^\d{4}-\d{2}-\d{2}$')

    def test_provider_request_allows_complete_semantic_json_for_complex_questions(self):
        for base,model,field in [('https://api.deepseek.com','deepseek-flash','max_tokens'),
                                 ('https://api.moonshot.cn/v1','kimi-k2','max_completion_tokens'),
                                 ('https://dashscope.aliyuncs.com/compatible-mode/v1','qwen-plus','max_tokens'),
                                 ('https://api.openai.com/v1','gpt-4.1','max_output_tokens')]:
            value=({'status':'completed','output':[{'type':'message','content':[{'type':'output_text','text':json.dumps(meaning())}]}]}
                   if 'api.openai.com' in base else {'choices':[{'finish_reason':'stop','message':{'content':json.dumps(meaning())}}]})
            payload=json.dumps(value).encode()
            opener=MagicMock();opener.open.return_value=io.BytesIO(payload)
            planner=IntentPlanner(ModelConfig('TEST_ONLY_KEY',base,model))
            with patch('backend.model._provider_opener',return_value=opener):result=planner.understand_market('分析中美多个产业',{})
            self.assertEqual(result['subject'],'中美人工智能研究')
            request=opener.open.call_args.args[0]
            body=json.loads(request.data)
            self.assertEqual(body[field],4096)
            self.assertEqual(body['text']['format']['type'] if 'api.openai.com' in base else body['response_format']['type'],'json_object')

    def test_precise_history_accepts_chinese_and_slash_dates_without_current_snapshot(self):
        for query in ['美国NVDA从2024年1月1日到2024年3月1日每日收盘价',
                      '美国NVDA 2024/1/1至2024/3/1每日收盘价']:
            route=wind_route('quotes',query)
            self.assertEqual(route[0][0],'get_stock_kline')
            self.assertEqual(route[0][1]['begin_date'],'2024-01-01')
            self.assertEqual(route[0][1]['end_date'],'2024-03-01')

    def test_data_gathered_by_all_subtopics_reaches_model_without_late_source_loss(self):
        events=[];sources=ResearchSources(events)
        concepts=[{'label':'领域'+str(i),'terms':['相关方向'+str(i)],'relation':'related'} for i in range(4)]
        planner=SemanticPlanner(meaning('多方向研究',concepts),events)
        result=answer_market(sources,'u','分析中美多个方向并推荐基金产品',[],planner)
        research=result['marketResearch']
        self.assertEqual(len(research['coverage']),12)
        self.assertIn('[R12]',research['evidence'])
        self.assertLessEqual(len(research['evidence']),24000)
        self.assertIn('中国A股领域3',str(research['coverage']))

    def test_new_explicit_region_does_not_inherit_an_unrelated_previous_market(self):
        raw=meaning(regions=['us'])
        validated=validate_understanding(raw,'比较美国公司的行情',{'regions':['cn'],'subject':'中国新能源'})
        self.assertEqual(validated['regions'],['us'])

    def test_tight_model_context_preserves_each_source_header(self):
        body='\n\n'.join(f'[R{i}] 测试源 · quotes · 方向{i}\n'+('实际数据 '*500) for i in range(1,25))
        context={'instructions':'规则'*3000,'marketEvidence':{'evidence':body,'coverage':[{'topic':'方向'*10}]*24},
                 'allowedReferenceIds':[f'R{i}' for i in range(1,25)]}
        compact=json.loads(IntentPlanner._context_json(context))
        for i in range(1,25):self.assertIn(f'[R{i}]',compact['marketEvidence']['evidence'])

    def test_full_query_results_survive_a_whole_semantic_report_and_metric_followups(self):
        with tempfile.TemporaryDirectory() as root:
            integration=Integrations(root)
            refs=[integration._retain_result('u',{'source':'测试','data':{'value':i}}) for i in range(48)]
            self.assertEqual(integration.full_result('u',refs[0])['data']['value'],0)
            self.assertEqual(integration.full_result('u',refs[-1])['data']['value'],47)


class ResolveThenQuoteTests(unittest.TestCase):
    def test_arbitrary_concepts_resolve_source_codes_before_fetching_quotes(self):
        for provider in ('ifind','eastmoney'):
            calls=[]
            def transport(url,headers,payload,expected):
                method=payload['method']
                if method=='initialize':result={'protocolVersion':'2025-11-25'}
                elif method=='notifications/initialized':return {},None
                elif method=='tools/list':
                    names=['global_stock_quotes','search_global_stocks'] if provider=='ifind' else ['mx_us_finance_data','mx_comprehensive_finance_data']
                    result={'tools':[tool(name) for name in names]}
                else:
                    q=payload['params']['arguments']['query'];calls.append(q)
                    table='|证券代码|证券简称|\n|---|---|\n|RESOLVE.O|测试储能公司|'
                    if 'RESOLVE.O' in q:table='|证券代码|证券简称|日期|收盘价|交易币种|\n|---|---|---|---|---|\n|RESOLVE.O|测试储能公司|20261127|12|USD|'
                    result=ifind(table)
                return {'id':expected,'result':result},None
            adapter=IfindMarket({'apiKey':'TEST'},transport) if provider=='ifind' else TerminalMarket({'provider':provider,'apiKey':'TEST'},transport)
            result=adapter.query({'_purpose':'quotes'},'美国长时储能行业相关公司行情')
            n=normalize_market_data(result,'美国长时储能行业相关公司行情')
            self.assertEqual(n['quotes'][0]['symbol'],'RESOLVE.O')
            self.assertEqual(result['retrievalScope'],'resolved_samples')
            self.assertTrue(any('RESOLVE.O' in q for q in calls))
            self.assertFalse(any('NVDA' in q or 'MSFT' in q for q in calls))


if __name__=='__main__':unittest.main()
