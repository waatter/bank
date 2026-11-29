"""Bounded, user-scoped single-flight reuse within one research turn only."""
import json
import threading
from concurrent.futures import Future


class TurnMarketRequests:
    def __init__(self,integrations,user_id):
        self.integrations=integrations;self.user_id=user_id
        self.lock=threading.Lock();self.pending={};self.sizes={}

    def __call__(self,source,purpose,query):
        key=(source,purpose,query)
        with self.lock:
            future=self.pending.get(key)
            owner=future is None
            if owner:future=Future();self.pending[key]=future
        if owner:
            try:
                value=self.integrations.market_request(self.user_id,source,purpose,query)
                size=len(json.dumps(value,ensure_ascii=False).encode('utf-8'))
                with self.lock:
                    self.sizes[key]=size
                    while self.sizes and (sum(self.sizes.values())>8*1024*1024 or len(self.sizes)>64):
                        oldest=next(iter(self.sizes));self.sizes.pop(oldest);self.pending.pop(oldest,None)
                future.set_result(value)
            except Exception as error:future.set_exception(error)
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
