"""Bounded normalization of vendor JSON, MCP text and Wind column/row tables."""
import json
import math
import re
from datetime import datetime, timezone
from .market_formats import header_parts, markdown_tables, topic_score, market_of, requested_market, exposure_market, unrelated_membership


def _key(value):
    value=header_parts(value)[0]
    return re.sub(r'[\s_().（）%％-]', '', str(value)).casefold()


FIELDS = {
    'symbol': ['symbol','code','ticker','windcode','thscode','security_code','stock_code','fund_code','代码','Wind代码','证券代码','股票代码','基金代码','产品代码','01. symbol'],
    'name': ['name','security_name','security_name_abbr','stock_name','fund_name','证券简称','证券名称','股票名称','基金简称','基金简称(官方)','基金名称','基金全称','产品名称','名称','中文简称'],
    'price': ['price','latest','close','close_price','latest_price','最新价格','最新价','现价','最新成交价','最新交易日收盘价','最新点位','收盘价','收盘价格','收盘点位','指数点位','收盘指数','点位','05. price'],
    'changePercent': ['percent','changePercent','change_rate','pct_chg','涨跌幅','最新涨跌幅','日涨跌幅','10. change percent'],
    'pe':['pe','pe_ttm','PETTM','PE(TTM)','市盈率','市盈率TTM','市盈率PE_TTM','最新交易日市盈率'],
    'asOf': ['asOf','date','trade_date','交易时间','报价时间','行情时间','交易日期','最新交易日','报价日期','日期','hqDate','07. latest trading day'],
    'currency': ['currency','交易币种','币种','货币','交易货币','计价币种','结算币种'],
    'title': ['title','标题','新闻标题'], 'content': ['content','summary','description','正文','摘要'],
    'url': ['url','link','链接','原文链接','来源链接'],
    'publishedAt': ['publishedAt','cTime','ctime','create_time','发布时间','发布日期','时间'],
    'tracking':['tracking','benchmark','underlying','跟踪对象','跟踪指数','跟踪指数名称','业绩比较基准','业绩比较标准','跟踪标的','投资方向','主题'],
    'fee':['expenseRatio','fee','TER','总费率','综合费率','管理费率','管理费','费率','费用率'],
    'custodyFee':['custodyFee','托管费率','托管费'],
    'liquidity':['liquidity','成交额','成交量','日均成交额','日均成交量','资产规模','基金规模','规模'],
    'restrictions':['restrictions','购买限制','交易限制','申购限制','购买条件'],
    'kind':['kind','type','产品类型','基金类型','基金投资类型','运作方式','证券类型'],
    'market':['market','交易市场','上市市场','市场','上市地点','基金上市地点','上市交易所','交易所','上市地所属国家或地区代码'],
    'nav':['nav','单位净值','基金净值','最新净值'],
    'navDate':['navDate','净值日期','净值公布日期'],
    'premium':['premium','溢价率','折溢价率','折价率'],
    'ytd':['ytd','年初至今收益率','年初至今收益','今年以来收益率','年初至今涨跌幅','年内涨跌幅'],
    'return1m':['return1m','近1月收益率','近1月收益','近1月涨跌幅','近一个月涨跌幅'],
    'size':['aum','基金规模','资产规模','最新规模'],
}


def _field(row, name):
    values = {_key(k):v for k,v in row.items()}
    for alias in FIELDS[name]:
        value = values.get(_key(alias))
        if isinstance(value,str):value=value.strip()
        if value is not None and value != '' and (not isinstance(value,str) or value.casefold() not in {'invalid','--','—','n/a','null','none'}):
            return value.split('|',1)[0].strip() if isinstance(value,str) and re.search(r'\|\d{4}-\d{2}-\d{2}$',value) else value
    return None


def _date(value):
    if value is None:
        return ''
    text = str(value).strip()
    if text.casefold() in {'invalid','--','—','n/a','null','none'}:return ''
    if re.fullmatch(r'0+(?:[ T]0{2}:0{2}:0{2})?',text):return ''
    if re.fullmatch(r'\d{8}(?:\s+.*)?',text):
        return text[:4]+'-'+text[4:6]+'-'+text[6:8]+text[8:]
    if re.fullmatch(r'\d{10}|\d{13}',text):
        try:
            stamp = float(text)/(1000 if len(text)==13 else 1)
            return datetime.fromtimestamp(stamp,timezone.utc).isoformat()
        except (ValueError,OSError,OverflowError):
            pass
    return text[:120]


