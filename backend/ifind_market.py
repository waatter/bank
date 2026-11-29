"""Official iFinD MCP finance preset; never the unrelated QuantAPI token flow.

The official portal emits Authorization: <key> without a Bearer prefix and
uses stateless tools/list / tools/call. Discover schemas instead of inventing
mandatory code/indicator parameters. Only financial read services participate.
"""
import re

from .integrations import MarketMCP, WRITE_TOOL, check_mcp_result, fail
from .provider_routes import IFIND_URLS, asset_type, question_arguments
from .service import BankError
from .market_evidence import normalize_market_data
from .market_search import evidence_problem
from .market_recovery import ifind_role_score, recovery_queries, has_requested_data, resolved_quote_query
from .market_requests import narrow_result_query


def financial_read(tool):
    if not isinstance(tool,dict) or not isinstance(tool.get('name'),str):return False
    name=tool['name'];annotations=tool.get('annotations') or {}
    if not isinstance(annotations,dict) or WRITE_TOOL.search(name) or annotations.get('destructiveHint') is True:return False
    if annotations.get('readOnlyHint') is True:return True
    # The official finance catalog sometimes omits MCP annotations. This
    # exception is confined to the fixed finance endpoints, not user URLs or
    # the portal's separate selfstock/enterprise/account services.
    label=name+' '+str(tool.get('description',''))
    return bool(re.search(r'data|query|search|quote|finance|stock|fund|index|bond|news|edb|futures|security|securities|查询|数据|行情|公告|资讯',label,re.I)
                and not re.search(r'自选股|watchlist|account|账户管理',name,re.I))


