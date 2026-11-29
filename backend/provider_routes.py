"""Read-only provider contracts and asset-aware query routing.

Wind contracts: Wind-Alice/AliceMarket, skills/wind-mcp-skill/references.
Names below are an allowlist, never model-generated executable operations.
Runtime schemas remain authoritative for required parameters.
"""
import re
from datetime import date


def literal_dates(query):
    dates=[]
    for match in re.finditer(r'(\d{4})(?:[-/.]|年)(\d{1,2})(?:[-/.]|月)(\d{1,2})(?:日|号)?',query):
        try:dates.append(date(*map(int,match.groups())).isoformat())
        except ValueError:continue
    return list(dict.fromkeys(dates))

WIND_DOMAINS = {
    'stock_data': ('search_stocks', 'get_stock_basicinfo', 'get_stock_fundamentals',
                   'get_stock_equity_holders', 'get_stock_events', 'get_stock_technicals',
                   'get_risk_metrics', 'get_stock_price_indicators', 'get_stock_quote', 'get_stock_kline'),
    'fund_data': ('search_funds', 'get_fund_info', 'get_fund_holders', 'get_fund_performance',
                  'get_fund_holdings', 'get_fund_financials', 'get_fund_company_info',
                  'get_fund_price_indicators', 'get_fund_quote', 'get_fund_kline'),
    'index_data': ('get_index_basicinfo', 'get_index_fundamentals', 'get_index_technicals',
                   'get_index_price_indicators', 'get_index_quote', 'get_index_kline'),
    'bond_data': ('get_bond_basicinfo', 'get_bond_issuer_info', 'get_bond_market_data', 'get_bond_financial_data'),
    'financial_docs': ('get_financial_news', 'get_company_announcements'),
    'economic_data': ('search_economic_indicator', 'query_economic_indicator_data'),
    'analytics_data': ('get_financial_data',),
}
WIND_TO_DOMAIN = {tool: domain for domain, names in WIND_DOMAINS.items() for tool in names}
WIND_URLS = {domain: f'https://mcp.wind.com.cn/vserver_{domain}/mcp/' for domain in WIND_DOMAINS}
EASTMONEY_URL = 'https://mxapi.eastmoney.com/mxds/mcp'
# Published by mcp.51ifind.com's own service configuration page.
# The comprehensive finance service includes the following specialist domains.
IFIND_BASE = 'https://api-mcp.51ifind.com:8643/ds-mcp-servers/'
IFIND_URLS = {'finance':IFIND_BASE+'hexin-ifind-ds-mcp', **{
    domain:IFIND_BASE+'hexin-ifind-ds-'+domain+'-mcp'
    for domain in ('stock','fund','edb','news','bond','global-stock','index','futures')}}
# These tools must also be present in tools/list; never guess an unavailable tool.
EASTMONEY_READS = {
    'mx_ashare_finance_data', 'mx_hk_finance_data', 'mx_us_finance_data',
    'mx_fund_finance_data', 'mx_bond_finance_data', 'mx_index_finance_data',
    'mx_macro_data', 'mx_comprehensive_finance_data', 'mx_stocks_screener',
    'mx_index_block_finance_data',
    'mx_finance_search_news', 'mx_finance_search_notice',
}


def asset_type(query):
    primary=re.split(r'[：:；;。]',query,maxsplit=1)[0]
    if re.search(r'行业指数|指数行情|指数最新|板块指数',primary):return 'index'
    if re.search(r'ETF|基金|QDII|LOF|\.OF\b', primary, re.I): return 'fund'
    if re.search(r'净值|基金规模|管理费率|申购限制|折溢价|IOPV',query,re.I):return 'fund'
    if re.fullmatch(r'(?:SOXX|SMH|QQQ|SPY|DIA)(?:\.\w+)?',primary.strip(),re.I):return 'fund'
    if re.search(r'债券|国债|美债|信用债|可转债|bond', query, re.I): return 'bond'
    if re.search(r'指数|板块|index', primary, re.I): return 'index'
    if re.search(r'黄金|金价|原油|外汇|汇率|CPI|PPI|GDP|PMI|利率|产销量|产量|宏观|XAU', query, re.I): return 'economic'
    return 'stock'


def identities(query):
    """Only literal names/codes, not invented exchange suffixes or whole prompts."""
    codes = re.findall(r'(?<![A-Za-z0-9])(?:[A-Z][A-Z0-9-]{0,9}\.(?:O|N|P|US|HK|SH|SZ|OF|GI|TI|WI)|\d{5,6}(?:\.(?:SH|SZ|HK|OF))?)(?![A-Za-z0-9])', query)
    aliases = {'英伟达': 'NVDA', '苹果': 'AAPL', '微软': 'MSFT', '特斯拉': 'TSLA', '博通': 'AVGO', '台积电': 'TSM'}
    codes += [code for name, code in aliases.items() if name in query]
    codes += re.findall(r'(?<![A-Za-z0-9])(?:NVDA|AMD|AVGO|MSFT|AAPL|TSM|GOOGL|AMZN|META|SOXX|SMH|QQQ|SPY|DIA|AIQ|BOTZ|ROBO|XLK|VGT)(?![A-Za-z0-9])', query, re.I)
    if not codes and re.fullmatch(r'[A-Za-z][A-Za-z.\-]{0,14}', query.strip()) and query.upper() not in {'ETF','AI','QDII','LOF'}:
        codes = [query.strip()]
    return list(dict.fromkeys(codes))[:12]


