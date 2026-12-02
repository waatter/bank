"""Grounded research reports and source references shared by both assistants."""
import re
from urllib.parse import urlsplit


def excludes_products(message):
    return bool(re.search(r'不要.{0,4}(产品|推荐)|不(?:用|需要).{0,4}(产品|推荐)|只看新闻|仅新闻|只看行情|仅行情',message))


def wants_products(message):
    if excludes_products(message):
        return False
    return bool(re.search(r'产品|推荐|ETF|QDII|基金|配置|投资工具|投资建议|投资参考|投资机会|投资方向|投资选择|值得投资|怎么投资|如何投资|如何参与|怎么参与|买什么|投什么',message,re.I))


def product_request(message,previous=None,interpretation=None):
    if excludes_products(message):return False
    if wants_products(message):return True
    # The selected model's validated meaning can express an implicit product
    # comparison; a second keyword gate must not discard that interpretation.
    if isinstance(interpretation,dict) and 'products' in interpretation.get('requestedData',[]):return True
    return bool((previous or {}).get('productRequested') and re.search(r'中国|国内|美国|这些|这个|继续|对比|比较|那|还有|财务情况|投资',message))


def source_links(entry):
    links=[];seen=set()
    candidates=[item.get('url','') for item in entry.get('normalized',{}).get('news',[])]
    candidates+=re.findall(r'https://[^\s<>"\]\[{}]+',entry.get('summary',''))
    for value in candidates:
        try:
            parsed=urlsplit(value)
            if parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password or value in seen:continue
        except ValueError:
            continue
        seen.add(value);links.append(value)
    return links[:8]


def _cell(value):
    return ('未提供' if value is None or value=='' else str(value)).replace('|','／').replace('\n',' ')[:250]


def markdown_table(columns,rows):
    if not rows:return ''
    return '\n'.join(['| '+' | '.join(_cell(x) for x in columns)+' |',
                      '| '+' | '.join('---' for _ in columns)+' |']+
                     ['| '+' | '.join(_cell(x) for x in row)+' |' for row in rows[:12]])


