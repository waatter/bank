"""Bounded, user-scoped single-flight reuse within one research turn only."""
import json
import threading
from concurrent.futures import Future
from .market_runtime import CURRENT_MARKET_RUNTIME, MarketTurnRuntime


class TurnMarketRequests:
    def __init__(self,integrations,user_id):
        self.integrations=integrations;self.user_id=user_id
        self.lock=threading.Lock();self.pending={};self.sizes={}
        self.runtime=MarketTurnRuntime()

    def __call__(self,source,purpose,query):
        key=(source,purpose,query)
        with self.lock:
            future=self.pending.get(key)
            owner=future is None
            if owner:future=Future();self.pending[key]=future
        if owner:
            context_token=CURRENT_MARKET_RUNTIME.set(self.runtime)
            try:
                value=self.integrations.market_request(self.user_id,source,purpose,query)
                size=len(json.dumps(value,ensure_ascii=False).encode('utf-8'))
                with self.lock:
                    self.sizes[key]=size
                    while self.sizes and (sum(self.sizes.values())>8*1024*1024 or len(self.sizes)>64):
                        oldest=next(iter(self.sizes));self.sizes.pop(oldest);self.pending.pop(oldest,None)
                future.set_result(value)
            except Exception as error:future.set_exception(error)
            finally:CURRENT_MARKET_RUNTIME.reset(context_token)
        return future.result()


def missing_product_fields(candidates,question):
    import re
    if re.search(r'只(?:查|要|看).{0,8}(?:名称|代码)|仅.{0,5}(?:名称|代码)',question):return []
    fields=[]
    for p in candidates:
        if p.get('price') is None and p.get('nav') is None:fields.extend(['最新价','单位净值','净值日期'])
        if not p.get('fee'):fields.append('费率')
        if not p.get('size') and not p.get('liquidity'):fields.extend(['规模','成交额'])
        if not p.get('currency'):fields.append('币种')
        if re.search(r'近.{0,3}月|一个月',question) and p.get('return1m') in (None,''):fields.append('近1月收益')
        if re.search(r'年初|今年|年内',question) and p.get('ytd') in (None,''):fields.append('年初至今收益')
        if re.search(r'溢价',question) and p.get('premium') in (None,''):fields.append('折溢价率及对应日期')
    return list(dict.fromkeys(fields))


def quote_fields_complete(normalized,question):
    """Stop duplicate specialist reads only when the requested core fields exist."""
    import re
    if re.search(r'历史|K线|区间|走势|营收|利润|毛利|资本开支|回撤|技术指标|持仓|成分|市净率|市销率|ROE|ROIC',question,re.I):return False
    quotes=normalized.get('quotes',[])
    if not quotes:return False
    for row in quotes:
        try:
            if float(row['price'])<=0 or not row.get('asOf'):return False
        except (KeyError,ValueError,TypeError):return False
        if re.search(r'涨跌',question) and row.get('changePercent') is None:return False
        if re.search(r'市盈率|估值|\bPE\b',question,re.I) and row.get('pe') in (None,'',0,'0'):return False
        if '币种' in question and not row.get('currency'):return False
        if re.search(r'近1月|近一个月',question) and row.get('return1m') in (None,''):return False
        if re.search(r'年初至今',question) and row.get('ytd') in (None,''):return False
    return True


def information_coverage(entries,candidates,tasks):
    """Describe samples actually obtained; absence is distinct from no request."""
    import re
    quotes={}
    for entry in entries:
        for row in entry.get('normalized',{}).get('quotes',[]):
            code=row.get('symbol') or row.get('name')
            if code:
                merged=quotes.setdefault(code,{})
                merged.update({k:v for k,v in row.items() if v is not None and v!=''})
    quotes=list(quotes.values())
    query=' '.join(t['query'] for t in tasks)
    purposes={t['purpose'] for t in tasks}
    result=[]
    def add(label,rows,check,requested):
        count=sum(bool(check(row)) for row in rows);total=len(rows)
        status=('已取得' if count and count==total else '部分取得' if count else '未取得' if requested else '未查询')
        result.append({'label':label,'status':status,'detail':f'{count}/{total} 个已识别样本有此资料' if total else '本轮没有可用样本' if requested else '本轮未安排专项查询'})
    add('数值行情',quotes,lambda p:p.get('price') is not None,'quotes' in purposes)
    add('估值 PE',quotes,lambda p:p.get('pe') not in (None,'',0,'0'),bool(re.search(r'市盈率|\bPE\b',query,re.I)))
    add('区间收益',quotes+candidates,lambda p:p.get('return1m') not in (None,'') or p.get('ytd') not in (None,''),'收益' in query)
    add('产品候选',candidates,lambda p:p.get('symbol') and p.get('name'),'products' in purposes)
    add('产品费率',candidates,lambda p:p.get('fee'),bool(re.search(r'费率|费用',query)))
    add('规模或成交',candidates,lambda p:p.get('size') or p.get('liquidity'),bool(re.search(r'规模|成交|流动性',query)))
    news=[n for e in entries for n in e.get('normalized',{}).get('news',[])]
    add('新闻资讯',news,lambda p:p.get('title') or p.get('summary'),'news' in purposes)
    return result


def narrow_result_query(query,purpose):
    """Shrink rows after an oversize reply; retain entity, dates and filters."""
    import re
    caps=re.findall(r'最多\s*(\d+)\s*(?:条|只|个)',query)
    if caps and all(int(cap)<=1 for cap in caps):return None
    short=re.sub(r'最多\s*(\d+)\s*(?:条|只|个)(?:标的|证券|记录)?',
                 lambda m:'最多'+str(min(3,max(1,int(m[1])-1)))+'条',query)
    if short==query:
        short=re.sub(r'。?(?:分别标明真实名称、代码、日期和币种，不假定有同名指数。|线索任一相关即可，不作为同时满足的筛选条件。)','',query)
        if len(short)<=179:short+='；仅返回前3条匹配记录和请求字段'
    return short if short!=query and len(short)<=200 else None
