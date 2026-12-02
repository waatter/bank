"""Specialist contracts, real Wind field shapes, partial results and isolation."""
import json
import tempfile
import unittest
from unittest.mock import patch

from backend.integrations import Integrations, MarketMCP
from backend.market_evidence import normalize_market_data, evidence_summary
from backend.provider_routes import wind_route, eastmoney_route, WIND_URLS, EASTMONEY_READS, asset_type
from backend.service import BankError
from tests.test_market_report import wind_schema_tools
from tests import test_market_assistant as http_fixtures


class ProviderTransport:
    def __init__(self):self.calls=[];self.denied=set();self.limited=set()
    def __call__(self,url,headers,payload,expected):
        self.calls.append((url,headers,payload))
        method=payload['method']
        if method=='initialize':value={'protocolVersion':'2025-11-25'}
        elif method=='notifications/initialized':return {},None
        elif method=='tools/list':
            tools=wind_schema_tools(url) if url in WIND_URLS.values() else [
                {'name':name,'inputSchema':{'type':'object','properties':{'query':{'type':'string'}},'required':['query']}}
                for name in EASTMONEY_READS]
            value={'tools':tools}
        else:
            name=payload['params']['name']
            if name in self.denied:raise BankError(502,'MCP_ACCESS_DENIED','模拟模块未授权')
            if name in self.limited:raise BankError(429,'MCP_RATE_LIMITED','模拟额度限制')
            if name=='search_funds':
                table={'columns':['基金代码','基金全称','跟踪指数名称'],
                       'rows':[['159995.SZ','测试芯片ETF','测试芯片指数']]}
            elif name=='get_fund_info':
                table={'columns':[{'name':'基金代码'},{'name':'基金全称'},{'name':'管理费率','unit':'%'}],
                       'rows':[['159995.SZ','测试芯片ETF',0]]}
            elif name=='get_fund_performance':
                table={'columns':['基金代码','基金全称','单位净值','净值日期','年初至今收益','近1月收益','折溢价率'],
                       'rows':[['159995.SZ','测试芯片ETF',1.23,'20261126',5,0,'1%'],
                               ['OTHER','不相关ETF',99,'20261126',99,99,'99%']]}
            elif name=='get_fund_holders':
                table={'columns':[{'name':'基金代码'},{'name':'基金规模','unit':'亿元'}],
                       'rows':[['159995.SZ',12]]}
            elif name=='get_index_basicinfo':
                table={'columns':['Wind代码','证券简称'],'rows':[['TEST.GI','测试指数']]}
            elif name=='get_index_price_indicators':
                table={'columns':['Wind代码','证券简称','最新交易日收盘价','交易时间','交易币种'],
                       'rows':[['TEST.GI','测试指数',123,'20261126 15:00:00','CNY']]}
            elif name=='query_economic_indicator_data':
                value={'structuredContent':{'metrics':[{'meta':{'name':'伦敦黄金价格','unit':'美元/盎司','freq':'M'},
                                                       'date':['2026-10'],'value':[200]}]}}
                return {'id':expected,'result':value},None
            else:
                table={'columns':['Wind代码','证券简称','最新交易日收盘价','近1月收益','最新交易日市盈率','交易时间'],
                       'rows':[['NVDA.O','测试公司',10,2,20,'20261126 16:00:00']]}
            value={'structuredContent':table}
        return {'id':expected,'result':value},None


