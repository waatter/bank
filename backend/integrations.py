"""Read-only market MCP adapters and explicit external authorization handoffs.

Provider credentials stay in process memory or an operator-owned local file.
No remote tool can call the synthetic banking execution gateway.
"""
from __future__ import annotations

import copy
import http.client
import ipaddress
import json
import re
import secrets
import socket
import ssl
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

from .service import BankError
from .provider_routes import IFIND_URLS

LIMIT = 1024 * 1024
ANALYTICAL_RESPONSE_LIMIT = 4 * LIMIT
VERSIONS = {'2025-03-26', '2025-06-18', '2025-11-25', '2026-07-28'}
PURPOSES = {'news': '财经新闻', 'quotes': '市场行情', 'products': '产品资料'}
WRITE_TOOL = re.compile(r'(?:^|[_:/.-])(?:execute|trade|transfer|payment|pay|buy|sell|order|submit|create|delete|cancel|withdraw|redeem)(?:$|[_:/.-])|转账|支付|下单|交易执行|申购|赎回|撤单',re.I)
TERMINAL_BINDINGS = {
    'wind': {
        'news': {'url':'https://mcp.wind.com.cn/vserver_financial_docs/mcp/', 'tool':'get_financial_news', 'queryKey':'query', 'arguments':{'top_k':3}},
        'quotes': {'url':'https://mcp.wind.com.cn/vserver_analytics_data/mcp/', 'tool':'get_financial_data', 'queryKey':'question', 'arguments':{}},
        'products': {'url':'https://mcp.wind.com.cn/vserver_analytics_data/mcp/', 'tool':'get_financial_data', 'queryKey':'question', 'arguments':{}},
    },
    'eastmoney': {
        'news': {'url':'https://mxapi.eastmoney.com/mxds/mcp', 'tool':'mx_finance_search_news', 'queryKey':'query', 'arguments':{}},
        'quotes': {'url':'https://mxapi.eastmoney.com/mxds/mcp', 'tool':'mx_us_finance_data', 'queryKey':'query', 'arguments':{}},
        'products': {'url':'https://mxapi.eastmoney.com/mxds/mcp', 'tool':'mx_us_finance_data', 'queryKey':'query', 'arguments':{}},
    },
}
API_PRESETS = {
    'ifind': {'authMode':'header','keyName':'Authorization','api':{
        kind:{'url':IFIND_URLS['finance'],'queryKey':'query','arguments':{}} for kind in PURPOSES}},
    'sina': {'authMode': 'header', 'keyName': 'X-Auth-Token', 'api': {
        kind: {'url': 'https://mcp.finance.sina.com.cn/mcp-http', 'queryKey': 'query', 'arguments': {}}
        for kind in PURPOSES}},
    'alphavantage': {'authMode': 'query', 'keyName': 'apikey', 'api': {
        'news': {'url': 'https://www.alphavantage.co/query', 'queryKey': 'tickers',
                 'arguments': {'function': 'NEWS_SENTIMENT', 'sort': 'LATEST', 'limit': 10}},
        'quotes': {'url': 'https://www.alphavantage.co/query', 'queryKey': 'symbol',
                   'arguments': {'function': 'GLOBAL_QUOTE'}},
        'products': {'url': 'https://www.alphavantage.co/query', 'queryKey': 'keywords',
                     'arguments': {'function': 'SYMBOL_SEARCH'}}}},
    'newsapi': {'authMode': 'header', 'keyName': 'X-Api-Key', 'api': {
        'news': {'url': 'https://newsapi.org/v2/everything', 'queryKey': 'q',
                 'arguments': {'sortBy': 'publishedAt', 'pageSize': 10}}}}
}
API_PRESETS.update({provider:{'authMode':'header' if provider=='eastmoney' else 'bearer',
                    'keyName':'em_api_key' if provider=='eastmoney' else 'Authorization', 'api':bindings}
                    for provider, bindings in TERMINAL_BINDINGS.items()})
API_PROVIDER_NAMES = {'sina': '新浪财经智研', 'wind':'万得 Wind', 'eastmoney':'东方财富妙想', 'ifind':'同花顺 iFinD', 'alphavantage': 'Alpha Vantage', 'newsapi': 'NewsAPI', 'custom': '自定义财经接口'}


def fail(message, code='INTEGRATION_INVALID', status=400):
    raise BankError(status, code, message)


def check_mcp_result(result):
    value=result.get('structuredContent',{})
    failed=result.get('isError') or (isinstance(value,dict) and (value.get('error') or value.get('errors') or value.get('success') is False))
    if not failed:return
    detail=json.dumps(result,ensure_ascii=False)[:4000]
    if re.search(r'quota|rate.?limit|too many|额度|限流|频率|次数.{0,6}(?:限|超)',detail,re.I):
        fail('财经接口额度或频率已达限制。','MCP_RATE_LIMITED',429)
    if re.search(r'unauthori|forbidden|permission|access.denied|鉴权|未授权|无权限|权限不足|密钥无效',detail,re.I):
        fail('财经接口未授权，请核对密钥及模块权限。','MCP_ACCESS_DENIED',502)
    if re.search(r'response.{0,30}too.large|context.{0,30}(?:length|limit|exceed)|返回.{0,12}(?:过大|超限)|数据量.{0,8}(?:过大|超限)',detail,re.I):
        fail('财经接口返回范围过大，需要缩小结果数量。','MCP_RESPONSE_TOO_LARGE',502)
    fail('财经接口未完成查询，请核对参数和模块状态。','MCP_QUERY_FAILED',502)


def https_url(value):
    if not isinstance(value, str) or len(value) > 2048 or any(c.isspace() for c in value):
        fail('请填写完整的 HTTPS 地址。')
    try:
        parsed = urllib.parse.urlsplit(value)
        port = parsed.port
    except ValueError:
        fail('地址格式无效。')
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
        fail('外部服务必须使用 HTTPS，且不能在地址中包含用户名、密码或片段。')
    if port not in (None, 443) and not (port == 8643 and parsed.hostname == 'api-mcp.51ifind.com'):
        fail('外部服务仅支持 HTTPS 443 端口。')
    return parsed


