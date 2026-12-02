"""Per-question discovery reuse and bounded read concurrency; no price cache."""
import copy
import hashlib
import json
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import ContextVar, copy_context

from .service import BankError

CURRENT_MARKET_RUNTIME=ContextVar('tropos_market_runtime',default=None)


class MarketTurnRuntime:
    def __init__(self):
        self.lock=threading.Lock();self.network=threading.BoundedSemaphore(3)
        self.discovery={};self.sequence=0
        self.counts={'discoveryRequests':0,'discoveryReuses':0,'toolRequests':0}

    def request(self,transport,url,headers,payload,expected):
        method=payload.get('method')
        reusable=method in {'initialize','notifications/initialized','tools/list'}
        # Scope includes transport, endpoint, protocol, session and credentials.
        # Only the digest is retained; the runtime itself belongs to one turn.
        key=hashlib.sha256(json.dumps([id(transport),url,method,headers,payload.get('params')],sort_keys=True,default=str).encode()).hexdigest() if reusable else None
        future=None;owner=True
        with self.lock:
            if reusable:
                future=self.discovery.get(key)
                owner=future is None
                if not owner:self.counts['discoveryReuses']+=1
                elif len(self.discovery)<64:future=Future();self.discovery[key]=future
        if owner:
            try:
                with self.lock:
                    self.sequence+=1;wire_id=self.sequence if expected is not None else None
                    if reusable:self.counts['discoveryRequests']+=1
                    elif method=='tools/call':self.counts['toolRequests']+=1
                outgoing=copy.deepcopy(payload)
                if expected is not None:outgoing['id']=wire_id
                with self.network:message,session=transport(url,headers,outgoing,wire_id)
                if expected is not None and (not isinstance(message,dict) or message.get('id')!=wire_id):
                    raise BankError(502,'MCP_RESPONSE_INVALID','MCP 查询回执编号不匹配。')
                value=(message,session)
                if future:future.set_result(value)
                if headers.get('Mcp-Session-Id') and session and headers['Mcp-Session-Id']!=session:
                    with self.lock:self.discovery.clear()
            except Exception as error:
                if future:future.set_exception(error)
                raise
        else:value=future.result()
        message,session=copy.deepcopy(value) if reusable else value
        if expected is not None:message={**message,'id':expected}
        return message,session

    def independent(self,operations):
        # Each worker needs its own context object, but shares this turn's
        # semaphore, so nested read calls never multiply network concurrency.
        if not operations:return []
        with ThreadPoolExecutor(max_workers=min(3,len(operations))) as pool:
            futures=[pool.submit(copy_context().run,operation) for operation in operations]
            return [future.result() for future in futures]

    def stats(self):
        with self.lock:return dict(self.counts)


def scoped_transport(transport):
    runtime=CURRENT_MARKET_RUNTIME.get()
    if runtime is None:return transport
    return lambda url,headers,payload,expected:runtime.request(transport,url,headers,payload,expected)
