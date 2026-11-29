"""Regressions from the three reported member-account research failures.

Public instrument fields are synthetic fixtures, never provider credentials.
"""
import unittest

from backend.integrations import TerminalMarket
from backend.ifind_market import IfindMarket
from backend.market_evidence import normalize_market_data
from backend.market_search import evidence_problem
from backend.market_semantics import validate_understanding,compile_understanding
from backend.provider_routes import asset_type,question_arguments,IFIND_URLS,WIND_URLS
from tests.test_market_semantics import meaning
from tests.test_vendor_formats import ifind
from tests.test_market_report import wind_schema_tools


def tool(name):
    return {'name':name,'description':'只读金融数据查询','inputSchema':{
        'properties':{'query':{'type':'string'}},'required':['query']}}


class ProviderRelevanceTests(unittest.TestCase):
    def test_semantic_overview_requests_sector_before_company_samples(self):
        question='目前中美的人工智能行情如何？有什么投资建议吗？'
        intent=validate_understanding(meaning('中美人工智能',[
            {'label':'人工智能大模型与应用','terms':['大模型','生成式AI'],'relation':'subtheme'},
            {'label':'算力与数据中心','terms':['AI算力','GPU'],'relation':'related'},
            {'label':'具身智能与机器人','terms':['人形机器人'],'relation':'related'}]),question)
        plan=compile_understanding(intent,question)
        quotes=[t for t in plan['tasks'] if t['purpose']=='quotes']
        self.assertEqual(len(quotes),6)
        self.assertTrue(all(asset_type(t['query'])=='index' and len(t['query'])<120 for t in quotes))

    def test_all_a_share_rows_cannot_finish_ai_sector_research(self):
        raw=ifind('|证券代码|证券简称|收盘价|所属板块|\n|---|---|---|---|\n'
                  '|920000.BJ|安徽凤凰|9.59|全部A股|\n|920001.BJ|纬达光电|9.75|全部A股|')
        n=normalize_market_data(raw,'中国A股 人工智能大模型与应用 行业指数或主题板块 收盘价')
        self.assertFalse(n['quotes']);self.assertFalse(n['products']);self.assertFalse(n['tables'])
        self.assertEqual(evidence_problem(n,'quotes','中国A股人工智能'),'unrelated_quotes')
        # An explicit stock query is still allowed to retrieve its own data.
        self.assertTrue(normalize_market_data(raw,'920000.BJ 最新股价')['quotes'])

    def test_unrelated_rows_removed_but_source_classified_theme_members_kept(self):
        raw=ifind('|证券代码|证券简称|收盘价|所属板块|\n|---|---|---|---|\n'
                  '|920000.BJ|测试公司一|9|全部A股|\n|300001.SZ|测试公司二|10|全部A股,生成式AI|')
        n=normalize_market_data(raw,'中国A股 人工智能 行业指数或主题板块 收盘价')
        self.assertEqual([q['symbol'] for q in n['quotes']],['300001.SZ'])
        self.assertNotIn('920000.BJ',str(n['tables']))
        # Arbitrary themes receive the same membership validation.
        raw=ifind('|证券代码|证券简称|收盘价|所属行业|\n|---|---|---|---|\n'
                  '|300001.SZ|测试公司|10|储能设备|')
        self.assertTrue(normalize_market_data(raw,'中国A股 储能 行业指数 最新价')['quotes'])

    def test_incompatible_schema_default_does_not_silently_select_stock(self):
        t=tool('get_security_indicators')
        t['inputSchema']['properties']['security_type']={'type':'string','enum':['stock','fund'],'default':'stock'}
        self.assertIsNone(question_arguments(t,'中国A股 人工智能行业指数 最新价'))

    def test_named_columns_and_english_fields_keep_foreign_quote_values(self):
        raw={'resultData':{'columns':[{'name':'证券代码','field':'SECURITY_CODE'},
            {'name':'证券简称','field':'SECURITY_NAME_ABBR'},{'name':'收盘价','field':'CLOSE_PRICE'}],
            'items':[{'SECURITY_CODE':'NVDA.O','SECURITY_NAME_ABBR':'测试公司','CLOSE_PRICE':100}]}}
        q=normalize_market_data(raw,'美国NVDA')['quotes'][0]
        self.assertEqual((q['symbol'],q['name'],q['price']),('NVDA.O','测试公司',100))
        raw={'content':[{'type':'text','text':'查询结果如下：\n```json\n{"data":[{"SECURITY_CODE":"NVDA.O","SECURITY_NAME_ABBR":"测试公司","CLOSE_PRICE":100,"TRADE_DATE":"20261127"}]}\n```'}]}
        q=normalize_market_data(raw,'美国NVDA')['quotes'][0]
        self.assertEqual((q['symbol'],q['asOf']),('NVDA.O','2026-11-27'))

    def test_ifind_bad_comprehensive_universe_continues_to_real_index_module(self):
        calls=[]
        def transport(url,headers,payload,expected):
            if payload['method']=='tools/list':
                result={'tools':[tool('get_security_indicators' if url==IFIND_URLS['finance'] else 'index_data')]}
            elif payload['method']=='tools/call':
                name=payload['params']['name'];calls.append(name)
                result=ifind('|证券代码|证券简称|收盘价|所属板块|\n|---|---|---|---|\n'
                    '|920000.BJ|安徽凤凰|9.59|全部A股|' if name=='get_security_indicators' else
                    '|证券代码|证券简称|收盘价|日期|\n|---|---|---|---|\n|930713.CSI|测试人工智能指数|100|20261127|')
            else:raise AssertionError(payload['method'])
            return {'id':expected,'result':result},None
        q='中国A股 人工智能 行业指数或主题板块 收盘价；最多3个'
        result=IfindMarket({'apiKey':'TEST'},transport).query({'_purpose':'quotes'},q)
        self.assertEqual(calls,['get_security_indicators','index_data'])
        self.assertEqual([r['symbol'] for r in normalize_market_data(result,q)['quotes']],['930713.CSI'])

    def test_eastmoney_foreign_sector_uses_index_tool_before_generic_screen(self):
        calls=[]
        def transport(url,headers,payload,expected):
            if payload['method']=='initialize':result={'protocolVersion':'2025-11-25'}
            elif payload['method']=='notifications/initialized':return {},None
            elif payload['method']=='tools/list':result={'tools':[tool(n) for n in ['mx_index_block_finance_data','mx_us_finance_data','mx_stocks_screener']]}
            else:
                name=payload['params']['name'];calls.append(name)
                result=ifind('|证券代码|证券简称|最新价|日期|\n|---|---|---|---|\n|SOX.GI|费城半导体指数|100|20261127|')
            return {'id':expected,'result':result},None
        q='美国 半导体 行业指数或主题板块 收盘价；最多3个'
        result=TerminalMarket({'provider':'eastmoney','apiKey':'TEST'},transport).query({'_purpose':'quotes'},q)
        self.assertEqual(calls,['mx_index_block_finance_data'])
        self.assertEqual(normalize_market_data(result,q)['quotes'][0]['symbol'],'SOX.GI')

    def test_wind_empty_fund_discovery_resolves_concrete_domestic_or_us_etf(self):
        for market in ('中国A股','美国'):
            with self.subTest(market=market):
                calls=[]
                def transport(url,headers,payload,expected):
                    if payload['method']=='initialize':result={'protocolVersion':'2025-11-25'}
                    elif payload['method']=='notifications/initialized':return {},None
                    elif payload['method']=='tools/list':result={'tools':wind_schema_tools(url)}
                    else:
                        name=payload['params']['name'];args=payload['params']['arguments'];calls.append((name,args))
                        text=str(args)
                        code='159995.SZ' if market=='中国A股' else 'SOXX.O'
                        if code in text or market=='美国' and name=='get_stock_basicinfo':
                            result={'structuredContent':{'columns':['Wind代码','证券简称','跟踪指数','最新价'],
                                     'rows':[[code,'测试半导体ETF','测试半导体指数',10]]}}
                        elif name=='search_funds':
                            result={'structuredContent':{'columns':['基金代码','基金名称'],'rows':[['510010.SH','测试治理ETF']]}}
                        else:result={'content':[{'type':'text','text':'没有找到数据'}]}
                    return {'id':expected,'result':result},None
                q=market+' 芯片主题ETF 名称、代码、跟踪对象；最多3只。'
                result=TerminalMarket({'provider':'wind','apiKey':'TEST'},transport).query({'_purpose':'products'},q)
                n=normalize_market_data(result,q)
                self.assertEqual([p['symbol'] for p in n['products']],['159995.SZ' if market=='中国A股' else 'SOXX.O'])
                self.assertLessEqual(len(calls),6)
                self.assertTrue(any('product_identity'==o.get('role') for o in result['toolOutcomes']))
                self.assertFalse(any('510010.SH' in str(a) for _,a in calls))


if __name__=='__main__':unittest.main()
