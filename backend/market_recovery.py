"""Read-only query recovery and role selection for official terminal catalogs."""
import re
from .market_formats import requested_market
from .provider_routes import identities, asset_type


def resolved_quote_query(normalized,query):
    """Resolve source-returned identities before fetching their numeric data."""
    if asset_type(query) not in {'stock','fund','index'}:return None
    from .market_evidence import _field
    from .market_semantics import literal_constraints
    rows=normalized.get('products',[])+normalized.get('quotes',[])
    rows+= [dict(zip(t['columns'],r)) for t in normalized.get('tables',[]) for r in t['rows']]
    codes=[]
    for row in rows:
        code=str(_field(row,'symbol') or '')
        if code in {'0','1','200'} or not _field(row,'name') or not re.fullmatch(r'[A-Za-z0-9.\-]{1,32}',code):continue
        if code not in codes:codes.append(code)
    codes=codes[:3]
    if not codes:return None
    region={'us':'美国','cn':'中国A股'}.get(requested_market(query),'')
    instrument={'index':'指数','fund':'基金'}.get(asset_type(query),'股票')
    timing='；'.join(literal_constraints(query))
    asked=next((s.strip() for s in re.split('[；;]',query) if s.strip().startswith('查询')),'查询最近可得价格、日期、币种、涨跌幅和估值，保留统计口径')
    suffix=('；时间：'+timing if timing else '')+'；'+asked
    while codes:
        lookup=region+' '+','.join(codes)+' '+instrument+suffix+'；最多3个标的'
        if len(lookup)<=200:return lookup,codes
        codes.pop()
    return None


def recovery_queries(purpose,query):
    """Names are lookup hints only; the provider must confirm identity and values."""
    region=requested_market(query)
    if region not in {'us','cn'}:return []
    semi=bool(re.search(r'半导体|芯片|semiconductor',query,re.I))
    ai=bool(re.search(r'人工智能|(?<![A-Za-z])AI(?![A-Za-z])|算力|artificial intelligence',query,re.I))
    tech=bool(re.search(r'科技|technology|\btech\b',query,re.I))
    if region=='cn':
        if purpose=='products':
            # Code/name pairs are lookup hints. Only returned identities and
            # fields can become candidates; the hints themselves are not data.
            hints='512480.SH 159995.SZ 半导体ETF 芯片ETF' if semi else '159819.SZ 人工智能ETF' if ai else ''
            if hints:return [('中国A股 '+hints+' 基金名称、代码、跟踪指数；最多3只','product_identity')]
        if purpose=='quotes' and asset_type(query)=='index' and not identities(query):
            hint='半导体' if semi else '人工智能' if ai else ''
            alias=re.search(r'[（(]([^）)]+)[）)]',query)
            terms=list(dict.fromkeys(([alias[1]] if alias else [])+([hint] if hint else [])))
            return [('中国A股 '+term+' 概念板块或行业指数 最新价、涨跌幅、交易日期；最多3个','index_lookup') for term in terms[:2]]
        return []
    if not any((semi,ai,tech)):return []
    if purpose=='products':
        hints=('SOXX SMH' if semi else 'AIQ BOTZ ROBO' if ai else 'XLK VGT')
        return [('美国上市 '+hints+' ETF 名称、代码、上市市场、跟踪指数；最多3只','product_identity'),
                ('美国 '+('半导体' if semi else '人工智能与机器人' if ai else '信息技术')+' ETF基金筛选 名称和代码；最多3只','product_discovery')]
    if purpose=='quotes' and not identities(query):
        benchmark='费城半导体指数' if semi else '纳斯达克CTA人工智能与机器人指数' if ai else '纳斯达克100指数'
        stocks='英伟达 NVDA、超威半导体 AMD、博通 AVGO' if semi else '英伟达 NVDA、微软 MSFT、谷歌 GOOGL、亚马逊 AMZN、Meta META'
        return [('美国 '+benchmark+' 最新点位、涨跌幅、交易日期；最多3个','index_lookup'),
                ('美国 '+stocks+' 股票 最新价、涨跌幅、交易日期；最多3个标的','company_samples')]
    return []


def ifind_role_score(tool,purpose,asset,query,foreign=False):
    """Choose by service function, not the number of times 'fund' occurs."""
    name=tool['name'].lower();description=str(tool.get('description',''))
    if purpose=='news':
        if re.search(r'trending',name):return 10
        return 100 if re.search(r'news|announcement|资讯|新闻|研报',name+' '+description,re.I) else -1
    if re.search(r'news|announcement|trending',name):return -1
    if name=='get_security_indicators':return 105
    if name=='security_highfreq_quotes':return 115 if re.search(r'实时|今天|当日|分钟',query) else 35
    if asset=='fund':
        if re.search(r'company_info|manager|company_profile',name):return 100 if re.search(r'管理人|基金公司|管理公司',query) else -1
        if re.search(r'portfolio|holding',name):return 100 if re.search(r'持仓|组合|重仓|成分',query) else -1
        if re.search(r'fund_financial',name):return 100 if re.search(r'基金财务|基金财报|基金利润|基金收入',query) else -1
        discover=not identities(query) and not re.search(r'上述已识别',query)
        if re.search(r'search_funds|search_securities',name):return 120 if discover else 5
        if re.search(r'fund.*(?:profile|basic|info|section)',name):return 70
        if re.search(r'fund.*(?:market_performance|performance|quote|nav)',name):return 50 if discover else 110
        if re.search(r'ownership|holder|scale',name):return 90 if re.search(r'规模|份额|持有人',query) else 20
        if re.search(r'fund',name):return 40
        # Some catalogs expose securities through a single question entry.
        if re.search(r'securities|finance|comprehensive|金融',name):return 30
        return -1
    if asset=='stock' and foreign:
        if re.search(r'search_global_stocks|search_securities',name):return 115 if not identities(query) else 20
        if not re.search(r'global|oversea|us_stock|hk_stock',name):return -1
        if re.search(r'quote|price|market',name):return 110
        if re.search(r'financial|fundamental',name):return 90
        if re.search(r'event',name):return 120 if re.search(r'分红|回购|事件',query) else -1
        return 60
    target={'stock':r'stock|股票','index':r'index|sector|指数|板块','economic':r'edb|macro|economic|经济|宏观',
            'bond':r'bond|债券','futures':r'futures|options|期货|期权'}[asset]
    if not re.search(target,name+' '+description,re.I) and not re.search(r'finance|financial|comprehensive',name):return -1
    if asset=='stock' and re.search(r'global|oversea|us_stock|hk_stock',name):return -1
    if asset=='economic' and re.search(r'search_edb',name):return 100 if re.search(r'指标定义|指标代码|只查指标',query) else 10
    if re.search(r'highfreq',name):return 120 if re.search(r'实时|分钟|今天|当日',query) else 20
    return 80 if re.search(target,name,re.I) else 30


def has_requested_data(normalized,purpose,query):
    from .market_search import evidence_problem
    if evidence_problem(normalized,purpose,query):return False
    # Narrative or company metadata does not finish a numeric quote request.
    if purpose=='quotes':
        quotes=[q for q in normalized.get('quotes',[]) if q.get('symbol') or q.get('name') not in {'','未命名标的'}]
        if asset_type(query)=='index':quotes=[q for q in quotes if re.search(r'指数|index',q.get('kind','')+' '+q.get('name',''),re.I)]
        return bool(quotes or normalized.get('indicators'))
    return True
