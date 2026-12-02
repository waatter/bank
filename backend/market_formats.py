"""Read vendor table formats without interpreting status envelopes as securities."""
import re


def header_parts(label):
    label=str(label)
    date=re.search(r'[-－](\d{4}[.\-/]\d{2}[.\-/]\d{2})$',label)
    dated=date.group(1).replace('.','-').replace('/','-') if date else ''
    base=label[:date.start()] if date else label
    prefix=re.match(r'^(\d{4})年(\d{1,2})月(\d{1,2})[日号]\s*',base)
    if prefix:
        dated=f'{int(prefix[1]):04d}-{int(prefix[2]):02d}-{int(prefix[3]):02d}'
        base=base[prefix.end():]
    unit=re.search(r'[（(](?:单位[：:]\s*)?(%|％|元|份|美元|人民币|亿元|万元|点|倍|USD|CNY|HKD)[）)]$',base,re.I)
    return (base[:unit.start()] if unit else base), (unit.group(1) if unit else ''), dated


def markdown_tables(text):
    lines=text.splitlines();tables=[];i=0
    def cells(line):
        line=line.strip()
        if line.startswith('|'):line=line[1:]
        if line.endswith('|'):line=line[:-1]
        return [x.strip().replace('\\|','|') for x in re.split(r'(?<!\\)\|',line)]
    while i+1<len(lines):
        if '|' not in lines[i] or not re.fullmatch(r'[\s|:\-]+',lines[i+1]) or '---' not in lines[i+1]:
            i+=1;continue
        headers=cells(lines[i]);values=[];i+=2
        while i<len(lines) and '|' in lines[i] and lines[i].strip().startswith('|'):
            row=cells(lines[i])
            if len(row)==len(headers):values.append(row)
            i+=1
        if headers and values:tables.append({'columns':headers,'rows':values})
    return tables


def topic_score(text,query):
    themes=[(r'半导体|芯片|semiconductor',r'半导体|芯片|晶圆|semiconductor'),
            (r'(?<![A-Za-z])AI(?![A-Za-z])|人工智能|算力|大模型|具身智能|机器人|artificial intelligence',r'人工智能|(?<![A-Za-z])AI(?![A-Za-z])|算力|大模型|生成式|数据中心|推理|具身智能|artificial intelligence|robotics|机器人'),
            (r'科技|technology|\btech\b',r'科技|technology|\btech\b')]
    return sum(3 for requested,matched in themes if re.search(requested,query,re.I) and re.search(matched,text,re.I))


def unrelated_membership(row,query):
    """Reject an explicitly unrelated universe, not companies with no classification."""
    from .provider_routes import identities
    if not query or identities(query):return False
    labels=[str(v) for k,v in row.items() if v and re.search(r'所属(?:板块|行业|概念)|概念板块|行业分类|industry|sector',str(k),re.I)]
    if not labels:return False
    names=[str(v) for k,v in row.items() if v and re.fullmatch(r'证券简称|证券名称|基金名称|名称|name',str(k),re.I)]
    label=' '.join(names+labels)
    if topic_score(label,query):return False
    # Also support arbitrary model-selected sectors instead of an AI-only rule.
    target=re.split(r'行业指数|主题板块|收盘价|最新价|[；;：:]',query)[0]
    target=re.sub(r'中国A股|中国|美国|香港|日本|相关|最近|行情|指数|板块|主题','',target)
    words=[w.strip() for w in re.split(r'[\s（）()、与及和/]+',target) if len(w.strip())>=2]
    if any(word.casefold() in label.casefold() for word in words):return False
    return bool(words)


def market_of(symbol,name='',market=''):
    market=str(market).casefold()
    label=str(symbol)+' '+str(name)+' '+str(market)
    if re.search(r'\.T\b|东京证券交易所|日本市场|Tokyo',label,re.I) or market=='jp':return 'jp'
    if re.search(r'\.(?:L|LN|DE|PA|AS|AX|TO)\b|伦敦证券交易所|London Stock',label,re.I):return 'other'
    if re.search(r'\.HK\b|港股|香港',label,re.I):return 'hk'
    if re.search(r'\.(?:O|OQ|N|NQ|P|US|UW|UN)\b|\[US\]|美国|美股|纳斯达克交易所|纽约证券交易所|NASDAQ|NYSE',label,re.I) or market=='us':return 'us'
    if re.search(r'\.(?:SH|SZ|BJ|OF)\b|中国A股|上交所|深交所|北交所',label,re.I) or re.fullmatch(r'\d{6}',str(symbol)) or market=='cn':return 'cn'
    return ''


def requested_market(query):
    us=bool(re.search(r'美国|美股|费城|纳斯达克',query))
    cn=bool(re.search(r'中国|A股|国内|境内|国证|科创',query))
    return 'us' if us and not cn else 'cn' if cn and not us else ''


def exposure_market(name,tracking):
    """Listing exchange and underlying exposure are separate facts (e.g. SMHC)."""
    label=str(name)+' '+str(tracking)
    if re.search(r'美国|美股|费城|纳斯达克|\bUS\b|\bUSA\b',label,re.I):return 'us'
    if re.search(r'中国|A股|中证|国证|科创|\bChina\b',label,re.I):return 'cn'
    return ''


def empty_text(text):
    text=text.strip()
    return bool(re.fullmatch(r'(?:抱歉[，,。 ]*)?(?:没(?:有)?找到(?:相关)?数据|未(?:查询到|查到|找到|检索到)(?:相关)?(?:数据|结果|记录)|暂无(?:相关)?(?:数据|结果)|无(?:相关)?(?:数据|记录)|no\s+(?:data|results?|records?)(?:\s+(?:found|available))?|not\s+found)[。.!！\s]*',text,re.I)
                or (text.startswith('# 请求结果') and re.search(r'本次[^\n]{0,60}(?:结果为空|未查询到|暂无数据)',text)))