class _PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, hostname, address, port=443):
        super().__init__(hostname, port=port, timeout=12, context=ssl.create_default_context())
        self.address = address

    def connect(self):
        raw = socket.create_connection((self.address, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except Exception:
            raw.close()
            raise


def _public_connection(url):
    parsed = https_url(url)
    # Resolve once and connect to the validated address, retaining hostname TLS checks.
    port = parsed.port or 443
    addresses = list(dict.fromkeys(x[4][0] for x in socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)))
    if not addresses or any(not ipaddress.ip_address(x).is_global for x in addresses):
        fail('数据源地址必须解析到公网地址；不允许访问内网或本机。')
    connection = _PinnedHTTPS(parsed.hostname, addresses[0], port) if port != 443 else _PinnedHTTPS(parsed.hostname, addresses[0])
    path = urllib.parse.urlunsplit(('', '', parsed.path or '/', parsed.query, ''))
    return connection, path


def _post(url, headers, payload, expected_id):
    connection, path = _public_connection(url)
    try:
        connection.request('POST', path, json.dumps(payload).encode(), headers)
        # Terminal data calculations can outlast the short connect/handshake
        # timeout. Extend only this audited official read call, retaining DNS
        # pinning, hostname TLS checks and the response-size limit.
        from .provider_routes import WIND_URLS, EASTMONEY_URL
        analytical=(url in set(WIND_URLS.values())|set(IFIND_URLS.values())|{EASTMONEY_URL} and payload.get('method')=='tools/call')
        response_limit=ANALYTICAL_RESPONSE_LIMIT if analytical else LIMIT
        if analytical and connection.sock:connection.sock.settimeout(120)
        reply = connection.getresponse()
        session = reply.getheader('Mcp-Session-Id')
        if session and (len(session) > 256 or not all(33 <= ord(c) <= 126 for c in session)):
            fail('MCP 返回了无效的会话标识。', 'MCP_RESPONSE_INVALID', 502)
        if reply.status in (401,403):
            fail('财经服务拒绝访问，请核对密钥及当前模块权限。','MCP_ACCESS_DENIED',502)
        if reply.status==429:
            fail('财经服务查询额度或频率已达限制，请稍后重试。','MCP_RATE_LIMITED',429)
        if reply.status not in (200, 202):
            fail('MCP 服务暂不可用，请检查地址、访问令牌或服务权限。', 'MCP_UNAVAILABLE', 502)
        if expected_id is None and reply.status == 202:
            return {}, session
        if 'text/event-stream' in (reply.getheader('Content-Type') or ''):
            size, lines, deadline = 0, [], time.monotonic() + (180 if analytical else 25)
            while True:
                if time.monotonic() > deadline:
                    fail('MCP 数据流超时，请稍后重试。', 'MCP_UNAVAILABLE', 502)
                line = reply.readline(response_limit + 1)
                size += len(line)
                if size > response_limit:
                    fail('MCP 返回内容超出本次接收范围，将缩小结果数量。', 'MCP_RESPONSE_TOO_LARGE', 502)
                if not line:
                    break
                line = line.decode('utf-8').rstrip('\r\n')
                if line.startswith('data:'):
                    lines.append(line[5:].lstrip())
                elif not line and lines:
                    message = json.loads('\n'.join(lines)); lines = []
                    if isinstance(message, dict) and message.get('id') == expected_id:
                        return message, session
            fail('MCP 数据流未返回查询结果。', 'MCP_RESPONSE_INVALID', 502)
        raw = reply.read(response_limit + 1)
        if len(raw) > response_limit:
            fail('MCP 返回内容超出本次接收范围，将缩小结果数量。', 'MCP_RESPONSE_TOO_LARGE', 502)
        return json.loads(raw) if raw else {}, session
    finally:
        connection.close()


def _api_get(url, headers):
    return _api_json(url, headers)


def _api_post(url, headers, payload):
    return _api_json(url, headers, payload)


def _api_json(url, headers, payload=None):
    connection, path = _public_connection(url)
    try:
        if payload is None:
            connection.request('GET', path, headers=headers)
        else:
            connection.request('POST', path, json.dumps(payload).encode('utf-8'), {**headers, 'Content-Type':'application/json'})
        reply = connection.getresponse()
        if reply.status in (401, 403):
            fail('API Key 无效或没有此接口权限，请检查服务商配置。', 'API_ACCESS_DENIED', 502)
        if reply.status == 429:
            fail('数据服务查询次数已达限额，请稍后再试。', 'API_RATE_LIMITED', 429)
        if reply.status != 200:
            fail('数据接口暂不可用，请检查接口地址和参数。', 'API_UNAVAILABLE', 502)
        raw = reply.read(LIMIT + 1)
        if len(raw) > LIMIT:
            fail('API 返回内容过大。', 'API_RESPONSE_INVALID', 502)
        value = json.loads(raw)
        if not isinstance(value, (dict, list)):
            fail('API 需要返回 JSON 对象或数组。', 'API_RESPONSE_INVALID', 502)
        return value
    finally:
        connection.close()


def _redact(value, secret):
    if isinstance(value, str):
        for token in {secret, urllib.parse.quote(secret, safe=''), urllib.parse.quote_plus(secret)}:
            if token:
                value = value.replace(token, '[密钥已隐藏]')
        return value
    if isinstance(value, list):
        return [_redact(v, secret) for v in value]
    if isinstance(value, dict):
        return {_redact(k, secret): _redact(v, secret) for k, v in value.items()}
    return value


class MarketAPI:
    """Read-only REST JSON queries with server-side API Key authentication."""
    def __init__(self, config, transport=None, post_transport=None):
        self.config = config
        self.transport = transport or _api_get
        self.post_transport = post_transport or _api_post

    def query(self, binding, query):
        secret = self.config.get('apiKey', '')
        if not secret:
            fail('请先为这个数据源配置 API Key。', 'API_KEY_REQUIRED', 409)
        parsed = https_url(binding['url'])
        params = dict(urllib.parse.parse_qsl(parsed.query))
        params.update(binding.get('arguments', {}))
        if binding.get('queryKey'):
            if self.config.get('provider') == 'alphavantage' and binding['queryKey'] in {'tickers', 'symbol'}:
                if query.strip():
                    params[binding['queryKey']] = query.strip().upper()
            else:
                params[binding['queryKey']] = query
        headers = {'Accept': 'application/json'}
        mode, name = self.config.get('authMode', 'bearer'), self.config.get('keyName', 'X-Api-Key')
        if mode == 'bearer':
            headers['Authorization'] = 'Bearer ' + secret
        elif mode == 'header':
            headers[name] = secret
        elif mode == 'query':
            params[name] = secret
        else:
            fail('不支持此 API Key 认证方式。')
        url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(params), ''))
        if len(url) > 16000:
            fail('API 查询参数过长。')
        if binding.get('method', 'GET') == 'POST':
            # Authentication query parameters remain in the URL; query inputs
            # are JSON for providers whose read API requires POST.
            url_params = dict(urllib.parse.parse_qsl(parsed.query))
            if mode == 'query':
                url_params[name] = secret
                params.pop(name, None)
            url = urllib.parse.urlunsplit((parsed.scheme,parsed.netloc,parsed.path,urllib.parse.urlencode(url_params),''))
            payload = {k:v for k,v in params.items() if k not in dict(urllib.parse.parse_qsl(parsed.query))}
            raw = self.post_transport(url, headers, payload)
        else:
            raw = self.transport(url, headers)
        if not isinstance(raw, (dict, list)):
            fail('API 返回数据格式无效。', 'API_RESPONSE_INVALID', 502)
        if isinstance(raw, dict) and (raw.get('error') or raw.get('errors') or raw.get('status') == 'error' or raw.get('success') is False):
            fail('数据服务返回查询错误，请检查权限、关键词及接口参数。', 'API_QUERY_FAILED', 502)
        if self.config.get('provider') == 'alphavantage' and isinstance(raw, dict) and any(raw.get(k) for k in ('Note', 'Information', 'Error Message')):
            fail('数据商未返回查询结果，请核对股票代码、账号权限与查询额度。', 'API_PROVIDER_NOTICE', 502)
        raw = _redact(raw, secret)
        articles = (raw.get('articles') or raw.get('feed')) if isinstance(raw, dict) else None
        content = []
        if isinstance(articles, list):
            for article in articles[:20]:
                if isinstance(article, dict) and article.get('title'):
                    text = '\n'.join(str(article[k]) for k in ('title', 'publishedAt', 'time_published', 'description', 'summary', 'url') if article.get(k))
                    content.append({'type': 'text', 'text': text})
        return {'content': content, 'structuredContent': raw}