class ProviderCapabilityTests(unittest.TestCase):
    def test_fast_name_only_fund_discovery_does_not_run_three_metric_modules(self):
        result=self.query('products','中国芯片ETF 仅查询名称、代码、跟踪对象；最多3只。')
        self.assertEqual([c['name'] for c in self.calls()],['search_funds'])
        self.assertFalse(result['data']['specialistEnrichment'])

    def test_fund_enrichment_asks_actual_metrics_instead_of_repeating_name_query(self):
        self.query('products','中国芯片ETF候选的名称和代码；最多3只。')
        calls={c['name']:c['arguments'] for c in self.calls()}
        self.assertIn('管理费率',calls['get_fund_info']['question'])
        self.assertIn('净值日期',calls['get_fund_performance']['question'])
        self.assertIn('年初至今收益',calls['get_fund_performance']['question'])
        self.assertTrue(all(len(c['question'])<=200 for c in calls.values() if 'question' in c))

    def test_complete_index_core_fields_stop_duplicate_module_reads(self):
        original=self.transport.__call__
        def transport(url,headers,payload,expected):
            if payload['method']=='tools/call' and payload['params']['name']=='get_index_basicinfo':
                self.transport.calls.append((url,headers,payload))
                return {'id':expected,'result':{'structuredContent':{'columns':['Wind代码','证券简称','2026年12月1日收盘价','2026年12月1日涨跌幅','2026年12月1日市盈率','日期','交易币种'],
                    'rows':[['TEST.GI','测试芯片指数',100,2,18,'20261201','CNY']]}}},None
            return original(url,headers,payload,expected)
        self.integrations.transport=transport
        result=self.query('quotes','中国芯片行业指数 收盘价、涨跌幅、市盈率；最多3个，附日期币种。')
        self.assertEqual([c['name'] for c in self.calls()],['get_index_basicinfo'])
        quote=normalize_market_data(result['data'])['quotes'][0]
        self.assertEqual((quote['price'],quote['pe']),(100,18))

    def test_prefixed_dates_keep_pe_and_reject_invalid_current_snapshots(self):
        table={'columns':['Wind代码','证券简称','2026年12月1日收盘价','2026年12月1日涨跌幅','2026年12月1日市盈率','市盈率PE_TTM时间','交易时间'],
               'rows':[['ACTIVE.GI','测试指数',100,2,18,'2026-11-30','20261130 16:00:00'],
                       ['OLD.GI','测试退市指数',100,1,20,'2024-11-22','20241122 16:00:00'],
                       ['ZERO.GI','无效零值指数',0,0,0,'0','0 00:00:00']]}
        n=normalize_market_data(table)
        self.assertEqual([q['symbol'] for q in n['quotes']],['ACTIVE.GI'])
        self.assertEqual(n['quotes'][0]['pe'],18)
        self.assertEqual(n['quotes'][0]['peDate'],'2026-11-30')
        self.assertIn('市盈率：18',evidence_summary(n,800))
        self.assertEqual(len(n['tables'][0]['rows']),3)

    def test_vendor_country_codes_filter_the_requested_market(self):
        table={'columns':['Wind代码','证券简称','上市地所属国家或地区代码','2026年12月1日收盘价','2026年12月1日市盈率','日期'],
               'rows':[['USINDEX.WI','测试芯片指数','US',100,18,'20261201'],['CNINDEX.WI','测试芯片指数','CN',200,25,'20261201']]}
        n=normalize_market_data(table,'美国芯片行业指数')
        self.assertEqual([q['symbol'] for q in n['quotes']],['USINDEX.WI'])

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.transport=ProviderTransport()
        self.integrations=Integrations(self.temp.name,self.transport)
        self.source=self.integrations.save_market('owner',{'type':'api','provider':'wind','apiKey':'PRIVATE_FIXTURE_KEY'})['markets'][0]['id']
    def tearDown(self):self.temp.cleanup()
    def query(self,purpose,text):return self.integrations.market_request('owner',self.source,purpose,text)
    def calls(self):return [c[2]['params'] for c in self.transport.calls if c[2]['method']=='tools/call']

    def test_fund_search_resolves_then_enriches_actual_codes_across_three_modules(self):
        result=self.query('products','中国芯片ETF候选的名称和代码')
        calls=self.calls();self.assertEqual([c['name'] for c in calls],['search_funds','get_fund_info','get_fund_performance','get_fund_holders'])
        self.assertTrue(all('159995.SZ' in c['arguments']['question'] for c in calls[1:]))
        n=normalize_market_data(result['data']);self.assertEqual(len(n['products']),1)
        fund=n['products'][0]
        self.assertEqual((fund['nav'],fund['fee'],fund['size']),(1.23,'0 %','12 亿元'))
        self.assertEqual((fund['ytd'],fund['return1m']),( '5','0'))
        self.assertNotIn('OTHER',str(n));self.assertNotIn('PRIVATE_FIXTURE_KEY',str(result))
        # Original response remains available, including the filtered-out row.
        full=self.integrations.full_result('owner',result['resultRef'])
        self.assertIn('OTHER',str(full));self.assertNotIn('PRIVATE_FIXTURE_KEY',str(full))

    def test_index_identity_is_resolved_before_snapshot_without_fabricated_codes(self):
        result=self.query('quotes','中国半导体行业指数：最近收盘、收益与市盈率')
        self.assertEqual([c['name'] for c in self.calls()],['get_index_basicinfo','get_index_technicals','get_index_fundamentals','get_index_price_indicators'])
        self.assertIn('TEST.GI',self.calls()[-1]['arguments']['windcode'])
        self.assertTrue(any(q['price']==123 for q in normalize_market_data(result['data'])['quotes']))

    def test_stock_uses_snapshot_fundamentals_technicals_not_aggregate_calculation(self):
        self.query('quotes','NVDA 最新行情和估值')
        self.assertEqual([c['name'] for c in self.calls()],['get_stock_price_indicators','get_stock_fundamentals','get_stock_technicals'])

    def test_economic_contract_and_monthly_series_cannot_be_realtime_gold(self):
        result=self.query('quotes','黄金价格与利率')
        self.assertEqual(self.calls()[0]['arguments']['observation'],'12')
        n=normalize_market_data(result['data']);self.assertFalse(n['quotes'])
        self.assertTrue(n['indicators'][0]['referenceOnly'])

    def test_denied_module_retains_prior_data_and_stops_further_calls(self):
        self.transport.denied={'get_fund_performance'}
        result=self.query('products','中国芯片ETF候选')
        self.assertIn('模拟模块未授权',result['data']['structuredContent']['notice'])
        self.assertTrue(normalize_market_data(result['data'])['products'])
        self.assertNotIn('get_fund_holders',[c['name'] for c in self.calls()])

    def test_rate_limit_is_not_retried_with_another_query(self):
        self.transport.limited={'get_stock_price_indicators'}
        with self.assertRaises(BankError):self.query('quotes','NVDA')
        self.assertEqual(len(self.calls()),1)

    def test_capability_discovery_covers_all_wind_domains_without_data_calls(self):
        result=self.integrations.market_request('owner',self.source)
        self.assertEqual({t['domain'] for t in result['tools']},set(WIND_URLS))
        self.assertFalse(self.calls());self.assertFalse(result['unavailable'])

    def test_complete_results_are_account_scoped_and_expire(self):
        value={'data':{'rows':list(range(350))}}
        ref=self.integrations._retain_result('owner',value)
        self.assertEqual(len(self.integrations.full_result('owner',ref)['data']['rows']),350)
        with self.assertRaises(BankError):self.integrations.full_result('other',ref)
        with patch('backend.integrations.time.monotonic',return_value=self.integrations.market_results[ref]['created']+1801):
            with self.assertRaises(BankError):self.integrations.full_result('owner',ref)

    def test_mcp_official_wind_uses_specialists_even_with_legacy_one_tool_mapping(self):
        saved=self.integrations.save_market('mcp',{'name':'Wind','url':WIND_URLS['analytics_data'],'token':'TEST_KEY','tools':{}})
        self.integrations.market_request('mcp',saved['markets'][0]['id'],'quotes','NVDA')
        self.assertNotIn('get_financial_data',[c['name'] for c in self.calls()])

    def test_eastmoney_does_not_send_a_shares_or_funds_to_us_tool(self):
        for purpose,q,expected in [('quotes','中国A股半导体股票','mx_ashare_finance_data'),('quotes','港股腾讯','mx_hk_finance_data'),
                                   ('quotes','美国NVDA','mx_us_finance_data'),('products','半导体ETF候选','mx_stocks_screener')]:
            self.assertEqual(eastmoney_route(purpose,q)[0],expected)
        saved=self.integrations.save_market('em',{'type':'api','provider':'eastmoney','apiKey':'PRIVATE_EM_KEY'})
        self.integrations.market_request('em',saved['markets'][0]['id'],'quotes','中国A股半导体股票')
        self.assertEqual(self.calls()[-2]['name'],'mx_ashare_finance_data')

    def test_historical_price_is_not_current_and_late_columns_are_read(self):
        cols=['Wind代码','证券简称']+['说明'+str(i) for i in range(25)]+['近一月收盘价','最新交易日收盘价','最新交易日市盈率','交易时间']
        row=['TEST.GI','测试指数']+['x']*25+[88,99,22,'20261126 15:00:00']
        n=normalize_market_data({'columns':cols,'rows':[row]})
        self.assertEqual(n['quotes'][0]['price'],99);self.assertIn('市盈率=22',evidence_summary(n))
        self.assertFalse(normalize_market_data({'columns':['Wind代码','近一月收盘价'],'rows':[['TEST',88]]})['quotes'])

    def test_negative_etf_instruction_does_not_route_index_question_to_funds(self):
        self.assertEqual(asset_type('美国半导体行业指数：不要用ETF价格冒充指数'),'index')
        self.assertEqual(wind_route('quotes','NVDA 2026-01-01至2026-02-01历史K线')[0][0],'get_stock_kline')

    def test_generic_ifind_automatches_readonly_fund_schema_and_rejects_trade(self):
        calls=[]
        def transport(url,headers,payload,expected):
            calls.append(payload)
            if payload['method']=='initialize':result={'protocolVersion':'2025-11-25'}
            elif payload['method']=='notifications/initialized':return {},None
            elif payload['method']=='tools/list':
                result={'tools':[{'name':name,'annotations':{'readOnlyHint':readonly,'destructiveHint':not readonly},
                    'inputSchema':{'type':'object','properties':{'question':{'type':'string'}},'required':['question']}}
                    for name,readonly in [('ifind_fund_data',True),('execute_fund_trade',True)]]}
            else:result={'structuredContent':{'基金代码':'TEST','基金名称':'测试ETF'}}
            return {'id':expected,'result':result},None
        client=MarketMCP({'url':'https://example.com/mcp'},transport)
        client.query({'_purpose':'products'},'芯片基金')
        self.assertEqual([c['params']['name'] for c in calls if c['method']=='tools/call'],['ifind_fund_data'])

    def test_structured_permission_and_quota_errors_are_not_empty_keyword_misses(self):
        from backend.integrations import check_mcp_result
        for message,code in [('permission denied','MCP_ACCESS_DENIED'),('quota exceeded','MCP_RATE_LIMITED')]:
            with self.assertRaises(BankError) as error:check_mcp_result({'structuredContent':{'error':message}})
            self.assertEqual(error.exception.code,code)

    def test_invalid_numeric_prices_and_status_codes_are_not_market_quotes(self):
        n=normalize_market_data({'code':200,'data':[{'symbol':'TEST','price':'N/A'},{'symbol':'TEST2','price':float('nan')}]})
        self.assertFalse(n['quotes']);self.assertNotIn('200',{p['symbol'] for p in n['products']})

    def test_sina_new_natural_language_read_tool_can_be_discovered_and_used(self):
        from backend.market_assistant import SinaMarket
        class SinaReadTransport(ProviderTransport):
            def __call__(self,url,headers,payload,expected):
                if payload['method']=='tools/list':
                    return {'id':expected,'result':{'tools':[{'name':'financial_news_search','annotations':{'readOnlyHint':True},
                      'inputSchema':{'type':'object','properties':{'query':{'type':'string'}},'required':['query']}}]}},None
                return super().__call__(url,headers,payload,expected)
        transport=SinaReadTransport();client=SinaMarket({'apiKey':'PRIVATE_SINA_KEY'},transport)
        result=client.query({'_purpose':'news'},'中国半导体行业')
        calls=[c[2]['params']['name'] for c in transport.calls if c[2]['method']=='tools/call']
        self.assertEqual(calls,['financial_news_search']);self.assertTrue(result['toolOutcomes'])


class FullResultHTTPTests(unittest.TestCase):
    setUp=http_fixtures.MarketDialogueHTTPTests.setUp
    tearDown=http_fixtures.MarketDialogueHTTPTests.tearDown
    call=http_fixtures.MarketDialogueHTTPTests.call
    def test_full_download_requires_current_account_session(self):
        owner=self.call('POST','/api/sessions',{'persona':'C'})[1]
        other=self.call('POST','/api/sessions',{'persona':'B'})[1]
        self.server.integrations.transport=ProviderTransport()
        token=owner['token']
        source=self.call('POST','/api/integrations/markets',{'type':'api','provider':'wind','apiKey':'PRIVATE_TEST_KEY'},token)[1]['markets'][0]['id']
        status,result=self.call('POST',f'/api/integrations/markets/{source}/query',{'purpose':'products','query':'芯片ETF候选'},token)
        self.assertEqual(status,200)
        path='/api/integrations/results/'+result['resultRef']
        self.assertEqual(self.call('GET',path,token=token)[0],200)
        self.assertEqual(self.call('GET',path,token=other['token'])[0],404)
        self.assertEqual(self.call('GET',path)[0],401)
