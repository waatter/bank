"""Market scope planning and bounded recovery from semantically empty results."""
import re
from .market_formats import empty_text, market_of, requested_market, topic_score, exposure_market


THEMES = {
    'semiconductors': ('半导体／芯片', r'半导体|芯片|semiconductor'),
    'ai': ('AI', r'(?<![A-Za-z0-9_])AI(?![A-Za-z0-9_])|人工智能|算力|大模型'),
    'technology': ('科技', r'科技|technology|(?<![A-Za-z])tech(?![A-Za-z])'),
}
REGIONS = {'us':'美国','cn':'中国A股'}


def scoped_plan(message, query, previous, products, natural):
    """Retain every explicit market; do not send a mixed-market mega query."""
    previous=previous or {}
    previous=dict(previous)
    legacy=previous.get('sectors',[]) or [previous.get('sector','')]
    if not previous.get('regions') and any(x.startswith('us-') for x in legacy):previous['regions']=['us']
    if not previous.get('themes'):
        previous['themes']=[t for t in ('semiconductors','ai','technology') if 'us-'+t in legacy]
    regions=[]
    if re.search(r'美国|美股|美國|(?<![A-Za-z])US(?![A-Za-z])|中美',message,re.I):regions.append('us')
    if re.search(r'中国|中國|A股|境内|国内|中美|沪深',message,re.I):regions.append('cn')
    contextual=bool(re.search(r'对比|比较|还有|这些|这个|上述|继续|中国的|国内的',message))
    if contextual and len(regions)==1 and not re.search(r'只看|仅看|仅分析',message):
        regions=list(dict.fromkeys(previous.get('regions',[])+regions))
    if not regions and contextual:regions=previous.get('regions',[])
    themes=[key for key,(_,pattern) in THEMES.items() if re.search(pattern,message,re.I)]
    if not themes and contextual:themes=previous.get('themes',[])
    # Keep the existing single-US path for compatibility; comparisons, China
    # and explicit technology requests use the compositional scope planner.
    if not regions or not themes or not ('cn' in regions or 'technology' in themes):return None
    regions=[r for r in regions if r in REGIONS][:2]
    themes=[t for t in themes if t in THEMES][:3]
    labels=[THEMES[t][0] for t in themes]
    subject=('中美' if len(regions)>1 else REGIONS[regions[0]])+'、'.join(labels)+'行业'+('比较' if len(regions)>1 else '研究')
    query.update(subject=subject,regions=regions,themes=themes,sectors=[])
    query.pop('sector',None)
    tasks=[];coverage=[]
    def add(purpose,text,label,region,theme):
        tasks.append({'purpose':purpose,'query':text})
        coverage.append({'topic':label,'region':region,'theme':theme,**tasks[-1]})
    news_only=bool(re.search(r'只看新闻|仅新闻',message))
    quote_only=bool(re.search(r'只看行情|仅行情',message))
    if not news_only:
        for region in regions:
            for theme in themes:
                label=REGIONS[region]+THEMES[theme][0]
                text=label+'行业指数：最近交易日收盘、近1月收益、年初至今收益和市盈率，附实际日期、来源识别的指数名称及代码；可得字段分别返回。'
                if not natural:text=label+'指数'
                add('quotes',text,label,region,theme)
    if products and not news_only:
        for region in regions:
            label=REGIONS[region]+'相关ETF'
            text=REGIONS[region]+' '+' '.join(labels)+'主题ETF：先查询基金名称、基金代码及跟踪指数。不要查询公司的主营产品或收入构成。'
            add('products',text,label,region,'funds')
        if re.search(r'股票|个股',message):
            for region in regions:
                label=REGIONS[region]+'股票候选'
                text=REGIONS[region]+' '+' '.join(labels)+'行业上市公司股票候选：查询名称、证券代码、最近交易日价格、PE口径、盈利及行业环节。'
                add('products',text,label,region,'stocks')
    if not quote_only:
        for region in regions:
            label=REGIONS[region]+'行业资讯'
            text=REGIONS[region]+' '+' '.join(labels)+'行业：最新业绩、需求、估值与政策研究，标明涉及的市场、公司、发布时间和原文。'
            add('news',text,label,region,'news')
    # 2 markets × 3 themes + 2 ETF lookups + 2 news lookups = at most 10;
    # nothing is silently sliced away by the old six-task US-only template.
    return {'subject':subject,'scope':'按市场分别检索半导体／芯片、AI和科技；主题之间可能重叠。中美交易日期、币种和估值口径分别核对，缺项不补造。',
            'tasks':tasks,'coverageTasks':coverage}