class MarketMCP:
    """A bounded Streamable HTTP client; only configured read-only tools are exposed."""
    def __init__(self, config, transport=None):
        self.config = config
        from .market_runtime import scoped_transport
        self.transport = scoped_transport(transport or _post)
        self.session = None
        self.version = config.get('protocolVersion', '2025-11-25')
        self.counter = 0
        self.request_lock=threading.Lock()

    def rpc(self, method, params=None, notify=False):
        with self.request_lock:
            self.counter += 1
            request_id=self.counter
        headers = {'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream',
                   'MCP-Protocol-Version': self.version}
        if self.config.get('token'):
            if self.config.get('provider') == 'sina':
                if self.config['url'] != 'https://mcp.finance.sina.com.cn/mcp-http':
                    fail('新浪密钥只能发送给官方服务地址。')
                headers['X-Auth-Token'] = self.config['token']
            else:
                if self.config.get('authMode') == 'header':
                    headers[self.config.get('keyName', 'X-Api-Key')] = self.config['token']
                else:
                    headers['Authorization'] = 'Bearer ' + self.config['token']
        if self.session:
            headers['Mcp-Session-Id'] = self.session
        payload = {'jsonrpc': '2.0', 'method': method}
        params = dict(params or {})
        if self.version == '2026-07-28':
            headers['Mcp-Method'] = method
            if params.get('name'):
                headers['Mcp-Name'] = params['name']
            params['_meta'] = {'io.modelcontextprotocol/protocolVersion': self.version,
                               'io.modelcontextprotocol/clientInfo': {'name': 'tropos-market', 'version': '1.0'},
                               'io.modelcontextprotocol/clientCapabilities': {}}
        payload['params'] = params
        if not notify:
            payload['id'] = request_id
        message, session = self.transport(self.config['url'], headers, payload, payload.get('id'))
        if session:
            self.session = session
        if notify:
            return {}
        if isinstance(message,dict) and message.get('id')==request_id and message.get('error'):
            check_mcp_result({'isError':True,'content':[{'type':'text','text':json.dumps(message['error'],ensure_ascii=False)}]})
        if not isinstance(message, dict) or message.get('id') != request_id or message.get('error') or not isinstance(message.get('result'), dict):
            fail('MCP 未返回有效查询结果，请核对工具配置。', 'MCP_RESPONSE_INVALID', 502)
        return message['result']

    def start(self):
        if self.version == '2026-07-28':
            return
        result = self.rpc('initialize', {'protocolVersion': self.version, 'capabilities': {},
                                        'clientInfo': {'name': 'tropos-market', 'version': '1.0'}})
        if result.get('protocolVersion') not in VERSIONS - {'2026-07-28'}:
            fail('MCP 协议版本不兼容。', 'MCP_PROTOCOL_UNSUPPORTED', 502)
        self.version = result['protocolVersion']
        self.rpc('notifications/initialized', notify=True)

    def tools(self, audited=()):
        self.start()
        result, tools, cursor = {}, [], None
        for _ in range(5):
            result = self.rpc('tools/list', {'cursor': cursor} if cursor else {})
            batch = result.get('tools')
            if not isinstance(batch, list):
                fail('MCP 工具列表无效。', 'MCP_RESPONSE_INVALID', 502)
            tools.extend(t for t in batch if isinstance(t, dict) and isinstance(t.get('name'), str)
                         and not WRITE_TOOL.search(t['name'])
                         and (t['name'] in audited or
                              (isinstance(t.get('annotations'), dict)
                               and t['annotations'].get('readOnlyHint') is True
                               and t['annotations'].get('destructiveHint') is not True)))
            cursor = result.get('nextCursor')
            if not cursor:
                return tools
        fail('MCP 工具列表分页过多，请缩小服务范围。', 'MCP_RESPONSE_INVALID', 502)

    def query(self, binding, query):
        tools = self.tools()
        if not binding.get('name'):
            from .provider_routes import question_arguments
            purpose=binding['_purpose']
            terms={'news':r'news|新闻|资讯|公告|research|研报',
                   'products':r'fund|基金|ETF|search|筛选|产品|基本资料',
                   'quotes':r'quote|price|行情|价格|finance|financial|data|数据|index|指数'}[purpose]
            candidates=[(t,question_arguments(t,query)) for t in tools]
            candidates=[(t,a) for t,a in candidates if a is not None and re.search(terms,t['name']+' '+t.get('description',''),re.I)]
            # Prefer asset-appropriate tools rather than whichever tool was
            # configured first. Only declared read operations may participate.
            from .provider_routes import asset_type
            asset=asset_type(query)
            asset_terms={'fund':r'fund|基金|ETF','stock':r'stock|股票','index':r'index|指数',
                         'bond':r'bond|债券','economic':r'macro|economic|宏观|EDB'}[asset]
            candidates.sort(key=lambda item:len(re.findall(asset_terms,item[0]['name']+' '+item[0].get('description',''),re.I)),reverse=True)
            if not candidates:fail('未发现能自动接收此类问题的只读工具；可在高级设置补充工具参数。','MCP_TOOL_UNAVAILABLE',409)
            results=[];outcomes=[]
            for tool,arguments in candidates[:2]:
                response=self.rpc('tools/call',{'name':tool['name'],'arguments':arguments})
                check_mcp_result(response)
                if not response.get('isError'):results.append(response)
                outcomes.append({'tool':tool['name'],'status':'returned' if not response.get('isError') else 'error'})
            if not results:fail('只读工具未完成查询，请检查该模块权限及参数。','MCP_QUERY_FAILED',502)
            return {'structuredContent':{'results':results},'toolOutcomes':outcomes}
        tool = next((t for t in tools if t['name'] == binding['name']), None)
        if not tool:
            fail('找不到配置的只读工具；服务需声明 readOnlyHint=true。', 'MCP_TOOL_UNAVAILABLE', 409)
        schema = tool.get('inputSchema', {})
        if not isinstance(schema, dict) or not isinstance(schema.get('required', []), list):
            fail('MCP 工具输入结构无效。', 'MCP_RESPONSE_INVALID', 502)
        arguments = dict(binding.get('arguments', {}))
        if binding.get('queryKey'):
            arguments[binding['queryKey']] = query
        missing = set(schema.get('required', [])) - set(arguments)
        if missing:
            fail('该工具还需要参数：' + '、'.join(sorted(missing)) + '。请在高级参数里补充。')
        result = self.rpc('tools/call', {'name': binding['name'], 'arguments': arguments})
        check_mcp_result(result)
        return result


