"""Official catalog roles and US recovery: lookup hints never become data."""
import json
import tempfile
import unittest

from backend.integrations import Integrations, TerminalMarket
from backend.ifind_market import IfindMarket
from backend.market_assistant import answer_market
from backend.market_evidence import normalize_market_data
from backend.market_formats import market_of
from backend.provider_routes import question_arguments, IFIND_URLS
from backend.model import IntentPlanner, ModelConfig
from tests.test_vendor_formats import ifind


def tool(name,**properties):
    return {'name':name,'description':'只读金融数据查询','inputSchema':{'type':'object',
        'properties':{'query':{'type':'string'},**properties},'required':['query',*properties]}}


class USCatalogTransport:
    def __init__(self,provider,indices=False,deny=False):
        self.provider=provider;self.calls=[];self.indices=indices;self.deny=deny

    def __call__(self,url,headers,payload,expected):
        method=payload['method']
        if method=='initialize':result={'protocolVersion':'2025-11-25'}
        elif method=='notifications/initialized':return {},None
        elif method=='tools/list':
            if self.provider=='eastmoney':
                names=['mx_us_finance_data','mx_fund_finance_data','mx_comprehensive_finance_data','mx_finance_search_news']
                if self.indices:names.append('mx_index_block_finance_data')
            elif url==IFIND_URLS['finance']:names=['get_stock_summary']
            elif url==IFIND_URLS['index']:names=['index_data','sector_data']
            elif url==IFIND_URLS['global-stock']:names=['search_global_stocks','global_stock_profile','global_stock_quotes','global_stock_financial','global_stock_events']
            elif url==IFIND_URLS['fund']:names=['search_funds','get_fund_profile','get_fund_market_performance','get_fund_ownership','get_fund_portfolio','get_fund_company_info']
            else:names=['search_news']
            result={'tools':[tool(n) for n in names]}
        else:
            name=payload['params']['name'];q=payload['params']['arguments']['query'];self.calls.append((name,q,url))
            if self.deny:
                from backend.service import BankError
                raise BankError(429,'MCP_RATE_LIMITED','测试额度不足')
            if name=='get_fund_company_info':raise AssertionError('Manager info is not fund discovery')
            if name in {'search_news','mx_finance_search_news'}:result=ifind('美国AI行业测试资讯：基本面与估值需要分别研究。')
            elif self.indices and name in {'mx_index_block_finance_data','index_data'}:
                result=ifind('|证券代码|证券简称|日期|收盘价|\n|---|---|---|---|\n|TEST.GI|测试美国AI指数|20261127|100|')
            elif ('AIQ' in q or 'BOTZ' in q) and name in {'mx_us_finance_data','mx_fund_finance_data','mx_comprehensive_finance_data','search_funds','get_fund_profile','get_fund_market_performance'}:
                result=ifind('|证券代码|证券简称|跟踪指数名称|上市交易所|单位净值|净值日期|管理费率(%)|\n'
                             '|---|---|---|---|---|---|---|\n|AIQ.P|Global X Artificial Intelligence ETF|Artificial Intelligence Index|NYSE Arca|30|20261126|0.6|')
            elif 'NVDA' in q and name in {'mx_us_finance_data','global_stock_quotes','global_stock_financial','global_stock_profile'}:
                result=ifind('|证券代码|证券简称|日期|收盘价（单位：美元）|市盈率(TTM)|交易币种|\n'
                             '|---|---|---|---|---|---|\n|NVDA.O|测试英伟达|20261127|150|25|USD|')
            else:result=ifind('# 请求结果\n抱歉，本次数据查询请求结果为空')
        return {'id':expected,'result':result},None


