"""Regression contracts from observed iFinD and Eastmoney MCP responses.

Fixtures contain public financial fields only, never credentials or sessions.
"""
import json
import re
import unittest
import tempfile

from backend.market_evidence import normalize_market_data, evidence_summary
from backend.market_search import evidence_problem, valid_rewrite
from backend.provider_routes import question_arguments, eastmoney_route, IFIND_URLS
from backend.ifind_market import IfindMarket
from backend.integrations import Integrations
from backend.market_assistant import answer_market
from backend.model import IntentPlanner, ModelConfig


def ifind(answer, definitions=None):
    return {'content':[{'type':'text','text':json.dumps({'code':1,'msg':'success','subCode':None,
            'data':{'answer':answer,'indicators_params':definitions or {}}},ensure_ascii=False)}]}


class VendorFormatTests(unittest.TestCase):
    def test_ifind_answer_markdown_preserves_quotes_and_distinct_valuation_bases(self):
        raw=ifind('|证券代码|证券简称|日期|收盘价（单位：元）|市盈率（PE，TTM）|\n'
                  '|---|---|---|---|---|\n|865053.TI|半导体概念[US]|20261127|6233.135|21.9201|',
                  {'市盈率（PE，TTM）':{'TTM基准日':'报表公告日期'}})
        n=normalize_market_data(raw,'美国半导体行业指数')
        self.assertEqual(n['quotes'][0]['symbol'],'865053.TI')
        self.assertEqual(n['quotes'][0]['asOf'],'2026-11-27')
        self.assertEqual(n['quotes'][0]['currency'],'')  # Source 元 is not USD.
        self.assertFalse(n['products'])
        self.assertFalse(normalize_market_data({'symbol':'SMHC.O','name':'VanEck中国半导体ETF','tracking':'中国半导体25指数'},'美国半导体ETF')['products'])
        summary=evidence_summary(n)
        self.assertIn('21.9201',summary);self.assertIn('报表公告日期',summary)

    def test_ifind_nested_key_value_fund_information_is_an_actual_candidate(self):
        raw=ifind({'summary':'匹配资料节点','sub_answer_1':
            '【招商中证半导体产业ETF】基本资料\n|基金简称|芯片设备|基金投资类型|被动指数型股票基金|\n'
            '|---|---|---|---|\n|基金代码|561980|上市市场|上交所|\n'
            '|业绩比较标准|中证半导体产业指数收益率|管理费率（单位：%）|0|',
            'sub_answer_2':'|证券代码|证券简称|跟踪指数名称|\n|---|---|---|\n'
                           '|SMHC.O|VanEck中国半导体ETF|中国半导体25指数|'})
        n=normalize_market_data(raw,'中国A股半导体ETF')
        self.assertEqual(len(n['products']),1)
        p=n['products'][0]
        self.assertEqual(p['symbol'],'561980');self.assertIn('半导体',p['tracking'])
        self.assertEqual(p['fee'],'0 %')
        self.assertEqual(evidence_problem(n,'products','中国半导体ETF'),'')

    def test_status_one_and_explicit_empty_guidance_are_not_securities_or_success(self):
        raw=ifind('# 请求结果\n抱歉，本次热门资讯查询请求结果为空\n# 推荐尝试\n采用简洁关键词')
        n=normalize_market_data(raw)
        self.assertFalse(n['products']);self.assertEqual(evidence_problem(n,'news','半导体'),'empty')

    def test_markdown_empty_trailing_field_keeps_real_fund_row(self):
        n=normalize_market_data(ifind('|基金代码|基金名称|管理费率|\n|---|---|---|\n|561980.SH|半导体ETF||'))
        self.assertEqual(n['products'][0]['symbol'],'561980.SH')
        self.assertEqual(n['products'][0]['fee'],'')

    def test_eastmoney_items_rank_before_preview_and_keep_field_dates_and_units(self):
        columns=['代码','名称','最新价-2026.11.27','单位净值-2026.11.27','资产规模(元)-2026.11.26',
                 '成交额(元)-2026.11.27','溢价(元)-2026.11.27','管理费率(%)']
        unrelated=[[str(510000+i),'其他行业ETF','1.0','1.0','1亿','10万','0.01','0.5'] for i in range(350)]
        raw={'data':[{'columns':columns,'items':unrelated+[
            ['588170','科创半导体ETF华夏','0.739','0.6170|2026-11-26','437.12亿','164.67亿','0.122','0']]}]}
        n=normalize_market_data(raw,'中国半导体ETF')
        self.assertEqual(len(n['products']),1);p=n['products'][0]
        self.assertEqual(p['symbol'],'588170');self.assertEqual(p['price'],'0.739')
        self.assertEqual(p['asOf'],'2026-11-27');self.assertEqual(p['navDate'],'2026-11-26')
        self.assertEqual(p['size'],'437.12亿 元');self.assertEqual(p['sizeDate'],'2026-11-26')
        self.assertEqual(p['fee'],'0 %');self.assertEqual(p['premium'],'')
        self.assertEqual(n['tables'][0]['totalRows'],351)
        self.assertTrue(n['previewTruncated'])
        self.assertEqual(n['tables'][0]['rows'][0][0],'588170')

    def test_wrong_market_or_unrelated_funds_do_not_end_product_search(self):
        raw={'columns':['代码','名称'],'items':[['588170','半导体ETF']]}
        n=normalize_market_data(raw)
        self.assertEqual(evidence_problem(n,'products','美国半导体ETF'),'market_mismatch')
        n=normalize_market_data(raw,'美国半导体ETF')
        self.assertFalse(n['products'])
        n=normalize_market_data({'symbol':'510001','name':'医药ETF'})
        self.assertEqual(evidence_problem(n,'products','中国半导体ETF'),'unrelated_funds')
        self.assertEqual(evidence_problem(normalize_market_data('有ETF信息，但未返回名称和代码'),'products','半导体ETF'),'unconfirmed_fund_identity')

    def test_rewrite_cannot_change_single_market_into_a_comparison(self):
        self.assertFalse(valid_rewrite('中美半导体ETF','中国半导体ETF'))
        self.assertFalse(valid_rewrite('美国半导体ETF','中国半导体ETF'))
        self.assertTrue(valid_rewrite('中国芯片ETF','中国半导体ETF'))

    def test_eastmoney_uses_real_index_tool_and_us_fund_coverage(self):
        self.assertNotIn('mx_index_finance_data',eastmoney_route('quotes','中国半导体行业指数'))
        self.assertEqual(eastmoney_route('products','美国 SOXX SMH 基金名称')[0],'mx_us_finance_data')

    def test_trending_news_uses_short_keyword_and_schema_supported_window(self):
        tool={'name':'search_trending_news','inputSchema':{'properties':{'keyword':{'type':'string'},
              'size':{'type':'number'},'time_scope':{'type':'string','enum':['24小时','近一周']}},'required':['size']}}
        arguments=question_arguments(tool,'美国 半导体 芯片行业：最新业绩、需求、估值与政策研究，标明公司和时间')
        self.assertEqual(arguments,{'keyword':'半导体','size':8,'time_scope':'近一周'})
        self.assertNotIn('industry_name',arguments)

    def test_ifind_empty_comprehensive_result_continues_to_specialist_domain(self):
        calls=[]
        def transport(url,headers,payload,expected):
            calls.append((url,payload))
            if payload['method']=='tools/list':
                result={'tools':[{'name':'news_search','inputSchema':{'properties':{'query':{'type':'string'}},'required':['query']}}]}
            else:
                result=ifind('# 请求结果\n抱歉，本次热门资讯查询请求结果为空') if url==IFIND_URLS['finance'] else ifind('半导体行业研究：需求与估值。')
            return {'id':expected,'result':result},None
        result=IfindMarket({'apiKey':'TEST_ONLY'},transport).query({'_purpose':'news'},'半导体新闻')
        self.assertEqual([o['status'] for o in result['toolOutcomes']],['empty','returned'])
        self.assertEqual([u for u,p in calls if p['method']=='tools/call'],[IFIND_URLS['finance'],IFIND_URLS['news']])

    def test_both_assistant_path_discovers_funds_then_enriches_confirmed_codes(self):
        for provider in ('eastmoney','ifind'):
            with self.subTest(provider=provider),tempfile.TemporaryDirectory() as root:
                calls=[]
                def transport(url,headers,payload,expected):
                    method=payload['method']
                    if method=='initialize':result={'protocolVersion':'2025-11-25'}
                    elif method=='notifications/initialized':return {},None
                    elif method=='tools/list':
                        names=['fund_data','index_data','news_search'] if provider=='ifind' else [
                            'mx_stocks_screener','mx_fund_finance_data','mx_comprehensive_finance_data','mx_finance_search_news']
                        result={'tools':[{'name':n,'inputSchema':{'properties':{'query':{'type':'string'}},'required':['query']}} for n in names]}
                    else:
                        name=payload['params']['name'];query=payload['params']['arguments']['query'];calls.append((name,query))
                        if 'news' in name:result=ifind('半导体行业资讯：测试数据，需求与风险并存。')
                        elif re.search(r'ETF|基金|561980',query,re.I):
                            metric='561980' in query
                            table={'columns':['基金代码','基金名称','跟踪指数名称']+(['单位净值','净值日期','管理费率(%)'] if metric else []),
                                   'items':[['561980.SH','测试半导体ETF','测试半导体指数']+(['1.2','20261126','0.2'] if metric else [])]}
                            result={'content':[{'type':'text','text':json.dumps({'data':[table]},ensure_ascii=False)}]} if provider=='eastmoney' else ifind(
                                '|基金代码|基金名称|跟踪指数名称|'+('单位净值|净值日期|管理费率（单位：%）|' if metric else '')+'\n'
                                '|---|---|---|'+('---|---|---|' if metric else '')+'\n'
                                '|561980.SH|测试半导体ETF|测试半导体指数|'+('1.2|20261126|0.2|' if metric else ''))
                        else:result=ifind('|证券代码|证券简称|收盘价|日期|\n|---|---|---|---|\n|TEST.GI|测试指数|100|20261127|')
                    return {'id':expected,'result':result},None
                integration=Integrations(root,transport)
                integration.save_market('owner',{'type':'api','provider':provider,'apiKey':'PUBLIC_TEST_PLACEHOLDER'})
                response=answer_market(integration,'owner','推荐中国半导体ETF基金',[],IntentPlanner(ModelConfig()))
                products=response['marketResearch']['productCandidates']
                self.assertTrue(products)
                self.assertEqual(products[0]['symbol'],'561980.SH')
                self.assertEqual(products[0]['nav'],'1.2')
                self.assertEqual(products[0]['fee'],'0.2 %')
                self.assertEqual(products[0]['navDate'],'2026-11-26')
                self.assertTrue(any('561980.SH' in q for _,q in calls))
                self.assertTrue(any(e.get('metricResultRef') for e in response['marketResearch']['entries']))


if __name__=='__main__':unittest.main()