class TerminalMarket:
    """Discover contracts and route to audited specialist read tools."""
    def __init__(self, config, transport=None):
        self.config, self.transport = config, transport

    def query(self, binding, query):
        from .provider_routes import (wind_route, eastmoney_route, WIND_TO_DOMAIN,
                                      WIND_URLS, EASTMONEY_URL, EASTMONEY_READS,
                                      question_arguments, asset_type, identities)
        from .market_evidence import normalize_market_data
        from .market_recovery import recovery_queries, has_requested_data, resolved_quote_query
        from .market_requests import narrow_result_query, quote_fields_complete
        wind=self.config['provider']=='wind'
        purpose=binding['_purpose']
        clients={};results=[];outcomes=[];last_error=None;recovered=False;retrieval_scope='';enriched=False
        bounded=bool(re.search(r'最多\s*\d+',query))
        call_limit=6 if bounded or wind else 12

        def catalog(url):
            if url not in clients:
                config={**self.config,'url':url,'token':self.config.get('apiKey') or self.config.get('token','')}
                client=MarketMCP(config,self.transport)
                audited={t for t,d in WIND_TO_DOMAIN.items() if WIND_URLS[d]==url} if wind else EASTMONEY_READS
                clients[url]=(client,client.tools(audited))
            return clients[url]

        def call(name,arguments,selected=None,lookup=None,role=None,resize=True):
            nonlocal last_error
            if len(outcomes)>=call_limit:return None
            lookup=lookup or query
            url=WIND_URLS[WIND_TO_DOMAIN[name]] if wind else EASTMONEY_URL
            try:
                client,tools=catalog(url)
                tool=next((t for t in tools if t['name']==name),None)
                if not tool:fail('当前服务未开放专项工具 '+name+'。','MCP_TOOL_UNAVAILABLE',409)
                if isinstance(arguments,dict) and set(arguments)=={'question'}:
                    arguments=question_arguments(tool,arguments['question'])
                if arguments is None:arguments=question_arguments(tool,lookup)
                if arguments is None:fail('专项工具需要额外参数，请检查接口契约。','MCP_ARGUMENT_REQUIRED',409)
                schema=tool.get('inputSchema',{})
                if not isinstance(schema,dict):fail('专项工具输入契约无效。','MCP_RESPONSE_INVALID',502)
                required=schema.get('required',[])
                if not isinstance(required,list) or set(required)-set(arguments):
                    fail('专项工具参数与当前版本不一致。','MCP_ARGUMENT_REQUIRED',409)
                response=client.rpc('tools/call',{'name':name,'arguments':arguments})
                check_mcp_result(response)
                results.append({'data':response,'selectedSymbols':selected} if selected is not None else response)
                outcomes.append({'tool':name,'status':'returned','domain':WIND_TO_DOMAIN[name] if wind else 'eastmoney',
                                 'query':lookup,**({'role':role} if role else {})})
                return response
            except BankError as error:
                last_error=error
                outcomes.append({'tool':name,'status':'error','reason':error.message,'code':error.code})
                if error.code=='MCP_RESPONSE_TOO_LARGE' and resize:
                    query_key=next((key for key in ('question','query','toolQuery','keyword') if isinstance((arguments or {}).get(key),str)),None)
                    smaller=narrow_result_query(arguments[query_key],purpose) if query_key else None
                    if smaller:
                        retry=question_arguments(tool,smaller) or {**arguments,query_key:smaller}
                        index=len(outcomes)-1
                        response=call(name,retry,selected,lookup=smaller,role='smaller_result',resize=False)
                        if response is not None:outcomes[index]['status']='recovered'
                        return response
                if error.code in {'MCP_ACCESS_DENIED','MCP_RATE_LIMITED'}:raise
                return None
            except (OSError,http.client.HTTPException) as error:
                prefix='API' if self.config.get('type')=='api' else 'MCP'
                last_error=BankError(502,prefix+'_TIMEOUT' if isinstance(error,TimeoutError) else prefix+'_UNAVAILABLE',
                                     '专项接口等待超时。' if isinstance(error,TimeoutError) else '专项接口连接未完成。')
                outcomes.append({'tool':name,'status':'error','reason':last_error.message,'code':last_error.code})
                return None

        route=wind_route(purpose,query) if wind else [(name,None) for name in eastmoney_route(purpose,query)]
        try:
            if not wind:
                available={t['name'] for t in catalog(EASTMONEY_URL)[1]}
                route=[(n,a) for n,a in route if n in available]
            for name,arguments in route[:6]:
                call(name,arguments)
                if wind and purpose=='quotes' and bounded and quote_fields_complete(normalize_market_data({'results':results},query),query):break
                if not wind and bounded and has_requested_data(normalize_market_data({'results':results},query),purpose,query):break
                if not wind and bounded and purpose=='quotes' and resolved_quote_query(normalize_market_data({'results':results},query),query):break
            normalized=normalize_market_data({'results':results},query)
            if not wind and purpose=='quotes' and not has_requested_data(normalized,purpose,query):
                resolved=resolved_quote_query(normalized,query)
                if resolved:
                    lookup,codes=resolved;before=len(results)
                    for name in eastmoney_route(purpose,lookup):
                        if name in available and len(outcomes)<call_limit:call(name,None,selected=codes,lookup=lookup,role='entity_resolution')
                        if bounded and has_requested_data(normalize_market_data({'results':results[before:]},query),purpose,lookup):break
                    if has_requested_data(normalize_market_data({'results':results[before:]},query),purpose,lookup):
                        retrieval_scope='resolved_samples' if re.search(r'行业|主题|板块|检索线索|相关标的',query) else 'entity_resolution'
            if not wind and not has_requested_data(normalize_market_data({'results':results},query),purpose,query):
                for lookup,role in recovery_queries(purpose,query):
                    if len(outcomes)>=call_limit:break
                    recovered=True;before=len(results)
                    for name in eastmoney_route(purpose,lookup):
                        if name in available and len(outcomes)<call_limit:call(name,None,lookup=lookup,role=role)
                        if bounded and has_requested_data(normalize_market_data({'results':results[before:]},query),purpose,lookup):break
                    normalized=normalize_market_data({'results':results[before:]},query)
                    if has_requested_data(normalized,purpose,lookup):
                        retrieval_scope=role
                        break
            if wind and results and purpose!='news':
                # A broad fund search may return the domestic fund universe or
                # no US listings. Recover identities before spending the budget
                # on performance/holder queries for unrelated instruments.
                if purpose=='products' and not has_requested_data(normalize_market_data({'results':results},query),purpose,query):
                    for lookup,role in recovery_queries(purpose,query):
                        if len(outcomes)>=call_limit:break
                        before=len(results)
                        foreign_fund=purpose=='products' and asset_type(query)=='fund' and '美国' in query
                        retry=[('get_stock_basicinfo',None),('get_fund_info',None)] if foreign_fund else wind_route(purpose,lookup)
                        for name,arguments in retry[:2]:
                            call(name,arguments,selected=identities(lookup) or None,lookup=lookup,role=role)
                            if has_requested_data(normalize_market_data({'results':results[before:]},query),purpose,lookup):break
                        if has_requested_data(normalize_market_data({'results':results[before:]},query),purpose,lookup):
                            retrieval_scope=role;break
                normalized=normalize_market_data({'structuredContent':{'results':results}},query)
                asset=asset_type(query)
                rows=normalized['products']+normalized['quotes']
                if asset=='fund':
                    rows=[p for p in normalized['products'] if re.search(r'ETF|基金|fund',p.get('kind','')+' '+p.get('name',''),re.I)]
                    if not has_requested_data(normalized,'products',query):rows=[]
                if asset=='index':
                    from .market_evidence import _field
                    rows += [{'symbol':str(_field(dict(zip(t['columns'],r)),'symbol') or '')}
                             for t in normalized['tables'] for r in t['rows']
                             if not re.search(r'退市|已终止|已停止|delisted',str(_field(dict(zip(t['columns'],r)),'name') or ''),re.I)]
                caps=re.findall(r'最多\s*(\d+)\s*(?:只|个)',query)
                sample_limit=min(8,max(1,int(caps[-1]))) if caps else 8
                codes=list(dict.fromkeys(p['symbol'] for p in rows if re.fullmatch(r'[A-Za-z0-9.\-]{1,32}',p.get('symbol',''))))[:sample_limit]
                identified=','.join(codes)
                # Resolve actual identities first, then ask appropriate domain
                # services for data. Never use index/stock prices as ETF NAV.
                extra=[]
                identity_only=bool(re.search(r'(?:仅|只)(?:查询|查|要|看|列出|列)?名称',query)) and not re.search(r'费率|费用|规模|净值|收益|成交|持仓|限制|溢价',query)
                if identified and asset=='fund' and not identity_only:
                    # Discovery words must not narrow follow-up metric tools
                    # back to the same name/code-only response.
                    from .market_semantics import literal_constraints
                    period='；时间：'+'、'.join(literal_constraints(query)) if literal_constraints(query) else '；最新资料，标明实际日期'
                    question={'question':identified+' 基金：跟踪指数、管理费率、托管费率及单位、购买限制'+period}
                    performance={'question':identified+' 基金：最新净值与净值日期、近1月与年初至今收益、规模及成交额，保留单位'+period}
                    holders={'question':identified+' 基金：基金规模及规模日期、份额、持有人资料'+period}
                    extra=[('get_fund_info',question),('get_fund_performance',performance),('get_fund_holders',holders)]
                    if re.search(r'持仓|重仓|重叠|成分',query):extra.append(('get_fund_holdings',question))
                    if re.search(r'基金财务|基金财报|基金利润|基金收入',query):extra.append(('get_fund_financials',question))
                    if re.search(r'基金公司|管理公司',query):extra.append(('get_fund_company_info',question))
                elif identified and asset=='index' and not (bounded and quote_fields_complete(normalized,query)):
                    extra=[('get_index_price_indicators',{'windcode':identified})]
                elif identified and asset=='stock':
                    extra=[('get_stock_price_indicators',{'windcode':identified}),('get_stock_fundamentals',{'question':identified+'：'+query})]
                def supplement(item):
                    name,arguments=item
                    # A previous broad question to the same tool does not
                    # replace an identity-specific request.
                    already=any(o.get('tool')==name and (asset!='fund' or o.get('query')==arguments.get('question',query)) for o in outcomes)
                    if not already and len(outcomes)<6:
                        call(name,arguments,None if name in {'get_fund_holdings','get_fund_company_info'} else codes,lookup=arguments.get('question',query))
                        return True
                    return False
                from .market_runtime import CURRENT_MARKET_RUNTIME
                runtime=CURRENT_MARKET_RUNTIME.get()
                if runtime and asset=='fund' and len(extra)>1:
                    # Identity discovery has already opened the same fund
                    # domain. These metric reads have no data dependencies.
                    permitted=extra[:max(0,6-len(outcomes))]
                    if permitted:
                        enriched=True
                        runtime.independent([lambda item=item:supplement(item) for item in permitted])
                else:
                    for item in extra:enriched=supplement(item) or enriched
        except BankError:
            # Preserve independently successful modules when another module
            # refuses access or has exhausted its quota; do not keep retrying.
            if not results:raise
        if not results:
            if last_error:raise last_error
            fail('终端未返回查询结果。','TERMINAL_QUERY_FAILED',502)
        partial=[o['reason'] for o in outcomes if o['status']=='error']
        return _redact({'structuredContent':{'results':results,'notice':'；'.join(partial)},
                        'toolOutcomes':outcomes,'specialistEnrichment':enriched,
                        'recoveryAttempted':recovered,'retrievalScope':retrieval_scope},self.config.get('apiKey') or self.config.get('token',''))

    def tools(self):
        from .provider_routes import WIND_URLS, WIND_DOMAINS, EASTMONEY_URL, EASTMONEY_READS
        groups=[(url,WIND_DOMAINS[domain],domain) for domain,url in WIND_URLS.items()] if self.config['provider']=='wind' else [(EASTMONEY_URL,EASTMONEY_READS,'eastmoney')]
        tools=[];unavailable=[]
        for url,audited,domain in groups:
            try:
                client=MarketMCP({**self.config,'url':url,'token':self.config.get('apiKey') or self.config.get('token','')},self.transport)
                tools.extend({**t,'domain':domain} for t in client.tools(audited))
            except BankError as error:
                unavailable.append({'domain':domain,'reason':error.message,'code':error.code})
                if error.code=='MCP_RATE_LIMITED':break
            except (OSError,http.client.HTTPException) as error:
                unavailable.append({'domain':domain,'reason':'模块连接超时。' if isinstance(error,TimeoutError) else '模块连接未完成。',
                                    'code':'MCP_TIMEOUT' if isinstance(error,TimeoutError) else 'MCP_UNAVAILABLE'})
        return tools,unavailable