class USMarketCapabilitiesTests(unittest.TestCase):
    def test_us_ai_index_miss_recovers_real_company_samples_in_both_providers(self):
        for provider in ('ifind','eastmoney'):
            with self.subTest(provider=provider):
                transport=USCatalogTransport(provider)
                adapter=IfindMarket({'apiKey':'TEST'},transport) if provider=='ifind' else TerminalMarket({'provider':provider,'apiKey':'TEST'},transport)
                result=adapter.query({'_purpose':'quotes'},'美国AI行业指数 最近收盘及市盈率')
                self.assertEqual(result['retrievalScope'],'company_samples')
                n=normalize_market_data(result,'美国AI行业指数')
                self.assertEqual(n['quotes'][0]['symbol'],'NVDA.O')
                self.assertEqual(n['quotes'][0]['kind'],'标的')
                self.assertLessEqual(len(transport.calls),12)
                self.assertTrue(any('global_stock_quotes'==name or 'mx_us_finance_data'==name for name,_,_ in transport.calls))
                self.assertFalse(any(name=='get_stock_summary' for name,_,_ in transport.calls))

    def test_us_funds_expand_to_concrete_names_instead_of_repeating_ai_index_words(self):
        for provider in ('ifind','eastmoney'):
            with self.subTest(provider=provider):
                transport=USCatalogTransport(provider)
                adapter=IfindMarket({'apiKey':'TEST'},transport) if provider=='ifind' else TerminalMarket({'provider':provider,'apiKey':'TEST'},transport)
                result=adapter.query({'_purpose':'products'},'美国人工智能主题ETF 基金名称与代码')
                n=normalize_market_data(result,'美国人工智能主题ETF')
                self.assertEqual(n['products'][0]['symbol'],'AIQ.P')
                self.assertTrue(any('AIQ' in q for _,q,_ in transport.calls))
                self.assertFalse(any(name=='get_fund_company_info' for name,_,_ in transport.calls))

    def test_shared_answer_path_keeps_usa_samples_products_and_their_references(self):
        for provider in ('ifind','eastmoney'):
            with self.subTest(provider=provider),tempfile.TemporaryDirectory() as root:
                transport=USCatalogTransport(provider)
                integration=Integrations(root,transport)
                integration.save_market('u',{'type':'api','provider':provider,'apiKey':'TEST'})
                response=answer_market(integration,'u','对比美国和中国AI行业行情，并推荐ETF基金',[],IntentPlanner(ModelConfig()))
                research=response['marketResearch']
                us=[e for e in research['entries'] if '美国' in e['requestedQuery']]
                self.assertTrue(any(e['normalized']['quotes'] for e in us if e['purpose']=='quotes'))
                self.assertTrue(any(p['symbol']=='AIQ.P' for p in research['productCandidates']))
                self.assertIn('代表公司行情',str(research['coverage']))
                self.assertIn('不代表完整行业指数',research['evidence'])
                self.assertIn('retrievalScope',str(research['report']['sources']))

    def test_index_block_tool_is_used_if_advertised_and_not_fabricated_when_missing(self):
        for available in (True,False):
            transport=USCatalogTransport('eastmoney',indices=available)
            result=TerminalMarket({'provider':'eastmoney','apiKey':'TEST'},transport).query({'_purpose':'quotes'},'美国AI行业指数')
            names=[name for name,_,_ in transport.calls]
            self.assertEqual('mx_index_block_finance_data' in names,available)
            self.assertNotIn('mx_index_finance_data',names)
            self.assertFalse(any(o.get('code')=='MCP_TOOL_UNAVAILABLE' for o in result['toolOutcomes']))

    def test_required_security_type_is_bound_from_enum_and_context_not_default_stock(self):
        t=tool('get_security_indicators',security_type={'type':'string','enum':['stock','global_stock','fund','index'],'default':'stock'})
        self.assertEqual(question_arguments(t,'美国 NVDA 股票行情')['security_type'],'global_stock')
        self.assertEqual(question_arguments(t,'美国AIQ ETF基金净值')['security_type'],'fund')
        self.assertEqual(question_arguments(t,'美国半导体行业指数')['security_type'],'index')
        t['inputSchema']['required']=['query']
        self.assertEqual(question_arguments(t,'美国 NVDA 股票行情')['security_type'],'global_stock')

    def test_discovery_exposes_specialists_even_when_comprehensive_endpoint_works(self):
        tools,errors=IfindMarket({'apiKey':'TEST'},USCatalogTransport('ifind')).tools()
        names={t['name'] for t in tools}
        self.assertIn('global_stock_quotes',names);self.assertIn('get_fund_market_performance',names)
        self.assertIn('search_funds',names);self.assertFalse(errors)

    def test_japanese_fund_is_not_a_verified_us_listing_and_cn_tables_do_not_leak(self):
        n=normalize_market_data({'columns':['证券代码','证券简称','上市交易所'],
              'items':[['2243.T','Global X半导体ETF','东京证券交易所'],['588420.SH','中国人工智能ETF','上交所']]},'美国半导体ETF')
        self.assertEqual(market_of('2243.T'),'jp')
        self.assertFalse(n['products']);self.assertFalse(n['tables'])

    def test_permission_or_quota_failure_is_not_retried_as_a_synonym_problem(self):
        for provider in ('ifind','eastmoney'):
            transport=USCatalogTransport(provider,deny=True)
            adapter=IfindMarket({'apiKey':'TEST'},transport) if provider=='ifind' else TerminalMarket({'provider':provider,'apiKey':'TEST'},transport)
            from backend.service import BankError
            with self.assertRaises(BankError):adapter.query({'_purpose':'quotes'},'美国AI行业指数')
            self.assertEqual(len(transport.calls),1)


if __name__=='__main__':unittest.main()