def _measured(row, field, tables):
    value=_field(row,field)
    if value is None:return ''
    aliases={_key(x) for x in FIELDS[field]}
    key=next((k for k in row if _key(k) in aliases),'')
    unit=next((u for t in tables for n,u in zip(t['columns'],t['units']) if n==key and u),'') or header_parts(key)[1]
    text=str(value)[:200]
    if unit and not text.endswith(unit):text+=' '+unit
    if field=='fee' and not unit and isinstance(value,(int,float)):text+='（来源未标单位）'
    return text


def _field_date(row,field):
    aliases={_key(x) for x in FIELDS[field]}
    for key,value in row.items():
        if _key(key) not in aliases or value is None:continue
        if isinstance(value,str) and re.search(r'\|\d{4}-\d{2}-\d{2}$',value):return value.rsplit('|',1)[1]
        if header_parts(key)[2]:return header_parts(key)[2]
    return ''


def _gold_indicators(tables):
    """Unpivot dated gold series without turning monthly/index/high values into spot quotes."""
    indicators=[]
    for table in tables:
        names=table['columns']
        date_index=next((i for i,name in enumerate(names) if _key(name) in {'日期','时间','date','tradedate'}),None)
        if date_index is None:continue
        found=False
        for i,(name,unit) in enumerate(zip(names,table['units'])):
            if not re.search(r'黄金|金\(|金（|Au\s*\d|\bgold\b|XAU',name,re.I):continue
            if not re.search(r'价格|现货|价:|价：|price|XAU|Au\s*\d',name,re.I):continue
            candidates=[]
            for row in table['rows']:
                value=row[i]
                try:number=float(str(value).replace(',',''))
                except (ValueError,TypeError):continue
                if isinstance(value,bool) or not math.isfinite(number):continue
                dated=_date(row[date_index])
                # Undated values cannot establish which observation is latest.
                if not re.match(r'^\d{4}-\d{2}(?:-\d{2})?(?:$|[ T])',dated):continue
                candidates.append((dated,value))
            if not candidates:continue
            dated,value=max(candidates,key=lambda pair:pair[0])
            label=name+' '+unit
            reference=bool(re.search(r'世界银行|World Bank|名义|月度|月均|年度|年均|指数|最高|最低|开盘|high|low|index',label,re.I)) or bool(re.fullmatch(r'\d{4}-\d{2}',dated))
            currency='USD' if re.search(r'美元|USD|US\$',label,re.I) else 'CNY' if re.search(r'人民币|CNY|RMB',label,re.I) else ''
            measure='金衡盎司' if re.search(r'金衡盎司|troy|/oz',label,re.I) else '千克' if re.search(r'千克|公斤|/kg',label,re.I) else '克' if re.search(r'/克|元每克|/g\b',label,re.I) else ''
            indicators.append({'name':name,'symbol':'','price':value,'asOf':dated,'currency':currency,
                               'unit':measure or unit,'basis':'参考指标（不作即时报价）' if reference else '来源日期的价格（非实时保证）',
                               'referenceOnly':reference,'changePercent':None})
            found=True
        if found:table['indicatorTable']=True
    return indicators[:40]