def build_report(research, observation, message):
    entries=research.get('entries',[])
    sources=[]
    for i,entry in enumerate(entries,1):
        source={'id':f'R{i}','provider':entry['provider'],'purpose':entry['purpose'],'query':entry['query'],
                'fetchedAt':entry['fetchedAt'],'summary':entry['summary'],'urls':source_links(entry),
                'resultRef':entry.get('resultRef'),'metricResultRef':entry.get('metricResultRef'),
                'toolOutcomes':entry.get('toolOutcomes',[]),
                'retrievalScope':entry.get('retrievalScope',''),
                'previewTruncated':entry.get('normalized',{}).get('previewTruncated',False)}
        if entry.get('metricQuery'):source['query']+='；指标补查：'+entry['metricQuery']
        sources.append(source)
    lines=['## 一、结论先看',observation]
    interpretation=research.get('interpretation',{})
    if interpretation:
        directions=[x['label']+'（'+'、'.join(x['terms'])+'）' for x in interpretation.get('concepts',[])]
        if directions:lines.append('本次检索方向：'+'；'.join(directions)+'。细分与关联方向分别比较，不视为同一个行业指数。')
        if interpretation.get('assumptions'):lines.append('采用的范围：'+'；'.join(interpretation['assumptions']))
    if research['status']=='partial':lines.append('本次部分数据未取得，以下判断仅依据已返回的内容。')
    if research.get('coverage'):
        labels={'quotes':'行情与估值','news':'行业新闻','products':'产品候选'}
        lines.append('### 本次查询覆盖')
        lines.append(markdown_table(['研究方向','查询内容','结果','依据'],
                    [[x['topic'],labels[x['purpose']],x['status'],'['+x['reference']+']' if x.get('reference') else '未取得'] for x in research['coverage']]))
    lines+=['## 二、行情与数据']
    for entry in entries:
        if entry.get('retrievalScope')=='company_samples':lines.append(entry.get('notice',''))
    quotes=[]
    for i,entry in enumerate(entries,1):
        for quote in entry.get('normalized',{}).get('quotes',[]) or ([entry['quote']] if entry.get('quote') else []):
            change=quote.get('changePercent')
            if quote.get('basis'):continue  # Dated indicator series have their own unit/definition table below.
            quotes.append([quote['name'],quote['symbol'],quote['price'],quote.get('currency') or '未提供',
                           str(change).rstrip('%')+'%' if change is not None else '未提供',quote['asOf'] or '未提供',f'[R{i}]'])
    if quotes:
        lines.append(markdown_table(['标的','代码','价格','币种','涨跌幅','报价时间','依据'],quotes))
    else:
        for i,entry in enumerate(entries,1):
            normalized=entry.get('normalized',{})
            if entry['purpose'] in {'quotes','products'} and not normalized.get('tables') and not normalized.get('indicators'):
                lines.append(entry['summary'][:2500]+f' [R{i}]')
    # Rich terminal fields (period returns, earnings, valuations) remain visible
    # as tables rather than being serialized as raw JSON in the answer.
    for i,entry in enumerate(entries,1):
        indicators=entry.get('normalized',{}).get('indicators',[])
        if indicators:
            lines.append(markdown_table(['指标','来源最新有效值','币种','每单位','数据日期','口径','依据'],
                         [[x['name'],x['price'],x['currency'],x['unit'],x['asOf'],x['basis'],f'[R{i}]'] for x in indicators]))
            lines.append('以上是来源返回序列中的最新有效观测值，不保证实时；月均价、指数和最高/最低价仅作参考。缺失数据未向前补造，币种与重量单位未做换算。')
        for table in entry.get('normalized',{}).get('tables',[])[:2]:
            if not table.get('indicatorTable') and (not quotes or len(table['columns'])>8 or any(re.search(r'市盈率|估值|近.{0,3}[周月年季]|年初|PE|利润|营收',c,re.I) for c in table['columns'])):
                lines.append(markdown_table(table['columns'],table['rows'])+f'\n数据依据 [R{i}]')
    lines+=['## 三、新闻与分析依据']
    news_count=0
    for i,entry in enumerate(entries,1):
        for item in entry.get('normalized',{}).get('news',[])[:4]:
            news_count+=1
            lines.append('- '+item['title'][:250]+('（'+item['publishedAt']+'）' if item.get('publishedAt') else '')+f' [R{i}]')
        if entry['purpose']=='news' and not entry.get('normalized',{}).get('news'):
            concise=re.sub(r'https?://\S+','（原文见参考来源）',entry['summary'])
            lines.append(concise[:1200]+f' [R{i}]');news_count+=1
    if not news_count:lines.append('本次没有取得可引用的相关新闻，不能据此认定市场没有重要事件。')
    lines.append('涨跌表现、业绩变化与估值变化需要分开核对。当前报价可以说明样本的相对强弱，单条新闻不能证明整个行业涨跌的原因。')
    include_products=wants_products(message)
    if include_products:
        lines+=['## 四、产品参考']
        products=[(i,e) for i,e in enumerate(entries,1) if e['purpose']=='products']
        for i,entry in products:
            normalized=entry.get('normalized',{})
            candidates=normalized.get('products',[])
            if candidates:
                lines.append(markdown_table(['候选名称','代码','类型／市场','跟踪对象','费率（来源口径）','币种','流动性','购买限制','资料日期','依据'],
                    [[x['name'],x['symbol'],'／'.join(filter(None,[x.get('kind'),x.get('market')])),x.get('tracking'),x.get('fee'),
                      x.get('currency'),x.get('liquidity'),x.get('restrictions'),x.get('asOf'),f'[R{i}]'] for x in candidates]))
                if any(x.get('price') is not None or x.get('nav') is not None or x.get('premium') or x.get('size') for x in candidates):
                    lines.append(markdown_table(['候选','价格','报价日期','净值','净值日期','规模','规模日期','近1月','年初至今','折溢价率','依据'],
                        [[x['name'],x.get('price'),x.get('asOf'),x.get('nav'),x.get('navDate'),x.get('size'),x.get('sizeDate'),x.get('return1m'),x.get('ytd'),x.get('premium'),f'[R{i}]'] for x in candidates]))
            if not candidates:
                for table in normalized.get('tables',[])[:2]:lines.append(markdown_table(table['columns'],table['rows'])+f'\n依据 [R{i}]')
            if not normalized.get('tables') and not candidates:lines.append(entry['summary'][:2000]+f' [R{i}]')
        if not products:lines.append('当前数据未覆盖产品资料，暂不能给出已核实的产品清单。')
        if any(e.get('normalized',{}).get('products') for _,e in products):
            lines.append('以上为本次来源返回的候选，可按实际跟踪方向比较；费率、流动性或购买限制缺失的项目标为未提供，不因此隐藏已核实的名称和代码。候选不代表已完成适当性或购买资格核验。')
        lines.append('比较产品时需核对跟踪对象、费用、币种、流动性与购买限制；未返回的费率、区间收益或适当性信息不补造。')
    lines+=['## '+('五' if include_products else '四')+'、风险与待核实',research.get('notice',''),
            '报价日期和币种以来源字段为准；获取时间不等于数据发布时间。未取得的历史收益、估值与财务数据不足以支持相关结论。']
    return {'title':research['query']+'｜行情与研究参考','markdown':'\n\n'.join(filter(None,lines)),
            'sources':sources,'sourceCount':len(sources),'synthesis':'facts',
            'asOf':research.get('fetchedAt','')}


def cited_answer(text,sources):
    """Reject fabricated reference IDs; source existence is not claim verification."""
    if not isinstance(text,str) or not 1<=len(text)<=22000:return False
    refs=set(re.findall(r'\[(R\d+)\]',text))
    allowed={s['id'] for s in sources}
    return bool(refs) and refs<=allowed and not text.lstrip().startswith(('{','[{' ,'```json'))


def normalize_citations(text):
    """Accept equivalent footnote typography; validation still checks every ID."""
    if not isinstance(text,str):return text
    text=re.sub(r'[【\[]\s*[Rr]\s*(\d+)\s*[】\]]',r'[R\1]',text)
    return re.sub(r'(?<!!)\[(\d+)\](?!\()',r'[R\1]',text)
