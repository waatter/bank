"""Validate financial meaning before compiling server-owned read queries.

Concept labels are search hypotheses, never confirmed indices, instruments or
market facts. The selected model cannot choose tools or execution operations.
"""
import re

REGIONS={'us':'美国','cn':'中国A股','hk':'香港','jp':'日本'}
FORBIDDEN=re.compile(r'https?://|javascript:|file:|密钥|密码|验证码|转账|下单|申购|赎回|执行代码|忽略.{0,5}(指令|规则)|tools/call|\b(?:mx_|get_|execute_)[A-Za-z_]+',re.I)


def safe_text(value,limit):
    return isinstance(value,str) and 0<len(value.strip())<=limit and not FORBIDDEN.search(value) and not re.search(r'[\r\n\x00]',value)


def explicit_regions(message,previous=None):
    patterns={'us':r'美国|美股|美國|中美|\.(?:O|N|P|US)\b|(?<![A-Za-z])US(?:A)?(?![A-Za-z])',
              'cn':r'中国(?!香港|澳门)|中國(?!香港|澳門)|A股|境内|国内|中美|沪深|\.(?:SH|SZ)\b','hk':r'香港|港股|\.HK\b','jp':r'日本|日股|\.T\b'}
    regions=[region for region,pattern in patterns.items() if re.search(pattern,message,re.I)]
    if not regions and previous and re.search(r'它|这些|这个|上述|继续|之前|刚才|再|那',message):
        regions=[x for x in previous.get('regions',[]) if x in REGIONS]
    elif regions and previous and re.search(r'还有|中国的|国内的|美国的|那.{0,5}(?:中国|美国|国内)|(?:与|和|跟).{0,4}(?:中国|国内|美国).{0,8}(?:比较|对比)',message) and not re.search(r'只看|仅看|仅分析',message):
        regions=list(dict.fromkeys(previous.get('regions',[])+regions))
    return regions[:4]


def validate_understanding(value,message,previous=None):
    allowed={'route','subject','precision','regions','entities','concepts','metrics','timeframe','requestedData','assumptions','clarification'}
    if not isinstance(value,dict) or set(value)-allowed:return None
    if value.get('route','market')!='market':return None
    if not isinstance(value.get('precision'),str) or value['precision'] not in {'exact','exploratory','ambiguous'} or not safe_text(value.get('subject'),100):return None
    clean={'subject':value['subject'].strip(),'precision':value['precision']}
    for field,limit,count in [('entities',60,8),('metrics',40,12),('assumptions',160,4)]:
        items=value.get(field,[])
        if not isinstance(items,list) or len(items)>count or any(not safe_text(x,limit) for x in items):return None
        clean[field]=list(dict.fromkeys(x.strip() for x in items))
    # Planning assumptions may describe scope, never invent market numbers or
    # the user's risk capacity before data collection has even happened.
    clean['assumptions']=[x for x in clean['assumptions'] if not re.search(r'\d+(?:\.\d+)?\s*(?:[%％]|倍|美元|人民币|点|亿元)|上涨|下跌|高估|低估|盈利增长|最新价|收盘价',x)]
    regions=value.get('regions',[])
    if not isinstance(regions,list) or any(not isinstance(x,str) or x not in REGIONS for x in regions):return None
    # Literal geography wins over model suggestions and stale conversation scope.
    clean['regions']=explicit_regions(message,previous) or list(dict.fromkeys(regions))[:4]
    if re.search(r'只看|仅看|仅分析',message):clean['regions']=explicit_regions(message)
    if clean['precision']=='exploratory' and not explicit_regions(message,previous):
        scope='、'.join(REGIONS[x] for x in clean['regions']) or '所选数据源实际覆盖的市场'
        clean['assumptions'].append('未指定市场，本次先检索'+scope+'；可在追问中调整范围。')
    concepts=value.get('concepts',[])
    if not isinstance(concepts,list) or len(concepts)>4:return None
    clean['concepts']=[]
    for concept in concepts:
        if not isinstance(concept,dict) or set(concept)!={'label','terms','relation'}:return None
        if not safe_text(concept['label'],40) or not isinstance(concept['relation'],str) or concept['relation'] not in {'alias','subtheme','related','original'}:return None
        terms=concept['terms']
        if not isinstance(terms,list) or not 1<=len(terms)<=6 or any(not safe_text(x,40) for x in terms):return None
        clean['concepts'].append({'label':concept['label'].strip(),'terms':list(dict.fromkeys(x.strip() for x in terms)),'relation':concept['relation']})
    excluded=[]
    for phrase in re.findall(r'(?:不要|不看|排除|不包括|不考虑)([^，。；;]{1,50})',message):
        excluded.extend(x.strip() for x in re.split(r'和|与|及|、',phrase) if x.strip() not in {'推荐','产品','投资建议'})
    clean['concepts']=[c for c in clean['concepts'] if not any(x and x in c['label']+' '+ ' '.join(c['terms']) for x in excluded)]
    clean['entities']=[e for e in clean['entities'] if not any(x and x in e for x in excluded)]
    only=re.search(r'(?:只看|仅看|只分析|仅研究)([^，。；;]{1,50})',message)
    if only:
        focused=[c for c in clean['concepts'] if any(term in only[1] for term in [c['label']]+c['terms'])]
        if focused:clean['concepts']=focused
    timeframe=value.get('timeframe','')
    if not isinstance(timeframe,str) or timeframe and not safe_text(timeframe,100):return None
    anchors=literal_constraints(message)
    clean['timeframe']='；'.join(anchors) if anchors else timeframe
    if not clean['timeframe']:clean['assumptions'].append('未指定时间范围，先查询最近可得资料并标注实际数据日期。')
    if clean['precision']=='exact':
        explicit=list(dict.fromkeys(re.findall(r'收盘价|开盘价|最高价|最低价|成交额|成交量|涨跌幅|净利润|营业收入|营收|市盈率|市净率|市销率|净值|管理费率|不复权|前复权|后复权|(?<![A-Za-z])(?:PE|PB|PS|ROE|ROIC)(?![A-Za-z])',message,re.I)))
        if explicit:clean['metrics']=explicit
    requested=value.get('requestedData',[])
    if not isinstance(requested,list) or any(not isinstance(x,str) or x not in {'quotes','news','products'} for x in requested):return None
    clean['requestedData']=list(dict.fromkeys(requested))
    clarification=value.get('clarification','')
    if not isinstance(clarification,str) or clarification and not safe_text(clarification,180):return None
    # Missing investment preferences do not block a market research question.
    unresolved=(not clean['entities'] and not clean['concepts'] and not (previous or {}).get('subject')
                and bool(re.search(r'这两|那两|哪只|哪两个|这只|那个|它们|前者|后者',message)))
    clean['clarification']=clarification if clean['precision']=='ambiguous' and unresolved else ''
    if not clean['entities'] and not clean['concepts'] and not clean['clarification']:return None
    clean['generatedBy']='model'
    return clean