def normalize_market_data(data, query=''):
    tables, rows, texts, seen = [], [], [], set()
    budget = [0]
    limited=[False]
    totals={'rows':0,'columns':0,'tables':0}
    definitions=[];unrelated=[0]
    region=requested_market(query)

    def selected_match(symbol,selected):
        if selected is None:return True
        def base(code):return re.sub(r'\.(?:sh|sz|bj|of|o|n|p|us)$','',str(code).casefold())
        return base(symbol) in {base(code) for code in selected}

    def accepted(row):
        if unrelated_membership(row,query):unrelated[0]+=1;return False
        if not region:return True
        symbol=_field(row,'symbol');name=str(_field(row,'name') or '')
        if symbol is None:return True
        return (market_of(symbol,name,str(_field(row,'market') or '')) in {'',region}
                and exposure_market(name,str(_field(row,'tracking') or '')) in {'',region})

    def visit(value, depth=0, selected=None):
        if depth>14 or budget[0]>4000:
            limited[0]=True
            return
        budget[0]+=1
        if isinstance(value,str):
            text=value.strip()
            embedded=re.findall(r'```(?:json)\s*([\s\S]*?)```',text,re.I)
            if embedded and not text.startswith('```'):
                for block in embedded[:4]:
                    try:decoded=json.loads(block)
                    except (ValueError,RecursionError):continue
                    if isinstance(decoded,(dict,list)):visit(decoded,depth+1,selected)
            if text.startswith('```'):
                text=re.sub(r'^```(?:json)?\s*|\s*```$','',text,flags=re.I)
            if text.startswith(('{','[')):
                try:
                    decoded=json.loads(text)
                    if isinstance(decoded,(dict,list)):
                        visit(decoded,depth+1,selected)
                        return
                except (ValueError,RecursionError):
                    pass
            parsed=markdown_tables(text)
            for table in parsed:
                headers=table['columns']
                # iFinD basic/special fund information uses two key/value pairs
                # per row, including the nominal Markdown header itself.
                known={_key(x) for aliases in FIELDS.values() for x in aliases}
                vertical=(len(headers)%2==0 and _key(headers[0]) in known and _key(headers[1]) not in known
                          and any(_key(r[0]) in known for r in table['rows']))
                if vertical:
                    record={}
                    for line in [headers]+table['rows']:
                        for k,v in zip(line[::2],line[1::2]):
                            if k and v.strip():record[k]=v.strip()
                    # Carry the explicit official fund name from the section title.
                    title=re.search(r'【([^】]+)】',text)
                    if title:record['基金名称']=title.group(1)
                    if accepted(record):
                        visit(record,depth+1,selected)
                        tables.append({**table,'units':['']*len(headers),'totalRows':len(table['rows']),'totalColumns':len(headers),'previewTruncated':False})
                else:visit(table,depth+1,selected)
            if parsed:return
            if text and text not in seen:
                if len(text)>6000:limited[0]=True
                seen.add(text);texts.append(text[:6000])
            return
        if isinstance(value,list):
            if len(value)>100:limited[0]=True
            for item in value[:100]: visit(item,depth+1,selected)
            return
        if not isinstance(value,dict): return
        if isinstance(value.get('selectedSymbols'),list) and 'data' in value:
            visit(value['data'],depth+1,{str(x).casefold() for x in value['selectedSymbols']})
            return
        # Wind EDB returns metadata plus paired date/value observations. The
        # indicator name is not a current security quote; retain its frequency.
        if isinstance(value.get('meta'),dict) and isinstance(value.get('date'),list) and isinstance(value.get('value'),list):
            meta=value['meta']
            label=str(meta.get('name') or meta.get('code') or '经济指标')
            if meta.get('freq'):label+='（'+{'M':'月度','A':'年度','Y':'年度','Q':'季度'}.get(str(meta['freq']),str(meta['freq']))+'）'
            visit({'columns':[{'name':'日期'},{'name':label,'unit':str(meta.get('unit',''))}],
                   'rows':[[d,v] for d,v in zip(value['date'],value['value'])]},depth+1,selected)
            return
        columns=value.get('columns',value.get('columnNames'))
        values=value.get('rows',value.get('items',value.get('data')))
        if isinstance(columns,list) and columns and isinstance(values,list):
            names=[str(c.get('name',c.get('title',c.get('label',c.get('field','字段'))))) if isinstance(c,dict) else str(c) for c in columns[:96]]
            keys=[str(c.get('field',c.get('key',c.get('code',names[i])))) if isinstance(c,dict) else str(c) for i,c in enumerate(columns[:96])]
            def record(item):
                if isinstance(item,dict):return {names[i]:item.get(names[i],item.get(keys[i])) for i in range(len(names))}
                return dict(zip(names,item)) if isinstance(item,list) else {}
            supplied_units=value.get('units',value.get('unit',{}))
            units=[str(c.get('unit','')) if isinstance(c,dict) else '' for c in columns[:96]]
            for i,name in enumerate(names):
                if not units[i]:units[i]=header_parts(name)[1]
                if not units[i] and isinstance(supplied_units,dict):units[i]=str(supplied_units.get(name,''))
                elif not units[i] and isinstance(supplied_units,list) and i<len(supplied_units):units[i]=str(supplied_units[i] or '')
            totals['rows']+=len(values);totals['columns']+=len(columns);totals['tables']+=1
            table_rows=[]
            # Keep a bounded preview, but parse more than the first screen.
            # Rank the bounded source rows before taking a reading preview;
            # vendors may return the entire ETF universe for a theme screener.
            def relevance(item):
                row=record(item)
                return topic_score(str(_field(row,'name') or '')+' '+str(_field(row,'tracking') or ''),query)
            ordered=sorted(values[:5000],key=relevance,reverse=True) if query else values[:5000]
            for item in ordered[:200]:
                row=record(item) if isinstance(item,(dict,list)) else None
                if row is None:continue
                clean={k:None if v=='INVALID' else v for k,v in row.items()}
                if not accepted(clean):continue
                if not selected_match(_field(clean,'symbol') or '',selected):continue
                rows.append(clean)
                table_rows.append([clean.get(k) for k in names])
            if table_rows:
                tables.append({'columns':names,'units':units,'rows':table_rows,'totalRows':len(values),'totalColumns':len(columns),
                               'previewTruncated':len(values)>200 or len(columns)>96})
            return
        envelope='data' in value and any(k in value for k in ('msg','subCode','success','status'))
        if not envelope and (any(_field(value,field) is not None for field in ('symbol','price','title')) or (isinstance(value.get('content'),str) and 'type' not in value)):
            if accepted(value) and selected_match(_field(value,'symbol') or '',selected):rows.append(value)
        if value.get('type')=='text' and isinstance(value.get('text'),str):
            visit(value['text'],depth+1,selected)
            return
        if isinstance(value.get('indicators_params'),dict) and value['indicators_params']:
            definitions.append(value['indicators_params'])
        for key in ('structuredContent','content','data','answer','result','results','items','records','dataList','resultData','queryResult','output','metrics','articles','feed','list','bestMatches','tables','table','rawTable','Global Quote'):
            if key in value and isinstance(value[key],(dict,list,str)):
                visit(value[key],depth+1,selected)
        for key in value:
            if re.fullmatch(r'sub_answer_\d+',key):visit(value[key],depth+1,selected)

    visit(data)
    unique_rows=[];seen_rows=set()
    for row in rows:
        fingerprint=json.dumps(row,ensure_ascii=False,sort_keys=True,default=str)
        if fingerprint not in seen_rows:
            seen_rows.add(fingerprint);unique_rows.append(row)
    quotes, news, products = [], [], []
    for row in unique_rows:
        symbol, price = _field(row,'symbol'),_field(row,'price')
        price_unit=''
        if isinstance(price,str):
            measured=re.fullmatch(r'\s*([+-]?[\d,]+(?:\.\d+)?)\s*(美元|人民币|港元|元|点|USD|CNY|HKD)\s*',price,re.I)
            if measured:price,price_unit=measured.groups()
        price_unit=price_unit or next((header_parts(k)[1] for k in row if _key(k) in {_key(a) for a in FIELDS['price']}),'')
        currency=str(_field(row,'currency') or {'美元':'USD','USD':'USD','人民币':'CNY','CNY':'CNY','港元':'HKD','HKD':'HKD'}.get(price_unit.upper(),''))
        if price is not None:
            try:
                if isinstance(price,bool) or not math.isfinite(float(str(price).replace(',',''))):price=None
            except (TypeError,ValueError):price=None
        # Invalid vendor snapshots must remain in the original tables, not
        # become a current quote with zero prices or a delisted identity.
        quote_name=str(_field(row,'name') or '')
        inactive=bool(re.search(r'退市|已终止|已停止|delisted',quote_name,re.I))
        invalid_zero=price is not None and str(price) in {'0','0.0'} and _field(row,'asOf') is not None and not _date(_field(row,'asOf'))
        if inactive or invalid_zero:price=None
        if str(symbol) in {'0','1','200'} and price is None and _field(row,'name') is None:
            continue  # API status codes are not securities.
        if price is not None:
            date=_date(_field(row,'asOf')) or _field_date(row,'price')
            if row.get('hqTime') and row.get('hqTime') not in date: date+=' '+str(row['hqTime'])
            quotes.append({'symbol':str(symbol or ''),'name':str(_field(row,'name') or symbol or '未命名标的'),
                           'price':price,'changePercent':_field(row,'changePercent'),'asOf':date,
                           'currency':currency,'market':str(_field(row,'market') or row.get('hqMarket','')),
                           'kind':str(_field(row,'kind') or ('基金／ETF' if re.search(r'ETF|基金|fund',str(_field(row,'name') or ''),re.I) else '指数' if re.search(r'指数|index|\.(?:GI|TI|WI|CSI|CNI)$',str(_field(row,'name') or '')+' '+str(symbol),re.I) else '标的')),
                           'priceUnit':price_unit,'pe':_field(row,'pe'),
                           'peDate':_date(row.get('市盈率PE_TTM时间')) or _field_date(row,'pe'),
                           'peBasis':next((header_parts(k)[0] for k in row if _key(k) in {_key(x) for x in FIELDS['pe']}),''),
                           'return1m':_measured(row,'return1m',tables),'ytd':_measured(row,'ytd',tables)})
        title,content=_field(row,'title'),_field(row,'content')
        if title is not None or content is not None:
            news.append({'title':str(title or content)[:300],'summary':str(content or '')[:600],
                         'url':str(_field(row,'url') or ''),'publishedAt':_date(_field(row,'publishedAt')),
                         'docid':str(row.get('docid',''))})
        name=str(_field(row,'name') or symbol or '')
        product_fields=any(_field(row,k) is not None for k in ('tracking','fee','restrictions'))
        is_fund=bool(re.search(r'ETF|QDII|基金|fund',name+' '+str(_field(row,'kind') or ''),re.I)) or any('基金' in k for k in row)
        business=any(re.search(r'主营产品|主营业务|收入构成|产品收入',k) for k in row)
        security=bool(symbol and re.search(r'\.(?:O|N|SH|SZ|HK)$',str(symbol),re.I) and '指数' not in name)
        is_index=bool(re.search(r'指数|\.(?:TI|GI|WI|CSI|CNI)$',name+' '+str(symbol),re.I)) and not is_fund
        if symbol is not None and not is_index and (price is None or product_fields or is_fund or security) and title is None and content is None and (not business or is_fund):
            products.append({'name':name,'symbol':str(symbol),'market':str(_field(row,'market') or ''),
                             'kind':str(_field(row,'kind') or ('基金／ETF' if is_fund else '标的（类型待核实）')),
                             'tracking':str(_field(row,'tracking') or ''),'fee':_measured(row,'fee',tables),
                             'custodyFee':_measured(row,'custodyFee',tables),
                             'liquidity':_measured(row,'liquidity',tables),'currency':currency,
                             'restrictions':str(_field(row,'restrictions') or ''),'asOf':_date(_field(row,'asOf')) or _field_date(row,'price'),
                             'price':price,'nav':_field(row,'nav'),'navDate':_date(_field(row,'navDate')) or _field_date(row,'nav'),'premium':_measured(row,'premium',tables),
                             'sizeDate':_field_date(row,'size'),'liquidityDate':_field_date(row,'liquidity'),
                             'size':_measured(row,'size',tables),'ytd':_measured(row,'ytd',tables),'return1m':_measured(row,'return1m',tables)})
    indicators=_gold_indicators(tables)
    quotes.extend(item for item in indicators if not item['referenceOnly'])
    merged={}
    for product in products:
        key=product['symbol'].casefold()
        if key not in merged:merged[key]=dict(product)
        else:
            for field,value in product.items():
                if value is not None and value!='' and (field not in {'name','kind'} or not merged[key].get(field)):
                    merged[key][field]=value
    products=list(merged.values())
    if query:
        region=requested_market(query)
        if region:products=[p for p in products if market_of(p['symbol'],p['name'],p['market']) in {'',region}
                            and exposure_market(p['name'],p['tracking']) in {'',region}]
        ranked=sorted(products,key=lambda p:topic_score(p['name']+' '+p['tracking'],query),reverse=True)
        products=[p for p in ranked if topic_score(p['name']+' '+p['tracking'],query)>0] if any(topic_score(p['name']+' '+p['tracking'],query) for p in ranked) else ranked
    return {'quotes':quotes[:80],'indicators':indicators,'news':news[:32],'products':products[:80],'tables':tables[:16],'texts':texts[:16],
            'unrelatedRows':unrelated[0],
            'definitions':definitions[:16],
            'totals':totals,'previewTruncated':limited[0] or len(quotes)>80 or len(products)>80 or len(news)>32 or len(tables)>16 or any(t.get('previewTruncated') for t in tables)}


