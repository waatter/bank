"""Regression cases based on the reported Wind table and bank follow-up failures."""
import json
import tempfile
import unittest
from unittest.mock import patch

from backend.integrations import Integrations
from backend.market_assistant import answer_market, capability_question, market_question
from backend.market_evidence import normalize_market_data, evidence_summary
from backend.market_report import cited_answer
from backend.model import IntentPlanner, ModelConfig
from tests import test_market_assistant as fixtures


def wind_table(symbol='NVDA.O'):
    return {'columns':[{'name':'Wind代码','type':'string'},{'name':'证券简称','type':'string'},
                       {'name':'最新涨跌幅','type':'number','unit':'%'},{'name':'最新价格','type':'number'},
                       {'name':'交易时间','type':'string'},{'name':'日期','type':'string'},{'name':'交易币种','type':'string'},
                       {'name':'PE(TTM)','type':'number'},{'name':'近1月涨跌幅','unit':'%'}],
            'rows':[[symbol,'测试半导体公司',-3.91,149.3,'20261125 20:01:00','20261125','USD',15.9,-20.83]]}


from backend.provider_routes import WIND_DOMAINS, WIND_URLS
WIND_QUERY_TOOLS = {name for names in WIND_DOMAINS.values() for name in names if not name.endswith(('_price_indicators','_quote','_kline')) and name not in {'get_financial_news','get_company_announcements'}}


def wind_schema_tools(url):
    domain=next((d for d,u in WIND_URLS.items() if u==url),None)
    tools=[]
    for name in WIND_DOMAINS.get(domain,()):
        key='query' if domain=='financial_docs' else 'windcode' if name.endswith(('_price_indicators','_quote','_kline')) else 'question'
        props={key:{'type':'string'}};required=[key]
        if name=='query_economic_indicator_data':props['observation']={'type':'string'};required.append('observation')
        if name.endswith('_kline'):
            for k in ('begin_date','end_date'):props[k]={'type':'string'};required.append(k)
        tools.append({'name':name,'inputSchema':{'type':'object','properties':props,'required':required}})
    return tools


class WindTransport(fixtures.SinaTransport):
    def __call__(self,url,headers,payload,expected):
        if payload['method']=='tools/list' and url in WIND_URLS.values():
            self.calls.append((url,headers,payload))
            return {'jsonrpc':'2.0','id':expected,'result':{'tools':wind_schema_tools(url)}},None
        if payload['method']=='tools/call' and payload['params']['name'] in set(WIND_QUERY_TOOLS)|{'get_stock_price_indicators','get_index_price_indicators','get_fund_price_indicators'}:
            self.calls.append((url,headers,payload))
            table=wind_table()
            if 'ETF' in payload['params']['arguments'].get('question',''):
                table['rows'][0][0]='TEST-FUND';table['rows'][0][1]='测试半导体ETF'
            return {'jsonrpc':'2.0','id':expected,'result':{'content':[{'type':'text','text':json.dumps([table],ensure_ascii=False)}]}},None
        return super().__call__(url,headers,payload,expected)


class MarketReportTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.transport=WindTransport()
        self.integration=Integrations(self.temp.name,self.transport)
        self.integration.save_market('owner',{'type':'api','provider':'wind','name':'我的研究终端','apiKey':'PRIVATE_TEST_KEY'})
        self.planner=IntentPlanner(ModelConfig())

    def tearDown(self):self.temp.cleanup()

    def test_wind_mcp_json_text_becomes_quote_and_complete_metrics(self):
        payload={'content':[{'type':'text','text':json.dumps([wind_table()],ensure_ascii=False)}]}
        normalized=normalize_market_data(payload);quote=normalized['quotes'][0]
        self.assertEqual(quote['symbol'],'NVDA.O');self.assertEqual(quote['price'],149.3)
        self.assertEqual(quote['changePercent'],-3.91);self.assertEqual(quote['currency'],'USD')
        self.assertEqual(quote['asOf'],'2026-11-25 20:01:00')
        text=evidence_summary(normalized)
        self.assertIn('15.9',text);self.assertIn('-20.83',text);self.assertIn('PE(TTM)',text)
        self.assertNotIn('"columns"',text);self.assertNotIn('"rows"',text)
        self.assertEqual(normalized['news'],[])

    def test_nested_string_tables_keep_zero_and_missing_values(self):
        table=wind_table();table['rows'][0][2]=0;table['rows'][0][7]=None
        data={'structuredContent':{'data':json.dumps([table],ensure_ascii=False)}}
        normalized=normalize_market_data(data)
        self.assertEqual(normalized['quotes'][0]['changePercent'],0)
        self.assertIsNone(normalized['tables'][0]['rows'][0][7])

    def test_native_research_requests_sector_fields_and_products_not_only_tickers(self):
        result=answer_market(self.integration,'owner','用万得分析美国半导体行情，有推荐的产品吗',[],self.planner)
        self.assertEqual(len(result['marketResearch']['entries']),3)
        args=[call[2]['params'].get('arguments',{}) for call in self.transport.calls if call[2]['method']=='tools/call']
        self.assertTrue(any('PE(TTM)' in str(a) for a in args));self.assertTrue(any('费用' in str(a) for a in args))
        report=result['marketResearch']['report']
        self.assertIn('## 一、结论先看',report['markdown']);self.assertIn('## 四、产品参考',report['markdown'])
        self.assertIn('149.3',report['markdown']);self.assertNotIn('"columns"',report['markdown'])
        self.assertEqual(report['sourceCount'],3);self.assertNotIn('PRIVATE_TEST_KEY',str(result))

    def test_capability_followup_uses_current_account_configuration_without_model_guess(self):
        for message in ['你不能调用万得的数据吗','之前不是接入了 Wind 吗，能调用吗','你能读取新浪财经吗']:
            self.assertTrue(capability_question(message))
        self.assertFalse(capability_question('可以调用万得分析美国半导体行情吗'))
        result=answer_market(self.integration,'owner','之前不是接入了万得吗，不能调用吗',[],self.planner,{'subject':'美国半导体','sector':'us-semiconductors'})
        self.assertIn('当前账户已接入',result['reply']);self.assertIn('我的研究终端',result['reply'])
        self.assertEqual(self.transport.calls,[])
        short=answer_market(self.integration,'owner','不能调用吗',[],self.planner,{'subject':'美国半导体'})
        self.assertIn('当前账户已接入',short['reply'])
        other=answer_market(self.integration,'other','可以调用万得吗',[],self.planner)
        self.assertNotIn('我的研究终端',other['reply'])

    def test_slow_data_still_reaches_selected_model_and_report(self):
        called=[]
        class Planner:
            config=type('Config',(),{'api_key':'MODEL_TEST_KEY'})()
            def answer_market(self,message,history,evidence):
                called.append(evidence)
                return {'mode':'llm_market','reply':'## 结论\n**样本偏弱**，仍需核对需求证据。[R1]'}
        clock=iter([0]+[30]*40)
        with patch('backend.market_assistant.time.monotonic',side_effect=lambda:next(clock,30)):
            result=answer_market(self.integration,'owner','查英伟达最新股价',[],Planner())
        self.assertTrue(called);self.assertEqual(result['mode'],'llm_market')
        self.assertEqual(result['marketResearch']['report']['synthesis'],'model')
        self.assertIn('USD',called[0]['evidence']);self.assertNotIn('PRIVATE_TEST_KEY',str(called))

    def test_unknown_citations_are_rejected_in_model_answer(self):
        sources=[{'id':'R1'}]
        self.assertTrue(cited_answer('样本回调，原因仍需进一步证据。[R1]',sources))
        self.assertFalse(cited_answer('不存在的参考文献。[R99]',sources))
        self.assertFalse(cited_answer('没有引用的断言。',sources))

    def test_user_anthropic_valuation_question_routes_to_wind_with_chinese_adjacent_names(self):
        message='目前anthropic是被低估了还是高估了？结合wind的数据来分析一下'
        self.integration.save_market('owner',{'type':'api','provider':'sina','apiKey':'OTHER_SOURCE_KEY'})
        self.assertEqual(market_question(message)['subject'],'Anthropic')
        result=answer_market(self.integration,'owner',message,[],self.planner)
        self.assertIn('marketResearch',result);self.assertEqual(result['marketResearch']['query'],'Anthropic')
        entries=result['marketResearch']['entries']
        self.assertEqual({e['purpose'] for e in entries},{'products','news'})
        self.assertTrue(all(e['provider']=='我的研究终端' for e in entries))
        calls=[c for c in self.transport.calls if c[2]['method']=='tools/call']
        self.assertTrue(any('上市或交易状态' in str(c[2]) for c in calls))
        self.assertTrue(all(c[0].startswith('https://mcp.wind.com.cn/') for c in calls))
        self.assertNotIn('"ANT"',str(calls))

    def test_unrecognised_research_can_use_model_routing_but_chat_does_not_call_vendor(self):
        decisions=[]
        class Planner:
            config=type('Config',(),{'api_key':'MODEL_TEST'})()
            def route_market(self,message,context):
                decisions.append(context)
                return {'route':'market','subject':'研究主题','scope':'资料范围','tasks':[{'purpose':'news','query':'研究主题'}]} if '前景' in message else {'route':'chat'}
            def answer_market(self,*args):return {'mode':'llm_market','reply':'## 结论\n请核对原文。[R1]'}
        result=answer_market(self.integration,'owner','这家企业前景怎么样',[],Planner())
        self.assertIn('marketResearch',result);self.assertTrue(decisions)
        count=len(self.transport.calls)
        self.assertIsNone(answer_market(self.integration,'owner','今晚吃什么',[],Planner()))
        self.assertEqual(len(self.transport.calls),count)
        self.assertNotIn('PRIVATE_TEST_KEY',str(decisions))

    def test_valuation_without_explicit_provider_still_fetches_financial_evidence(self):
        for message in ['Anthropic被高估了吗','这家公司是不是被低估了','有什么理财产品可以比较']:
            self.assertIsNotNone(market_question(message))