def wind_route(purpose, query):
    if purpose == 'news':
        tool = 'get_company_announcements' if re.search(r'公告|年报|季报|招股书|监管披露', query) else 'get_financial_news'
        return [(tool, {'query': query, 'top_k': 8})]
    asset = asset_type(query)
    codes = identities(query)
    question = {'question': query}
    dates=literal_dates(query)
    history=bool(re.search(r'K线|走势|历史|区间|日线',query,re.I) or purpose=='quotes' and re.search(r'价格|收盘|行情|涨跌',query))
    if codes and asset in {'stock','fund','index'} and dates and history:
        return [(f'get_{asset}_kline',{'windcode':','.join(codes),'begin_date':min(dates),'end_date':max(dates)})]
    if asset == 'fund':
        if not codes:
            return [('search_funds', question)]
        route = [('get_fund_info', question), ('get_fund_performance', question), ('get_fund_holders', question)]
        if re.search(r'持仓|重仓|重叠|成分', query): route.append(('get_fund_holdings', question))
        if re.search(r'基金财务|基金财报|基金利润|基金收入',query):route.append(('get_fund_financials',question))
        if re.search(r'基金公司|管理公司',query):route.append(('get_fund_company_info',question))
        return route
    if asset == 'index':
        return [('get_index_basicinfo', question), ('get_index_technicals', question), ('get_index_fundamentals', question)]
    if asset == 'economic':
        if re.search(r'只查.{0,6}(?:指标|代码|元信息)|指标定义|指标口径',query):
            return [('search_economic_indicator',question)]
        # Explicit observation count is required by the official EDB contract.
        return [('query_economic_indicator_data', {**question, 'observation': '12'})]
    if asset == 'bond':
        return [('get_bond_market_data', question), ('get_bond_basicinfo', question)]
    if re.search(r'加权|相关系数|回归|复合指标|聚合计算', query):
        return [('get_financial_data', question)]
    if not codes:
        if re.search(r'候选|筛选|有哪些|行业|板块|相关标的', query): return [('search_stocks', question)]
        route=[('get_stock_basicinfo', question), ('get_stock_fundamentals', question)]
        if re.search(r'股东|股本|持有人',query):route.append(('get_stock_equity_holders',question))
        if re.search(r'分红|增持|减持|解禁|公司行动',query):route.append(('get_stock_events',question))
        if re.search(r'波动率|夏普|最大回撤|Beta|VaR',query,re.I):route.append(('get_risk_metrics',question))
        return route
    route = [('get_stock_price_indicators', {'windcode': ','.join(codes)}),
             ('get_stock_fundamentals', question), ('get_stock_technicals', question)]
    if re.search(r'基本信息|上市日期|公司简介|公司档案',query):route.append(('get_stock_basicinfo',question))
    if re.search(r'股东|股本|持有人', query): route.append(('get_stock_equity_holders', question))
    if re.search(r'分红|增持|减持|解禁|公司行动', query): route.append(('get_stock_events', question))
    if re.search(r'波动率|夏普|最大回撤|Beta|VaR', query, re.I): route.append(('get_risk_metrics', question))
    return route


def eastmoney_route(purpose, query):
    if purpose == 'news':
        return ['mx_finance_search_notice' if re.search(r'公告|年报|季报|招股书', query) else 'mx_finance_search_news']
    asset = asset_type(query)
    if purpose=='quotes' and asset=='stock' and not identities(query) and re.search(r'最多\s*\d+个相关标的',query):
        us=bool(re.search(r'美国|美股',query));hk=bool(re.search(r'香港|港股',query))
        return ['mx_stocks_screener','mx_us_finance_data' if us else 'mx_hk_finance_data' if hk else 'mx_ashare_finance_data','mx_comprehensive_finance_data']
    foreign_fund=asset=='fund' and bool(re.search(r'美国|美股|(?<![A-Za-z])(?:SOXX|SMH|QQQ|AIQ|BOTZ|ROBO|XLK|VGT)(?![A-Za-z])|\.(?:O|N|P|US)\b',query,re.I)) and not re.search(r'中国|A股|QDII|境内',query,re.I)
    if foreign_fund:return ['mx_us_finance_data','mx_fund_finance_data','mx_comprehensive_finance_data']
    if purpose == 'products' and not identities(query) and re.search(r'筛选|候选|ETF|基金|有哪些', query, re.I):
        return ['mx_stocks_screener', 'mx_fund_finance_data' if asset == 'fund' else 'mx_comprehensive_finance_data']
    tool = {'fund': 'mx_fund_finance_data', 'index': 'mx_index_block_finance_data',
            'bond': 'mx_bond_finance_data', 'economic': 'mx_macro_data'}.get(asset)
    if not tool:
        cn = bool(re.search(r'中国|A股|沪深|\.SH\b|\.SZ\b', query, re.I))
        hk = bool(re.search(r'港股|香港|\.HK\b', query, re.I))
        us = bool(re.search(r'美国|美股|\.O\b|\.N\b|NVDA|AMD|MSFT', query, re.I))
        tool = 'mx_ashare_finance_data' if cn else 'mx_hk_finance_data' if hk else 'mx_us_finance_data' if us else 'mx_comprehensive_finance_data'
    return list(dict.fromkeys([tool, 'mx_comprehensive_finance_data']))