class IfindMarket:
    def __init__(self,config,transport=None):
        self.config=config;self.transport=transport;self.clients={}
        self.remaining_calls=12

    def _catalog(self,domain):
        if domain in self.clients:return self.clients[domain]
        client=MarketMCP({'url':IFIND_URLS[domain],
                          'token':self.config.get('apiKey') or self.config.get('token',''),
                          'authMode':'header','keyName':'Authorization'},self.transport)
        tools=[];cursor=None
        for _ in range(5):
            result=client.rpc('tools/list',{'cursor':cursor} if cursor else {})
            batch=result.get('tools')
            if not isinstance(batch,list):fail('iFinD 未返回有效工具目录。','MCP_RESPONSE_INVALID',502)
            tools.extend({**t,'domain':domain} for t in batch if financial_read(t))
            cursor=result.get('nextCursor')
            if not cursor:
                self.clients[domain]=(client,tools)
                return client,tools
        fail('iFinD 工具目录分页过多。','MCP_RESPONSE_INVALID',502)

    def tools(self):
        tools=[];unavailable=[];seen=set()
        for domain in IFIND_URLS:
            try:
                for tool in self._catalog(domain)[1]:
                    if tool['name'] not in seen:tools.append(tool);seen.add(tool['name'])
            except BankError as error:
                unavailable.append({'domain':domain,'code':error.code,'reason':error.message})
                if domain=='finance' and error.code in {'MCP_ACCESS_DENIED','MCP_RATE_LIMITED'}:raise
                if error.code=='MCP_RATE_LIMITED':break
        return tools,unavailable

    def query(self,binding,query):
        if re.search(r'最多\s*\d+',query):self.remaining_calls=6
        result=self._query_once(binding,query)
        purpose=binding['_purpose']
        if has_requested_data(normalize_market_data(result,query),purpose,query):return result
        if any(o.get('code') in {'MCP_ACCESS_DENIED','MCP_RATE_LIMITED'} for o in result['toolOutcomes']):return result
        resolved=resolved_quote_query(normalize_market_data(result,query),query) if purpose=='quotes' else None
        if resolved and self.remaining_calls>0:
            lookup,codes=resolved
            try:
                extra=self._query_once(binding,lookup)
                result['structuredContent']['results'].append({'selectedSymbols':codes,'data':extra})
                result['toolOutcomes'].extend({**o,'query':lookup,'role':'entity_resolution'} for o in extra['toolOutcomes'])
                if has_requested_data(normalize_market_data({'selectedSymbols':codes,'data':extra},query),purpose,lookup):
                    result['retrievalScope']='resolved_samples' if re.search(r'行业|主题|板块|检索线索|相关标的',query) else 'entity_resolution'
                    return result
                if any(o.get('code') in {'MCP_ACCESS_DENIED','MCP_RATE_LIMITED'} for o in extra['toolOutcomes']):return result
            except BankError as error:
                result['toolOutcomes'].append({'query':lookup,'role':'entity_resolution','status':'error','code':error.code,'reason':error.message})
                if error.code in {'MCP_ACCESS_DENIED','MCP_RATE_LIMITED'}:return result
        for lookup,role in recovery_queries(purpose,query):
            if self.remaining_calls<=0:break
            result['recoveryAttempted']=True
            try:extra=self._query_once(binding,lookup)
            except BankError as error:
                result['toolOutcomes'].append({'query':lookup,'role':role,'status':'error','code':error.code,'reason':error.message})
                if error.code in {'MCP_ACCESS_DENIED','MCP_RATE_LIMITED'}:break
                continue
            result['structuredContent']['results'].extend(extra['structuredContent']['results'])
            result['toolOutcomes'].extend({**o,'query':lookup,'role':role} for o in extra['toolOutcomes'])
            if has_requested_data(normalize_market_data(extra,query),purpose,lookup):
                result['retrievalScope']='company_samples' if role=='company_samples' else role
                break
            if any(o.get('code') in {'MCP_ACCESS_DENIED','MCP_RATE_LIMITED'} for o in extra['toolOutcomes']):break
        result['structuredContent']['notice']='；'.join(o['reason'] for o in result['toolOutcomes'] if o.get('status')=='error')
        return result

    def _query_once(self,binding,query):
        purpose=binding['_purpose'];asset=asset_type(query)
        if re.search(r'期货|期权|主力合约|futures|options',query,re.I):asset='futures'
        foreign=bool(re.search(r'美国|美股|港股|香港|\.(?:O|N|P|US|HK)\b|(?<![A-Za-z])(?:NVDA|AMD|AAPL|MSFT|AVGO|TSLA|TSM|GOOGL|AMZN|META|AIQ|BOTZ|ROBO|SOXX|SMH|XLK|VGT)(?![A-Za-z])|英伟达|特斯拉|微软|博通',query,re.I))
        domain='news' if purpose=='news' else {'economic':'edb','fund':'fund','index':'index','bond':'bond','futures':'futures'}.get(asset,'global-stock' if foreign else 'stock')
        outcomes=[];results=[];last_error=None
        domains=list(dict.fromkeys(('finance',domain)+(('global-stock',) if foreign and asset=='fund' else ())))
        for current in domains:
            useful=False
            try:
                client,tools=self._catalog(current)
                candidates=[]
                for tool in tools:
                    arguments=question_arguments(tool,query)
                    if arguments is None:continue
                    score=ifind_role_score(tool,purpose,'stock' if current=='global-stock' and asset=='fund' else asset,query,foreign)
                    if score>=0:candidates.append((score,tool,arguments))
                candidates.sort(key=lambda row:row[0],reverse=True)
                if re.search(r'最多\s*\d+',query) and asset=='fund':
                    from .provider_routes import identities
                    if not identities(query):
                        search=[row for row in candidates if re.search(r'search_funds|search_securities|search_global_stocks',row[1]['name'])]
                        if search:candidates=search
                if domain=='global-stock' and any(re.search(r'global|oversea|us_stock|hk_stock',t['name'],re.I) for _,t,_ in candidates):
                    candidates=[item for item in candidates if re.search(r'global|oversea|us_stock|hk_stock|finance|financial|综合',item[1]['name'],re.I)]
                elif domain=='stock':
                    candidates=[item for item in candidates if not re.search(r'global|oversea|us_stock|hk_stock',item[1]['name'],re.I)]
                bounded=bool(re.search(r'最多\s*\d+',query))
                for position,(_,tool,arguments) in enumerate(candidates[:3]):
                    if self.remaining_calls<=0:break
                    self.remaining_calls-=1
                    try:
                        try:
                            result=client.rpc('tools/call',{'name':tool['name'],'arguments':arguments})
                            check_mcp_result(result)
                        except BankError as initial:
                            smaller=narrow_result_query(query,purpose) if initial.code=='MCP_RESPONSE_TOO_LARGE' else None
                            retry=question_arguments(tool,smaller) if smaller else None
                            if not retry or self.remaining_calls<=0:raise
                            self.remaining_calls-=1
                            outcomes.append({'domain':current,'tool':tool['name'],'status':'resizing','code':initial.code,'reason':initial.message})
                            resize_index=len(outcomes)-1
                            result=client.rpc('tools/call',{'name':tool['name'],'arguments':retry})
                            check_mcp_result(result)
                            outcomes[resize_index]['status']='recovered'
                        results.append(result)
                        problem=evidence_problem(normalize_market_data(result,query),purpose,query)
                        useful=useful or has_requested_data(normalize_market_data(result,query),purpose,query)
                        outcomes.append({'domain':current,'tool':tool['name'],'status':'empty' if problem else 'returned'})
                        if not problem and purpose=='products' and re.search(r'search_funds|search_securities',tool['name']):break
                        if bounded and useful and (purpose!='quotes' or position>=1):break
                    except BankError as error:
                        outcomes.append({'domain':current,'tool':tool['name'],'status':'error','code':error.code,'reason':error.message})
                        last_error=error
                        if error.code in {'MCP_ACCESS_DENIED','MCP_RATE_LIMITED'}:
                            if not results:raise
                            break
                # Trending news is a narrow feed; also ask the discovered news
                # module before treating it as the full research search.
                narrow=(purpose=='news' and current=='finance' and candidates
                        and all(t['name']=='search_trending_news' for _,t,_ in candidates[:2]))
                if any(o.get('code') in {'MCP_ACCESS_DENIED','MCP_RATE_LIMITED'} for o in outcomes):break
                if useful and not narrow:break
            except BankError as error:
                last_error=error
                outcomes.append({'domain':current,'tool':'tools/list','status':'error','code':error.code,'reason':error.message})
                if error.code in {'MCP_ACCESS_DENIED','MCP_RATE_LIMITED'}:raise
        if not results:
            if last_error:raise last_error
            fail('iFinD 未开放可自动接收此问题的只读接口，请核对当前 Key 的服务范围。','MCP_TOOL_UNAVAILABLE',409)
        return {'structuredContent':{'results':results,'notice':'；'.join(o['reason'] for o in outcomes if o['status']=='error')},
                'toolOutcomes':outcomes}