def evidence_problem(normalized, purpose, query):
    """A successful HTTP/MCP envelope is not proof of useful financial data."""
    if purpose=='quotes' and normalized.get('unrelatedRows') and not normalized.get('quotes') and not normalized.get('indicators'):
        return 'unrelated_quotes'
    substantive=any(normalized.get(k) for k in ('quotes','news','products','tables','indicators'))
    texts=[x.strip() for x in normalized.get('texts',[]) if x.strip()]
    empty=re.compile(r'^(?:抱歉[，,。 ]*)?(?:没(?:有)?找到(?:相关)?数据|未(?:查询到|查到|找到|检索到)(?:相关)?(?:数据|结果|记录)|暂无(?:相关)?(?:数据|结果)|无(?:相关)?(?:数据|记录)|no\s+(?:data|results?|records?)(?:\s+(?:found|available))?|not\s+found)[。.!！\s]*$',re.I)
    if not substantive and (not texts or all(empty.fullmatch(x) or empty_text(x) for x in texts)):return 'empty'
    quotes=normalized.get('quotes',[])
    cn_query=bool(re.search(r'中国|A股|国内|境内|国证|科创',query))
    us_query=bool(re.search(r'美国|美股|费城|纳斯达克',query))
    if quotes:
        us_rows=[q for q in quotes if re.search(r'\.(?:O|N|US)$',q['symbol'],re.I) or '[US]' in q['name'] or q.get('market')=='us']
        cn_rows=[q for q in quotes if re.search(r'\.(?:SH|SZ)$',q['symbol'],re.I) or q.get('market')=='cn']
        if (cn_query and len(us_rows)==len(quotes)) or (us_query and len(cn_rows)==len(quotes)):return 'market_mismatch'
    if purpose=='products' and re.search(r'ETF|基金|QDII',query,re.I):
        business=any(re.search(r'主营产品|主营业务|收入构成|产品收入',c) for t in normalized.get('tables',[]) for c in t['columns'])
        funds=[p for p in normalized.get('products',[]) if re.search(r'ETF|基金|QDII|fund',p.get('kind','')+' '+p['name'],re.I)]
        region=requested_market(query)
        if funds and region and all(market_of(p['symbol'],p['name'],p.get('market','')) not in {'',region} for p in funds):return 'market_mismatch'
        if funds and region and all(exposure_market(p['name'],p.get('tracking','')) not in {'',region} for p in funds):return 'market_mismatch'
        if business and not funds:return 'unrelated_business_products'
        if not funds:return 'unconfirmed_fund_identity'
        if any(re.search(pattern,query,re.I) for _,pattern in THEMES.values()) and not any(topic_score(p['name']+' '+p.get('tracking',''),query) for p in funds):
            return 'unrelated_funds'
    return ''


def alternative_queries(task):
    """Shorter concept/name lookups, not rigid all-fields-at-once filters."""
    text=task['query'];purpose=task['purpose']
    cn=bool(re.search(r'中国|A股|国内|境内',text))
    market='中国A股' if cn else '美国'
    semi=bool(re.search(THEMES['semiconductors'][1],text,re.I))
    ai=bool(re.search(THEMES['ai'][1],text,re.I))
    tech=bool(re.search(THEMES['technology'][1],text,re.I))
    if purpose=='products':
        names=('半导体ETF 芯片ETF' if semi else '')+(' 人工智能ETF' if ai else '')+(' 科技ETF' if tech else '')
        return [(market+' '+names+' 基金名称和代码').strip(),
                ('中国 芯片ETF 科创板ETF 名称和跟踪指数' if cn and semi else '美国 SOXX SMH 基金名称和跟踪指数' if semi else market+' 人工智能主题基金 名称和跟踪方向')]
    if purpose=='quotes':
        if semi:
            return [('国证半导体芯片指数' if cn else '费城半导体指数')+' 最近收盘点位和交易日期',
                    (market+' 半导体及半导体生产设备行业 指数最新行情')]
        if ai:return [market+' 人工智能概念指数 最近收盘和日期',market+' AI算力板块 最新行情']
        if tech:return [('科创50指数' if cn else '纳斯达克100指数')+' 最近收盘和交易日期',market+' 科技行业指数 最新行情']
    if purpose=='news':return [market+' '+('半导体 芯片' if semi else '人工智能' if ai else '科技')+' 行业研究',text.split('：')[0]]
    return []


def valid_rewrite(value, original=''):
    return (isinstance(value,str) and 1<=len(value.strip())<=120
            and not re.search(r'https?://|密钥|密码|验证码|转账|下单|申购|赎回',value,re.I)
            and (not requested_market(original) or requested_market(value)==requested_market(original)))


def selected_candidates(products,query,limit=4):
    """Prefer industry relevance over whichever rows the vendor listed first."""
    if re.search(r'ETF|基金|QDII|LOF',query,re.I):
        products=[p for p in products if re.search(r'ETF|基金|QDII|LOF|fund',p.get('kind','')+' '+p.get('name',''),re.I)]
    def score(p):
        text=(p.get('name','')+' '+p.get('tracking','')).casefold()
        weights=[(r'半导体|芯片|semiconductor',r'半导体|芯片|晶圆|semiconductor'),
                 (THEMES['ai'][1],r'人工智能|\bai\b|算力|推理|inference'),
                 (r'科技|tech',r'科技|tech')]
        return sum(3 for requested,matched in weights if re.search(requested,query,re.I) and re.search(matched,text,re.I))
    return sorted(products,key=score,reverse=True)[:limit]