def evidence_summary(normalized,max_chars=12000):
    lines=[];sections=[]
    if normalized.get('definitions'):
        sections.append(['来源指标口径：'+json.dumps(d,ensure_ascii=False) for d in normalized['definitions']])
    for quote in normalized['quotes'][:12]:
        fields=[quote['name']+'（'+quote['symbol']+'）', '价格：'+str(quote['price'])+' '+(quote['currency'] or '币种未提供')+('/'+quote['unit'] if quote.get('unit') else '')]
        if quote['changePercent'] is not None: fields.append('涨跌幅(%)：'+str(quote['changePercent']).rstrip('%'))
        if quote.get('pe') is not None:fields.append((quote.get('peBasis') or '市盈率')+'：'+str(quote['pe'])+'；估值日期：'+(quote.get('peDate') or '未提供'))
        if quote.get('return1m'):fields.append('近1月收益：'+quote['return1m'])
        if quote.get('ytd'):fields.append('年初至今收益：'+quote['ytd'])
        fields.append('报价时间：'+(quote['asOf'] or '未提供'))
        if quote.get('basis'):fields.append('口径：'+quote['basis'])
        lines.append('；'.join(fields))
    for item in normalized.get('indicators',[]):
        if item['referenceOnly']:
            lines.append('参考指标：'+item['name']+'；数值：'+str(item['price'])+' '+item['currency']+'/'+item['unit']+'；日期：'+item['asOf']+'；'+item['basis'])
    if lines:sections.append(lines)
    lines=[]
    # Interleave table previews: a long first response must not crowd out the
    # later performance/fee/valuation specialist responses.
    for table in normalized['tables'][:12]:
        if table.get('indicatorTable'):continue
        # Preserve period returns, valuation, units and dates for synthesis as
        # well as the convenient quote columns; never truncate the JSON mid-row.
        headers=[name+(' ('+unit+')' if unit else '') for name,unit in zip(table['columns'],table['units'])]
        def priority(name):
            if _key(name) in {_key(x) for field in ('name','symbol') for x in FIELDS[field]}:return 0
            if re.search(r'市盈率|PE|市净率|PB|费率|规模|收益|涨跌|净值|溢价|最新|收盘',name,re.I) and not re.search(r'时间|日期',name):return 1
            if _key(name) in {_key(x) for field in ('asOf','currency','navDate') for x in FIELDS[field]}:return 2
            return 3
        indices=sorted(range(len(headers)),key=lambda i:priority(table['columns'][i]))[:20]
        block=[]
        for row in table['rows'][:4]:
            inactive=any(re.search(r'退市|已终止|已停止|delisted',str(v),re.I) for v in row)
            block.append(('历史或退市资料，不作当前行情：' if inactive else '数据字段：')+'；'.join(headers[i]+'='+str(row[i])[:120] for i in indices if row[i] is not None))
        lines.append('\n'.join(block))
    if lines:sections.append(lines)
    lines=[]
    for i,item in enumerate(normalized['news'][:8],1):
        text=str(i)+'. '+item['title']
        if item['summary'] and item['summary']!=item['title']:text+='\n'+item['summary'][:350]
        if item['publishedAt']:text+='\n发布时间：'+item['publishedAt']
        if item['url']:text+='\n'+item['url']
        elif item['docid']:text+='\n来源编号：'+item['docid']
        lines.append(text)
    if lines:sections.append(lines)
    lines=[]
    for item in normalized['products'][:10]:
        lines.append('产品候选：'+item['name']+'；代码：'+item['symbol']+'；类型：'+item.get('kind','')+'；市场：'+item['market']+
                     '；跟踪方向：'+(item.get('tracking') or '未提供')+'；费率：'+(item.get('fee') or '未提供')+
                     '；托管费率：'+(item.get('custodyFee') or '未提供')+
                     '；币种：'+(item.get('currency') or '未提供')+'；流动性：'+(item.get('liquidity') or '未提供')+
                     '；购买限制：'+(item.get('restrictions') or '待核实')+'；资料日期：'+(item.get('asOf') or '未提供')+
                     '；价格：'+str(item.get('price') if item.get('price') is not None else '未提供')+
                     '；净值：'+str(item.get('nav') if item.get('nav') is not None else '未提供')+
                     '；净值日期：'+(item.get('navDate') or '未提供')+'；规模日期：'+(item.get('sizeDate') or '未提供')+
                     '；规模：'+(item.get('size') or '未提供')+'；近1月：'+(item.get('return1m') or '未提供')+
                     '；年初至今：'+(item.get('ytd') or '未提供')+'；折溢价率：'+(item.get('premium') or '未提供'))
    if lines:sections.append(lines)
    if not sections:sections=[normalized['texts'][:3]]
    share=max(100,(max_chars-len(sections)*2)//max(1,len(sections)))
    def excerpt(items,budget):
        if not items:return ''
        each=max(60,(budget-len(items))//len(items))
        return '\n'.join(item if len(item)<=each else item[:each]+'…' for item in items)[:budget]
    return '\n\n'.join(excerpt(section,share) for section in sections)[:max_chars]