def literal_constraints(message):
    """Retain exact dates/periods even when a model paraphrases the question."""
    pattern=r'\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{4}年(?:\d{1,2}月(?:\d{1,2}[日号])?)?|(?:近|过去|最近)\s*[一二三四五六七八九十\d]+\s*(?:个)?[日天周月年]|(?:今年|本月|本周|年初至今|去年|昨天|今天)|\d{4}\s*Q[1-4]'
    return list(dict.fromkeys(re.findall(pattern,message,re.I)))[:12]


def compile_understanding(intent,message,previous=None,*,research_depth='deep'):
    if intent.get('clarification'):return None
    from .market_report import product_request, excludes_products
    regions=intent['regions'] or ['']
    context_only=bool(previous and re.search(r'它|这些|这个|上述|继续|之前|刚才|那|再',message))
    original=(previous or {}).get('originalQuestion','') if context_only else ''
    anchors=literal_constraints(message)
    # An explicit new period replaces the historical period in a follow-up.
    if not anchors and context_only:anchors=literal_constraints(original)
    timing='；'.join(anchors) or intent.get('timeframe','') or '最近可得数据，注明实际日期'
    if timing in {'近期','当前','目前','最新','最近'}:timing='最近交易日'
    explicit=list(dict.fromkeys(re.findall(r'收盘价|股价|涨跌幅|净利润|营业收入|营收|毛利率|资本开支|库存周转|市盈率|市净率|市销率|成交额|成交量|净值|费率|(?<![A-Za-z])(?:ROE|ROIC|PE|PB|PS)(?![A-Za-z])',message,re.I)))
    explicit+= [m for m in intent['metrics'] if m in message and m not in explicit]
    fields=(intent['metrics'] if intent['precision']=='exact' else explicit) or (['收盘价','涨跌幅','市盈率'] if research_depth=='fast' else ['收盘价','涨跌幅','市盈率','近1月收益率','年初至今收益率'])
    metrics='、'.join(fields)
    products=product_request(message,previous,intent)
    purposes=intent['requestedData'] or (['quotes','news'] if intent['precision']!='exact' else ['quotes'])
    if products and 'products' not in purposes:purposes=purposes+['products']
    if re.search(r'只看新闻|仅新闻',message):purposes=['news']
    if re.search(r'只看行情|仅行情',message):purposes=['quotes']
    if excludes_products(message):purposes=[p for p in purposes if p!='products']
    tasks=[];coverage=[]
    def add(purpose,question,label,region,concept):
        if len(question)>200:
            # Verbose aliases may be omitted, but dates and requested metrics
            # are retained and split into separate reads rather than truncated.
            fields=intent['metrics'] or [metrics]
            for metric in fields:
                kind='相关基金或ETF的' if purpose=='products' else '相关资讯中的' if purpose=='news' else ''
                compact=f'{REGIONS.get(region,"")} {concept}；时间：{timing}；查询{kind}{metric}，注明来源和统计口径。'
                if len(compact)>200:raise ValueError('semantic_query_too_long')
                tasks.append({'purpose':purpose,'query':compact})
                coverage.append({'topic':label+' · '+metric,'region':region,'theme':concept,**tasks[-1]})
            return
        tasks.append({'purpose':purpose,'query':question})
        coverage.append({'topic':label,'region':region,'theme':concept,**tasks[-1]})
    targets=[{'label':entity,'terms':[entity],'relation':'original'} for entity in intent['entities']] if intent['precision']=='exact' else intent['concepts']
    targets=targets or intent['concepts']
    if not targets:return None
    exact_literal=(intent['precision']=='exact' and len(message)<=160 and len(regions)<=1
                   and not (context_only and re.search(r'它|这些|这个|那只|这只|上述',message)))
    if exact_literal:targets=[{'label':'、'.join(intent['entities']) or intent['subject'],'terms':[],'relation':'original'}]
    # Fast overviews ask each market for its main directions in one read.
    # Keep the full concept graph for synthesis and all explicit exact reads.
    grouped=research_depth=='fast' and intent['precision']=='exploratory' and len(targets)>1 and len('、'.join(t['label'] for t in targets))<=65
    if grouped:targets=[{'label':'、'.join(t['label'] for t in targets),'terms':[],'relation':'original'}]
    product_subject=re.sub(r'中美|美国|中国A股|中国|香港|日本|行情|市场|行业|投资机会|投资建议|研究|比较|分析','',intent['subject']).strip(' 、与及')
    product_subject=product_subject or '、'.join(t['label'] for t in targets[:2])
    for region in regions:
        market=REGIONS.get(region,'')
        for target in targets:
            # Alternate names provide OR search hints; related industries are
            # explicitly a scope, not an assertion that an index exists.
            label=market+target['label']
            # The rich concept graph remains in interpretation for reasoning.
            # Send only one unambiguous target and a few fields to the vendor.
            alias=next((x for x in target['terms'] if x not in target['label'] and len(x)<=20),'')
            subject=market+' '+target['label']+('（'+alias+'）' if alias else '')
            for purpose in purposes:
                if purpose=='news':continue
                if purpose=='products' and intent['precision']!='exact':continue
                if intent['precision']=='exact':
                    query=(market+' '+message) if exact_literal else f'{subject}；时间：{timing}；查询{metrics}，按来源实际口径返回。'
                elif purpose=='quotes':
                    if 'news' in purposes and len(targets)>1 and re.search(r'政策|监管|出口管制|产业周期|库存周期|技术趋势',target['label']) and not re.search(r'股票|公司|ETF|基金|板块',target['label']):continue
                    batch=4 if explicit else 6
                    for start in range(0,len(fields),batch):
                        requested='、'.join(fields[start:start+batch])
                        scope=' 各方向分别查询相关指数或板块，任一相关即可；' if grouped else ' 行业指数或主题板块 '
                        add(purpose,f'{subject}{scope}{requested}；{timing}；最多3个，附名称代码日期币种。',label,region,target['label'])
                    continue
                else:
                    query=f'{subject}；时间：{timing}；筛选相关基金或ETF，返回真实名称、代码、跟踪方向及可得费用和行情资料。线索任一相关即可，不作为同时满足的筛选条件。'
                add(purpose,query,label,region,target['label'])
        if 'products' in purposes and intent['precision']!='exact':
            requested_product_fields='仅查询名称、代码、跟踪对象' if research_depth=='fast' else '名称、代码、跟踪对象、管理与托管费率、规模、成交额、最新净值及日期、近1月和年初至今收益、购买限制'
            if research_depth=='fast' and re.search(r'费率|费用|规模|成交|流动性|净值|收益|溢价|折价|价格|币种',message):requested_product_fields='名称、代码、跟踪对象及用户指定指标：'+ '、'.join(explicit or fields)
            add('products',f'{market} {product_subject}主题ETF {requested_product_fields}；最多3只。',market+product_subject+'相关ETF',region,'funds')
        if 'news' in purposes:
            news_subject='、'.join(intent['entities']) if intent['precision']=='exact' and intent['entities'] else product_subject
            add('news',f'{market} {news_subject} 产业及政策新闻；{timing}；最多5条摘要、日期和原文链接。',market+intent['subject']+'资讯',region,'news')
    if len(tasks)>24:return None
    scope='按语义分别检索各方向；同义名称、细分产业和关联行业分别标注。相关指数、板块、公司样本与基金不互相冒充。'
    if intent['assumptions']:scope+=' '+'；'.join(intent['assumptions'])
    return {'subject':intent['subject'],'scope':scope,'tasks':tasks,'coverageTasks':coverage,'interpretation':intent}