def question_arguments(tool, query):
    """Auto-bind only natural-language contracts, never invent required symbols/dates."""
    schema = tool.get('inputSchema', {})
    if not isinstance(schema,dict):return None
    props = schema.get('properties', {})
    required = schema.get('required', [])
    if not isinstance(props, dict) or not isinstance(required, list): return None
    key = next((k for k in ('question','query','toolQuery','keyword','keywords','q','text')
                if k in props and isinstance(props[k],dict) and props[k].get('type') == 'string'), None)
    if not key: return None
    arguments = {key: query}
    bounded=re.search(r'最多\s*(\d+)\s*(?:条|只|个)',query)
    if bounded:
        desired=max(1,min(int(bounded[1]),8))
        for field in ('limit','size','top_k','count','page_size','pageSize','max_results','maxResults'):
            prop=props.get(field,{})
            if isinstance(prop,dict) and prop.get('type') in {'integer','number'}:
                number=max(desired,prop.get('minimum',1))
                number=min(number,prop.get('maximum',number))
                if isinstance(prop.get('enum'),list):
                    choices=[v for v in prop['enum'] if isinstance(v,(int,float)) and not isinstance(v,bool) and v<=number]
                    if not choices:continue
                    number=max(choices)
                arguments[field]=number
        if '摘要' in query and 'chunk' in props.get('chunkType',{}).get('enum',[]):arguments['chunkType']='chunk'
    if tool.get('name')=='search_trending_news' and key=='keyword':
        # This service accepts a short keyword, not a whole analytical request.
        terms=[label for pattern,label in [(r'半导体|芯片','半导体'),(r'人工智能|(?<![A-Za-z])AI(?![A-Za-z])|算力','人工智能'),
               (r'黄金|金价','黄金'),(r'科技','科技')] if re.search(pattern,query,re.I)]
        arguments[key]=terms[0] if terms else re.split(r'[：:，,。？?]',query)[0][:24]
        if '近一周' in props.get('time_scope',{}).get('enum',[]):arguments['time_scope']='近一周'
        if 'size' in props:arguments['size']=min(8,int(bounded[1])) if bounded else 8
    contextual=[field for field,prop in props.items() if isinstance(prop,dict) and isinstance(prop.get('enum'),list)
                and re.search(r'type|category|domain|asset|market|品种|类别|市场',field,re.I)]
    for field in dict.fromkeys(required+contextual):
        if field in arguments: continue
        prop = props.get(field, {})
        if not isinstance(prop,dict):return None
        if 'default' in prop and not isinstance(prop.get('enum'),list): arguments[field] = prop['default']
        elif isinstance(prop.get('enum'),list):
            enum=prop['enum'];asset=asset_type(query)
            foreign=bool(re.search(r'美国|美股|港股|香港|\.(?:O|N|P|US|HK)\b',query,re.I))
            labels={'stock':r'^(?:stock|stocks|股票|A股)$','fund':r'fund|基金|ETF','index':r'index|指数',
                    'economic':r'edb|economic|macro|经济|宏观','bond':r'bond|债券','futures':r'future|option|期货|期权'}
            if re.search(r'market|市场',field,re.I):
                pattern=r'^(?:us|usa|美国|美股)$' if re.search(r'美国|美股',query) else r'^(?:hk|香港|港股)$' if re.search(r'港股|香港',query) else r'^(?:cn|a|ashare|A股|中国)$' if re.search(r'中国|A股|境内',query) else None
            elif re.search(r'type|category|domain|asset|品种|类别',field,re.I):
                pattern=r'global.?stock|港美股|海外股票' if asset=='stock' and foreign else labels[asset]
            else:pattern=None
            matched=[v for v in enum if pattern and re.search(pattern,str(v),re.I)]
            if len(matched)==1:arguments[field]=matched[0]
            elif pattern and len(enum)>1 and any(re.search('|'.join(labels.values())+r'|^(?:cn|us|hk|global_stock|A股|港美股|中国|美国|香港)$',str(v),re.I) for v in enum):return None
            elif field not in required:continue
            elif 'default' in prop and prop['default'] in enum:arguments[field]=prop['default']
            elif len(enum)==1:arguments[field]=enum[0]
            else:return None
        else:return None
    return arguments