class BankReportHTTPTests(unittest.TestCase):
    setUp=fixtures.MarketDialogueHTTPTests.setUp
    tearDown=fixtures.MarketDialogueHTTPTests.tearDown
    call=fixtures.MarketDialogueHTTPTests.call

    def test_bank_assistant_automatically_fetches_wind_for_the_reported_question(self):
        self.server.integrations.transport=WindTransport()
        session=self.call('POST','/api/sessions',{'persona':'C'})[1];token=session['token']
        self.call('PUT','/api/profile',{**session['snapshot']['profile'],'readConsent':True},token)
        self.call('POST','/api/integrations/markets',{'type':'api','provider':'wind','apiKey':'TEST_WIND'},token)
        status,result=self.call('POST','/api/agent',{'message':'目前anthropic是被低估了还是高估了？结合wind的数据来分析一下','requestKey':'anthropic-valuation'},token)
        self.assertEqual(status,200);self.assertEqual(result['marketResearch']['query'],'Anthropic')
        self.assertTrue(result['marketResearch']['entries']);self.assertIn('report',result['marketResearch'])

    def test_both_assistants_use_same_wind_parser_and_historical_capability_followup(self):
        self.server.integrations.transport=WindTransport()
        session=self.call('POST','/api/sessions',{'persona':'C'})[1];token=session['token']
        self.call('PUT','/api/profile',{**session['snapshot']['profile'],'readConsent':True},token)
        self.call('POST','/api/integrations/markets',{'type':'api','provider':'wind','apiKey':'PRIVATE_WIND'},token)
        before=self.call('GET','/api/state',token=token)[1]
        for endpoint,key in [('/api/agent','bank'),('/api/integrations/chat','finance')]:
            status,first=self.call('POST',endpoint,{'message':'美国半导体市场行情如何，有什么产品可参考','requestKey':'report-'+key},token)
            self.assertEqual(status,200);self.assertIn('report',first['marketResearch'])
            self.assertIn('149.3',first['reply']);self.assertNotIn('"columns"',first['reply'])
            status,follow=self.call('POST',endpoint,{'message':'之前不是已经接入万得了吗，不能调用吗','requestKey':'cap-'+key,
                'conversationId':first['conversation']['id'],'conversationVersion':first['conversation']['version']},token)
            self.assertEqual(status,200);self.assertIn('当前账户已接入',follow['reply'])
            self.assertNotIn('没有调用',follow['reply'])
        self.assertEqual(self.call('GET','/api/state',token=token)[1],before)


if __name__=='__main__':unittest.main()