class Integrations:
    def __init__(self, root, transport=None, api_transport=None, api_post_transport=None, bank=None):
        self.root = Path(root)
        self.transport = transport
        self.api_transport = api_transport
        self.api_post_transport = api_post_transport
        self.lock = threading.RLock()
        self.markets, self.states, self.callbacks = {}, {}, {}
        self.market_results = {}
        self.bank=bank;self.preferences={}
        if bank:
            with bank._db(True) as db:
                db.execute('''CREATE TABLE IF NOT EXISTS market_source_preferences(
                    user_id TEXT PRIMARY KEY, source_id TEXT, source_name TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 0)''')

    def selected_source(self,uid):
        if self.bank:
            with self.bank._db() as db:
                row=db.execute('SELECT source_id,source_name,version FROM market_source_preferences WHERE user_id=?',(uid,)).fetchone()
            preference={'sourceId':row['source_id'],'sourceName':row['source_name'],'version':row['version']} if row else None
        else:
            with self.lock:preference=copy.deepcopy(self.preferences.get(uid))
        preference=preference or {'sourceId':None,'sourceName':'自动匹配','version':0}
        configs=self._markets(uid)
        preference['available']=not preference['sourceId'] or preference['sourceId'] in configs
        if preference['sourceId'] in configs:preference['sourceName']=configs[preference['sourceId']]['name']
        return preference

    def select_market(self,uid,body):
        if not isinstance(body,dict) or set(body)!={'sourceId'}:
            fail('请选择一个财经数据源，或选择自动匹配。')
        ident=body['sourceId']
        if ident is not None and (not isinstance(ident,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}',ident)):
            fail('数据源选择无效。','MARKET_SOURCE_INVALID')
        config=self._markets(uid).get(ident) if ident else None
        if ident and not config:fail('这个数据源不属于当前账户或已被移除。','MARKET_SOURCE_INVALID',404)
        name=config['name'] if config else '自动匹配'
        if self.bank:
            with self.bank._db(True) as db:
                db.execute('''INSERT INTO market_source_preferences(user_id,source_id,source_name,version)
                    VALUES(?,?,?,1) ON CONFLICT(user_id) DO UPDATE SET source_id=excluded.source_id,
                    source_name=excluded.source_name,version=market_source_preferences.version+1''',(uid,ident,name))
        else:
            with self.lock:
                version=self.preferences.get(uid,{}).get('version',0)+1
                self.preferences[uid]={'sourceId':ident,'sourceName':name,'version':version}
        return self.status(uid)

    def _retain_result(self, uid, result):
        """Short-lived, account-scoped full responses; credentials already redacted."""
        raw=json.dumps(result,ensure_ascii=False).encode('utf-8')
        if len(raw)>8*LIMIT:return None
        with self.lock:
            now=time.monotonic()
            self.market_results={k:v for k,v in self.market_results.items() if now-v['created']<1800}
            owned=sorted(((k,v) for k,v in self.market_results.items() if v['uid']==uid),key=lambda item:item[1]['created'])
            while owned and (len(owned)>=64 or sum(v['size'] for _,v in owned)+len(raw)>8*LIMIT):
                key,_=owned.pop(0);self.market_results.pop(key,None)
            # Also bound total memory across accounts, oldest records first.
            while self.market_results and sum(v['size'] for v in self.market_results.values())+len(raw)>32*LIMIT:
                key=min(self.market_results,key=lambda k:self.market_results[k]['created'])
                self.market_results.pop(key)
            ident=secrets.token_urlsafe(18)
            self.market_results[ident]={'uid':uid,'created':now,'size':len(raw),'data':raw}
        return ident

    def full_result(self,uid,ident):
        with self.lock:
            record=self.market_results.get(ident)
            if not record or record['uid']!=uid or time.monotonic()-record['created']>=1800:
                fail('完整结果已过期或不属于当前账户，请重新查询。','MARKET_RESULT_EXPIRED',404)
            return json.loads(record['data'])

    def operator_config(self):
        path = self.root / '.local' / 'integrations.json'
        if not path.exists():
            return {}
        try:
            if path.stat().st_size > LIMIT:
                raise ValueError()
            value = json.loads(path.read_text(encoding='utf-8-sig'))
            if not isinstance(value, dict):
                raise ValueError()
            return value
        except (OSError, ValueError):
            fail('本机接入配置格式有误，请检查 .local/integrations.json。', status=503)

    def _markets(self, uid):
        result = {str(c['id']): c for c in self.operator_config().get('markets', [])}
        with self.lock:
            result.update(self.markets.get(uid, {}))
        for ident, config in list(result.items()):
            legacy_ifind=(config.get('provider')=='ifind' and config.get('api') and
                          any(v.get('url')!=IFIND_URLS['finance'] for v in config['api'].values()))
            if config.get('type') == 'api' and config.get('provider') in API_PRESETS and not legacy_ifind:
                preset = json.loads(json.dumps(API_PRESETS[config['provider']]))
                result[ident] = {**config, **preset}
        return result

    def status(self, uid):
        services = []
        for ident, c in self._markets(uid).items():
            if c.get('type') == 'api':
                services.append({'id': ident, 'name': c['name'], 'type': 'api', 'provider': c.get('provider', 'custom'),
                                 'api': copy.deepcopy(c.get('api', {})), 'authMode': c.get('authMode', 'bearer'),
                                 'keyName': c.get('keyName', 'X-Api-Key'), 'apiKeyConfigured': bool(c.get('apiKey')),
                                 'persistent': ident not in self.markets.get(uid, {})})
                continue
            services.append({'id': ident, 'name': c['name'], 'type': 'mcp', 'url': c['url'], 'protocolVersion': c.get('protocolVersion', '2025-11-25'),
                             'provider':c.get('provider','custom'), 'authMode':c.get('authMode','bearer'), 'keyName':c.get('keyName','X-Api-Key'),
                             'tools': copy.deepcopy(c.get('tools', {})), 'persistent': ident not in self.markets.get(uid, {})})
        auth = self.operator_config().get('authorization', {})
        providers = []
        for ident, name in [('wechat', '微信'), ('alipay', '支付宝'), ('bank', '银行 App')]:
            c = auth.get(ident, {})
            ready = bool(c.get('redirectUri') and (c.get('appId') if ident != 'bank' else c.get('authorizeUrl')))
            providers.append({'id': ident, 'name': c.get('name', name), 'configured': ready,
                              'status': '可前往机构授权' if ready else '待配置',
                              'description': '由机构页面核验授权；本站不读取支付密码或银行卡密码。'})
        return {'markets': services, 'authorization': providers,
                'selection':self.selected_source(uid),
                'callback': self.callbacks.get(uid), 'configPath': '.local/integrations.json'}

    def save_market(self, uid, body):
        body = copy.deepcopy(body)
        if isinstance(body, dict) and body.get('type') == 'api':
            return self._save_api(uid, body)
        if not isinstance(body, dict) or body.get('type', 'mcp') != 'mcp' or set(body) - {'id', 'name', 'url', 'token', 'tools', 'protocolVersion', 'type', 'provider', 'authMode', 'keyName'}:
            fail('MCP 配置格式无效。')
        ident = body.get('id') or secrets.token_urlsafe(12)
        if not isinstance(ident, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', ident):
            fail('服务标识无效。')
        https_url(body.get('url'))
        provider, mode, key_name = body.get('provider','custom'), body.get('authMode','bearer'), body.get('keyName','X-Api-Key')
        if provider not in API_PROVIDER_NAMES or mode not in {'bearer','header'} or not isinstance(key_name,str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,79}',key_name):
            fail('MCP 服务商或认证方式无效。')
        if key_name.lower() in {'host','cookie','content-length','connection','transfer-encoding','origin','referer','proxy-authorization'}:
            fail('不能使用此请求头传递密钥。')
        if not isinstance(body.get('name'), str):
            fail('请填写服务名称。')
        name, token = body['name'].strip(), body.get('token', '')
        if not name or len(name) > 60 or not isinstance(token, str) or len(token) > 4096 or any(not 33 <= ord(c) <= 126 for c in token):
            fail('请检查服务名称与访问令牌。')
        tools = body.get('tools', {})
        if not isinstance(tools, dict) or set(tools) - set(PURPOSES):
            fail('仅支持新闻、行情和产品资料三种查询。')
        for binding in tools.values():
            if not isinstance(binding, dict) or set(binding) - {'name', 'queryKey', 'arguments'}:
                fail('工具映射无效。')
            if not isinstance(binding.get('name'), str) or not re.fullmatch(r'[A-Za-z0-9_.:/-]{1,160}', binding['name']):
                fail('请填写服务提供的工具名称。')
            if not isinstance(binding.get('queryKey', 'query'), str) or len(binding.get('queryKey', 'query')) > 80:
                fail('查询参数名无效。')
            if not isinstance(binding.get('arguments', {}), dict) or len(json.dumps(binding.get('arguments', {}))) > 12000:
                fail('固定参数必须是 JSON 对象，且不能过大。')
            binding.setdefault('queryKey', 'query')
        protocol = body.get('protocolVersion', '2025-11-25')
        if not isinstance(protocol, str) or protocol not in VERSIONS:
            fail('不支持此 MCP 协议版本。')
        with self.lock:
            current = self.markets.setdefault(uid, {})
            if ident not in current and len(current) >= 8:
                fail('每个账户最多配置 8 个 MCP 服务。')
            old = current.get(ident, {})
            same_destination = (old.get('url') == body['url'] and old.get('authMode','bearer') == mode and old.get('keyName','X-Api-Key') == key_name)
            if not token and same_destination:
                token = old.get('token','')
            if not token and old.get('token') and not same_destination:
                fail('更换 MCP 地址或认证方式后，请重新填写密钥。')
            current[ident] = {'id': ident, 'name': name, 'url': body['url'], 'token': token, 'tools': tools, 'protocolVersion': protocol,
                              'provider':provider, 'authMode':mode, 'keyName':key_name}
            if body['url'] == 'https://mcp.finance.sina.com.cn/mcp-http':
                current[ident]['provider'] = 'sina'
                current[ident]['tools'] = {kind: {'name': name} for kind, name in [('news','newsFlashList'),('quotes','globalStockQuoteRealtime'),('products','globalStockSearchSymbols')]}
        return self.status(uid)

    def _save_api(self, uid, body):
        if set(body) - {'id', 'name', 'type', 'provider', 'apiKey', 'authMode', 'keyName', 'api'}:
            fail('API 数据源配置包含不支持的字段。')
        ident = body.get('id') or secrets.token_urlsafe(12)
        provider = body.get('provider', 'custom' if body.get('api') else 'alphavantage')
        name, secret = body.get('name'), body.get('apiKey', '')
        if name is None or (isinstance(name, str) and not name.strip()):
            name = API_PROVIDER_NAMES.get(provider, '财经数据源') if isinstance(provider, str) else '财经数据源'
        if not isinstance(ident, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', ident):
            fail('服务标识无效。')
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 60:
            fail('请填写服务名称，最多 60 个字符。')
        if not isinstance(secret, str) or len(secret) > 4096 or any(not 33 <= ord(c) <= 126 for c in secret):
            fail('API Key 格式无效，请勿包含空格或换行。')
        if provider=='custom' or (provider=='ifind' and body.get('api')):
            mode, key_name, bindings = body.get('authMode', 'bearer'), body.get('keyName', 'X-Api-Key'), body.get('api', {})
        elif isinstance(provider, str) and provider in API_PRESETS:
            preset = json.loads(json.dumps(API_PRESETS[provider]))
            mode, key_name, bindings = preset['authMode'], preset['keyName'], preset['api']
        else:
            fail('请选择支持的 API 服务商或通用 REST API。')
        if mode not in ('bearer', 'header', 'query'):
            fail('请选择 Bearer、请求头或查询参数认证。')
        if not isinstance(key_name, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,79}', key_name):
            fail('密钥参数名称无效。')
        if key_name.lower() in {'host', 'content-length', 'transfer-encoding', 'connection', 'cookie', 'proxy-authorization', 'accept', 'origin', 'referer'}:
            fail('不能使用此请求头传递 API Key。')
        if not isinstance(bindings, dict) or not bindings or set(bindings) - set(PURPOSES):
            fail('请选择支持自动配置的服务商；其他服务商请在高级设置中配置查询接口。')
        for binding in bindings.values():
            allowed_binding = {'url', 'queryKey', 'arguments', 'method'} | ({'tool'} if provider in TERMINAL_BINDINGS else set())
            if not isinstance(binding, dict) or set(binding) - allowed_binding:
                fail('API 查询配置无效。')
            parsed = https_url(binding.get('url'))
            if binding.get('method','GET') not in {'GET','POST'}:
                fail('查询接口仅支持 GET 或只读 POST。')
            query_key = binding.setdefault('queryKey', 'q')
            arguments = binding.setdefault('arguments', {})
            if not isinstance(query_key, str) or (query_key and not re.fullmatch(r'[A-Za-z][A-Za-z0-9_.-]{0,79}', query_key)):
                fail('关键词参数名称无效。')
            if not isinstance(arguments, dict) or len(arguments) > 50 or len(json.dumps(arguments)) > 12000:
                fail('固定参数需填写 JSON 对象，最多 50 个参数。')
            for k, value in arguments.items():
                if not isinstance(k, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_.-]{0,79}', k) or not isinstance(value, (str, int, float, bool, type(None))):
                    fail('REST API 固定参数仅支持文字、数字和布尔值。')
            reserved = {'apikey', 'api_key', 'api-key', 'token', 'access_token', 'key'}
            if mode == 'query':
                reserved.add(key_name.lower())
                if query_key.lower() == key_name.lower():
                    fail('关键词参数不能与密钥参数使用同一个名称。')
            if any(k.lower() in reserved for k, _ in urllib.parse.parse_qsl(parsed.query)) or any(k.lower() in reserved for k in arguments):
                fail('请将密钥填写在专用 API Key 输入框，不要放在接口地址或固定参数里。')
        with self.lock:
            current = self.markets.setdefault(uid, {})
            old = self._markets(uid).get(ident, {})
            hosts = lambda c: {urllib.parse.urlsplit(v['url']).hostname for v in c.get('api', {}).values()}
            if not secret and old.get('type') == 'api' and old.get('provider') == provider and hosts(old) == hosts({'api': bindings}) and old.get('authMode') == mode and old.get('keyName') == key_name:
                secret = old.get('apiKey', '')
            if not secret:
                fail('首次配置或更换服务地址时，请填写 API Key。', 'API_KEY_REQUIRED')
            if ident not in current and len(current) >= 8:
                fail('每个账户最多配置 8 个数据源。')
            current[ident] = {'id': ident, 'name': name.strip(), 'type': 'api', 'provider': provider, 'apiKey': secret,
                              'authMode': mode, 'keyName': key_name, 'api': bindings}
        return self.status(uid)

    def remove_market(self, uid, ident):
        selected=self.selected_source(uid)['sourceId']
        with self.lock:
            self.markets.get(uid, {}).pop(ident, None)
        if selected==ident:return self.select_market(uid,{'sourceId':None})
        return self.status(uid)

    def market_request(self, uid, ident, purpose=None, query=''):
        from .provider_routes import WIND_URLS,EASTMONEY_URL
        from .ifind_market import IfindMarket
        config = self._markets(uid).get(ident)
        if not config:
            fail('请先添加财经数据源。', status=404)
        is_api = config.get('type') == 'api'
        if ((is_api and config.get('provider')=='ifind' and all(v.get('url')==IFIND_URLS['finance'] for v in config.get('api',{}).values()))
                or (not is_api and config.get('url') in IFIND_URLS.values())):
            client=IfindMarket(config,self.transport)
        elif config.get('provider') == 'sina':
            from .market_assistant import SinaMarket
            client = SinaMarket(config, self.transport)
        elif (is_api and config.get('provider') in TERMINAL_BINDINGS) or (not is_api and
              config.get('url') in set(WIND_URLS.values())|{EASTMONEY_URL}):
            if not is_api:
                config={**config,'provider':'wind' if config['url'] in WIND_URLS.values() else 'eastmoney'}
                if config['provider']=='eastmoney':config.update(authMode='header',keyName='em_api_key')
            client = TerminalMarket(config, self.transport)
        else:
            client = MarketAPI(config, self.api_transport, self.api_post_transport) if is_api else MarketMCP(config, self.transport)
        try:
            if purpose is None:
                if isinstance(client,(TerminalMarket,IfindMarket)):
                    tools,unavailable=client.tools()
                    return {'tools':tools,'source':config['name'],'unavailable':unavailable,
                            'note':'发现工具表示服务已公开该接口，实际数据权限以查询回执为准。'}
                if is_api and config.get('provider')!='sina':
                    fail('API 数据源请直接按查询类型试查，无需发现 MCP 工具。')
                return {'tools': client.tools(), 'source': config['name']}
            bindings = config.get('api' if is_api else 'tools', {})
            if not isinstance(purpose, str) or purpose not in PURPOSES or (is_api and purpose not in bindings):
                fail('该服务尚未配置此类查询的工具。')
            if not isinstance(query, str) or len(query) > 200:
                fail('查询关键词最多 200 个字符。')
            result = client.query({**bindings.get(purpose,{}), '_purpose': purpose}, query.strip())
            result = _redact(result, config.get('apiKey') or config.get('token', ''))
            reference=self._retain_result(uid,{'source':config['name'],'purpose':purpose,'query':query,'data':result})
            return {'source': config['name'], 'purpose': purpose, 'query': query,
                    'fetchedAt': datetime.now(timezone.utc).isoformat(), 'data': result,
                    'resultRef':reference,
                    'note': '获取时间不等于行情或新闻发布时间；具体时效以来源内容为准。'}
        except BankError:
            raise
        except (ValueError,TypeError,KeyError):
            fail('数据源返回格式与当前适配不匹配，请检查接口版本或查询参数。','API_RESPONSE_INVALID' if is_api else 'MCP_RESPONSE_INVALID',502)
        except TimeoutError:
            fail('财经数据源查询超时，请缩小查询范围后重试；这不表示账号没有权限。','API_TIMEOUT' if is_api else 'MCP_TIMEOUT',502)
        except (OSError,http.client.HTTPException):
            fail('无法读取数据服务，请检查网络、密钥与查询配置。', 'API_UNAVAILABLE' if is_api else 'MCP_UNAVAILABLE', 502)

    def authorize(self, uid, provider):
        if provider not in {'wechat', 'alipay', 'bank'}:
            fail('不支持该授权渠道。')
        config = self.operator_config().get('authorization', {}).get(provider, {})
        redirect = config.get('redirectUri')
        if not redirect or (provider != 'bank' and not config.get('appId')) or (provider == 'bank' and not config.get('authorizeUrl')):
            fail('尚未配置机构应用和回调地址，请先完成接入配置。', 'AUTH_PROVIDER_NOT_CONFIGURED', 409)
        https_url(redirect)
        state = secrets.token_urlsafe(24)
        if provider == 'wechat':
            url = 'https://open.weixin.qq.com/connect/qrconnect?' + urllib.parse.urlencode({
                'appid': config['appId'], 'redirect_uri': redirect, 'response_type': 'code',
                'scope': 'snsapi_login', 'state': state}) + '#wechat_redirect'
        elif provider == 'alipay':
            url = 'https://openauth.alipay.com/oauth2/publicAppAuthorize.htm?' + urllib.parse.urlencode({
                'app_id': config['appId'], 'redirect_uri': redirect, 'scope': 'auth_base', 'state': state})
        else:
            parsed = https_url(config['authorizeUrl'])
            params = dict(urllib.parse.parse_qsl(parsed.query))
            params.update({'redirect_uri': redirect, 'state': state, 'response_type': 'code'})
            if config.get('appId'):
                params['client_id'] = config['appId']
            url = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(params), ''))
        with self.lock:
            self.states = {k: v for k, v in self.states.items() if v['expires'] > time.time()}
            if len(self.states) >= 500:
                fail('授权请求较多，请稍后再试。', status=429)
            self.states[state] = {'uid': uid, 'provider': provider, 'expires': time.time() + 600}
        app_url = config.get('appUrl') if provider == 'bank' else None
        if app_url:
            app_url = app_url.replace('{authorizationUrl}', urllib.parse.quote(url, safe=''))
            scheme = urllib.parse.urlsplit(app_url).scheme
            if not re.fullmatch(r'[a-z][a-z0-9+.-]{1,50}', scheme) or scheme in {'javascript', 'data', 'file', 'vbscript', 'blob', 'intent', 'http'} or any(c.isspace() for c in app_url):
                fail('银行 App 跳转地址无效。')
        return {'url': url, 'appUrl': app_url, 'provider': provider, 'expiresIn': 600,
                'status': 'awaiting_provider', 'note': '跳转只发起机构授权；不表示已授权或已获取流水。'}

    def complete(self, uid, body):
        state, code = body.get('state'), body.get('code') or body.get('auth_code')
        if not isinstance(state, str) or not isinstance(code, str) or not 1 <= len(code) <= 2048:
            fail('授权回调缺少有效凭证。')
        with self.lock:
            pending = self.states.get(state)
            if not pending or pending['uid'] != uid or pending['expires'] <= time.time():
                fail('授权请求已失效或不属于当前账户，请重新发起。', 'AUTH_STATE_INVALID', 409)
            del self.states[state]
            # Do not store codes or claim a provider session without verified token exchange.
            result = {'provider': pending['provider'], 'status': 'callback_received',
                      'message': '已核对回调来源请求；还需机构适配器完成凭证交换，当前未连接账户或读取流水。'}
            self.callbacks[uid] = result
        return result
