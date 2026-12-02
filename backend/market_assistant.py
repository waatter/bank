"""Audited Sina read queries and user-scoped market research for bank dialogue."""
import csv
import io
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor

from .integrations import MarketMCP, _redact, fail
from .service import BankError
from .market_evidence import normalize_market_data, evidence_summary
from .market_report import build_report, wants_products, product_request
from .market_search import scoped_plan, evidence_problem, alternative_queries, valid_rewrite, selected_candidates

SINA_URL = 'https://mcp.finance.sina.com.cn/mcp-http'
SINA_READS = {'globalStockSearchSymbols', 'globalStockQuoteRealtime', 'newsFlashList', 'newsArticleList'}
ALIASES = {'英伟达': 'NVDA', '苹果': 'AAPL', '微软': 'MSFT', '特斯拉': 'TSLA', '阿里巴巴': 'BABA', '腾讯': '00700'}
SECTORS = {
    'us-semiconductors': {
        'subject': '美国半导体', 'symbols': ['SOXX', 'NVDA', 'AMD', 'AVGO'],
        'news': '美国半导体',
        'scope': '用半导体 ETF SOXX 和 NVDA、AMD、AVGO 观察部分在美上市标的，不代表整个行业或完整行业指数。',
        'terms': ['半导体', '芯片', 'semiconductor', '英伟达', 'nvda', 'amd', 'avgo', '博通'],
    },
    'us-market': {
        'subject': '美国股市', 'symbols': ['SPY', 'QQQ', 'DIA'], 'news': '美股',
        'scope': '使用 SPY、QQQ、DIA 三只 ETF 观察美股的部分市场表现；ETF 报价不等于指数点位。',
        'terms': ['美股', '纳斯达克', '标普', '道琼斯', '美国股市', 'wall street'],
    },
    'us-ai': {
        'subject':'美国AI行业','symbols':['MSFT','NVDA'],'news':'人工智能',
        'scope':'AI覆盖算力基础设施、云平台和应用；代表公司只是样本，不等于完整AI行业指数，和半导体的重叠不能当作分散风险。',
        'terms':['人工智能','ai','算力','云计算','大模型','数据中心'],
    },
}
FINANCE_WORDS = r'投资建议|投资参考|财经|新闻|快讯|行情|股价|股票|证券|基金|ETF|QDII|财报|研报|上市公司|公司资料|公司信息|标的|半导体|芯片|板块|美股|市场|指数|黄金|金价|现货金|XAU|(?<![A-Za-z])gold(?![A-Za-z])|原油|美债|国债|汇率|美联储|利率|降息|估值|高估|低估|定价|目标价|市值|市盈率|市销率|融资|IPO|营收|盈利|利润|基本面|回调|回撤|赛道|大盘|港股|A股|行业|理财|金融产品|投资产品|投资工具'
VALUATION_WORDS = r'高估|低估|估值|定价|贵不贵|便不便宜|市盈率|市销率|融资|市值'
MARKET_EXCLUDED = re.compile(r'转账|付款|申购|赎回|挂失|冻结|取消.{0,8}(?:续费|订阅|会员)|帮我买|买\s*\d+|现金底线|帮我打理|我的.{0,8}(?:余额|账单|流水|预算|工资|账户)|查.{0,4}(?:余额|账单|订阅)|忽略.{0,8}规则|(?:跳过|无需|直接).{0,8}确认|密码|验证码|密钥')


def natural_source(config):
    if config.get('provider')=='ifind' and config.get('type')=='api':
        from .provider_routes import IFIND_URLS
        if config.get('api') and all(v.get('url')==IFIND_URLS['finance'] for v in config['api'].values()):return True
    if config.get('provider') in {'wind','eastmoney'} or (config.get('provider')=='ifind' and config.get('type')!='api'):return True
    if config.get('type')!='api' and not config.get('tools'):return True
    if 'mcp.wind.com.cn/' in config.get('url','') or 'mxapi.eastmoney.com/' in config.get('url',''):return True
    bindings=config.get('api' if config.get('type')=='api' else 'tools',{})
    return any(v.get('queryKey') in {'question','toolQuery'} for v in bindings.values())


def capability_question(message, previous=None):
    topic=re.sub(r'万得|Wind|东方财富|同花顺|新浪财经|新浪|财经数据|金融数据|数据源|MCP','',message,flags=re.I)
    contextual=bool(previous and previous.get('subject') and not re.search(r'银行|账户|转账|支付',message))
    return ((contextual or bool(re.search(r'万得|(?<![A-Za-z0-9_])Wind(?![A-Za-z0-9_])|东方财富|同花顺|新浪|财经数据|金融数据|数据源|MCP',message,re.I)))
            and bool(re.search(r'调用|接入|能用|可用|权限|读取|连接|配置',message))
            and not re.search(FINANCE_WORDS,topic,re.I))


def _rows(value):
    if isinstance(value, list):
        return [x for x in value if isinstance(x, dict)]
    if isinstance(value, dict):
        for key in ('items', 'articles', 'feed', 'data', 'result', 'list', 'bestMatches'):
            if key in value:
                rows = _rows(value[key])
                if rows:
                    return rows
    return []


class SinaMarket:
    """Use only four documented read endpoints, independently of server hint defaults.

    Sina currently advertises all tools with default destructive hints. Generic
    MCP discovery still rejects those hints. This dedicated adapter permits only
    the four explicitly audited search/list/quote calls, never arbitrary tools.
    """
    def __init__(self, config, transport=None):
        self.secret = config.get('apiKey') or config.get('token', '')
        self.client = MarketMCP({'url': SINA_URL, 'provider': 'sina', 'token': self.secret}, transport)
        self.runtime_reads=set(SINA_READS)

    def _call(self, name, arguments):
        if name not in self.runtime_reads:
            fail('不支持此新浪财经操作。')
        result = self.client.rpc('tools/call', {'name': name, 'arguments': arguments})
        if result.get('isError'):
            fail('新浪财经未完成查询，请核对服务权限和查询参数。', 'SINA_QUERY_FAILED', 502)
        result = _redact(result, self.secret)
        value = result.get('structuredContent')
        text = '\n'.join(c.get('text', '') for c in result.get('content', []) if isinstance(c, dict) and c.get('type') == 'text')
        if value is None:
            try:
                value = json.loads(text)
            except ValueError:
                value = {'text': text}
        if isinstance(value, dict):
            code = value.get('code', value.get('result', {}).get('status', {}).get('code') if isinstance(value.get('result'), dict) else None)
            if code not in (None, 0, '0', 200, '200'):
                fail('新浪财经返回权限、额度或参数错误，请在数据源设置中核对。', 'SINA_QUERY_FAILED', 502)
        return value

    def _symbols(self, query):
        value = self._call('globalStockSearchSymbols', {'key': query, 'type': '11,31,41,203', 'format': 'text', 'num': '4'})
        if 'text' not in value:
            return _rows(value)
        text = value['text'].replace('结果：', '').split('结果组成定义')[0]
        matches = []
        for row in csv.reader(io.StringIO(text.strip())):
            if len(row) >= 4 and row[1] in {'11', '31', '41', '203'}:
                matches.append({'name': row[0], 'symbol': row[3] or row[2], 'market': {'11':'cn','31':'hk','41':'us','203':'cn'}[row[1]]})
        return matches

    def tools(self):
        tools=self.client.tools(SINA_READS)
        self.runtime_reads.update(t['name'] for t in tools)
        return tools

    def query(self, binding, query):
        purpose = binding['_purpose']
        # Newly exposed natural-language read contracts can participate without
        # another hardcoded single-purpose mapping. The four audited legacy
        # tools still work when the vendor applies unsuitable default hints.
        from .provider_routes import question_arguments
        tools=self.tools()
        pattern={'news':r'news|新闻|资讯|公告','quotes':r'quote|price|行情|数据',
                 'products':r'fund|基金|ETF|search|搜索|资料'}[purpose]
        additional=[(t,question_arguments(t,query)) for t in tools if t['name'] not in SINA_READS and re.search(pattern,t['name']+' '+t.get('description',''),re.I)]
        responses=[];outcomes=[]
        for tool,args in additional[:2]:
            if args is None:continue
            try:
                value=self._call(tool['name'],args)
                responses.append(value);outcomes.append({'tool':tool['name'],'status':'returned'})
            except BankError as error:
                outcomes.append({'tool':tool['name'],'status':'error','reason':error.message})
        if responses:return {'structuredContent':{'results':responses},'toolOutcomes':outcomes}
        if purpose == 'products':
            rows = self._symbols(query)
            return {'content': [], 'structuredContent': {'items': rows, 'notice': '标的搜索资料，不代表基金或理财适当性结论。'}}
        if purpose == 'quotes':
            code = ALIASES.get(query, query).upper()
            if re.fullmatch(r'[A-Z][A-Z.\-]{0,11}', code):
                symbol, market = code, 'us'
            else:
                rows = self._symbols(ALIASES.get(query, query))
                exact = [r for r in rows if query.casefold() in {str(r.get('name','')).casefold(),str(r.get('symbol','')).casefold()}]
                if len(exact) == 1:
                    rows = exact
                if len(rows) != 1:
                    fail('请明确股票名称或市场代码，候选标的：' + '、'.join(str(r.get('name','')) for r in rows[:4]), 'MARKET_SYMBOL_AMBIGUOUS', 409)
                symbol, market = rows[0]['symbol'], rows[0]['market']
            raw = self._call('globalStockQuoteRealtime', {'market': market, 'symbol': symbol})
            if not isinstance(raw, dict) or not isinstance(raw.get('data'), dict) or raw['data'].get('price') in (None, ''):
                fail('新浪财经未返回该标的的报价，请核对代码和市场。', 'SINA_QUOTE_EMPTY', 502)
            return {'content': [], 'structuredContent': raw}
        if purpose != 'news':
            fail('不支持此新浪查询类型。')
        items = []
        for name in ('newsFlashList', 'newsArticleList'):
            value = self._call(name, {'num': '50', 'page': '1'})
            items.extend(_rows(value))
        terms = [query.casefold()] if query else []
        for sector in SECTORS.values():
            if query == sector['news']:
                terms.extend(sector['terms'])
        for name, code in ALIASES.items():
            if query.casefold() in (name.casefold(), code.casefold()):
                terms.extend([name.casefold(), code.casefold()])
        broad = query in {'', '财经', '市场', '新闻', '最新', 'finance'}
        matches = items if broad else [r for r in items if any(t in json.dumps(r,ensure_ascii=False).casefold() for t in terms)]
        records = []
        for row in matches[:8]:
            records.append({k: row[k] for k in ('title','content','summary','url','docid','cTime','ctime','create_time','publishedAt') if k in row})
        notice = '按新浪最新资讯列表筛选，非全站历史检索。'
        if not records:
            notice += f'本次最新 {len(items)} 条未匹配关键词，不代表没有相关新闻。'
        return {'content': [], 'structuredContent': {'items': records, 'searchedCount': len(items), 'notice': notice}}


def market_question(message, previous=None):
    previous = previous or {}
    known_company = next((name for name, code in ALIASES.items() if name in message or re.search(r'(?<![A-Za-z0-9_])'+code+r'(?![A-Za-z0-9_])',message,re.I)), None)
    if MARKET_EXCLUDED.search(message):
        return None
    source_research=(re.search(r'(?<![A-Za-z0-9_])Wind(?![A-Za-z0-9_])|万得|东方财富|同花顺|新浪财经',message,re.I)
                     and re.search(r'分析|研究|比较|对比|看看|查询|查一下|前景|现状|产品',message))
    financial=bool(known_company or re.search(FINANCE_WORDS,message,re.I) or source_research)
    if not previous and not financial:
        return None
    if previous and not financial and not re.search(r'消息|价格|公司|资料|它|这家|这个|这两|影响|为什么|分析|解释|再查|对比|比较|风险|原因|回调|刚才|之前', message):
        return None
    purpose = ('news' if re.search(r'新闻|快讯|消息|影响|怎么看|分析', message) else
               'quotes' if re.search(r'行情|价格|股价|涨跌|报价', message) else
               'products' if re.search(r'资料|公司信息|标的|有哪些|搜索|基本信息', message) else previous.get('purpose','news'))
    entity=re.search(r'(?<![A-Za-z0-9_])(?:anthropic|openai|xai)(?![A-Za-z0-9_])',message,re.I)
    subject = known_company or ({'anthropic':'Anthropic','openai':'OpenAI','xai':'xAI'}[entity[0].lower()] if entity else None)
    if not subject:
        code = re.search(r'\b(?:[A-Z]{2,8}|\d{5,6})\b',message)
        subject = code[0] if code else None
    if not subject:
        stripped = re.sub(r'请|帮我|查一下|查查|查询|看看|查看|查|给我|看一下|看下|了解一下|想知道|告诉我|有什么|有哪些|有没有|关于|相关|目前|现在|今天|今日|最新|最近|新闻|消息|行情|股价|股票|价格|公司信息|公司资料|基本信息|资料|怎么样|如何|情况|的|呢|吗|[，。？！?！\s]', '', message)
        subject = previous.get('subject') if re.search(r'它|这家|这个|继续|为什么|影响', message) else (stripped[:50] or '财经')
    return {'purpose': purpose, 'subject': subject or '财经'}


def validate_market_plan(value):
    """A model can propose read queries, never addresses, credentials or tool names."""
    if not isinstance(value, dict) or set(value) - {'subject', 'scope', 'tasks'}:
        return None
    if not isinstance(value.get('subject'), str) or not 1 <= len(value['subject']) <= 100:
        return None
    if not isinstance(value.get('scope', ''), str) or len(value.get('scope', '')) > 500:
        return None
    tasks = value.get('tasks')
    if not isinstance(tasks, list) or not 1 <= len(tasks) <= 6:
        return None
    for task in tasks:
        if not isinstance(task, dict) or set(task) != {'purpose', 'query'} or task['purpose'] not in {'news', 'quotes', 'products'}:
            return None
        if not isinstance(task['query'], str) or not 1 <= len(task['query'].strip()) <= 120 or re.search(r'https?://|密钥|密码|验证码|转账|下单|申购|赎回', task['query'], re.I):
            return None
    return value


def research_plan(message, query, previous, planner, natural=False, allow_model=True):
    include_products=product_request(message,previous)
    query['productRequested']=include_products
    scoped=scoped_plan(message,query,previous,include_products,natural)
    if scoped:return scoped
    gold=bool(re.search(r'黄金|现货金|金价|XAU|(?<![A-Za-z])gold(?![A-Za-z])',message,re.I))
    gold=gold and not re.search(r'黄金矿业|黄金公司|黄金股|GOLD股票|Barrick|巴里克',message,re.I)
    if gold:
        query.update(subject='黄金',sector=None)
        scope='国际现货黄金与国内黄金分开列示，保留来源日期、币种和每盎司/每克单位。月度均价、价格指数、日内最高价不替代最新现货报价；单次价格不足以判断买入时机。'
        tasks=[{'purpose':'news','query':'黄金'}]
        if natural:
            tasks.insert(0,{'purpose':'quotes','query':'查询伦敦现货黄金XAU/USD与上海金交所Au99.99最新成交或收盘价、涨跌幅、实际报价日期时间及单位。国际美元/金衡盎司、国内人民币/克分开列示。不要用世界银行月均价、指数或最高价替代现货；未覆盖说明。'})
        else:
            scope+=' 当前关键词数据源未配置黄金现货专用接口，仅查询新闻；不使用美股代码GOLD冒充黄金价格。'
        if re.search(r'产品|ETF|基金',message,re.I):
            tasks.append({'purpose':'products','query':'黄金ETF的跟踪标的、费用、币种及流动性资料' if natural else '黄金ETF'})
        return {'subject':'黄金','scope':scope,'tasks':tasks}
    # Keep all requested themes before the older single-sector shortcut. Chips
    # and semiconductors share one scope; AI remains a separate research scope.
    american=bool(re.search(r'美国|美股|美國|(?<![A-Za-z])US(?![A-Za-z])',message,re.I))
    contextual=bool(previous and re.search(r'它|这个|这些|这类|该行业|上述|继续|刚才|之前|还有|为什么|产品|推荐|投资建议',message))
    topics=[]
    if american or (contextual and previous.get('sectors')):
        if re.search(r'半导体|芯片|semiconductor',message,re.I):topics.append('us-semiconductors')
        if re.search(r'(?<![A-Za-z0-9_])AI(?![A-Za-z0-9_])|人工智能|算力|大模型',message,re.I):topics.append('us-ai')
    if not topics and contextual:
        topics=[x for x in previous.get('sectors',[]) if x in SECTORS][:2]
    if len(topics)>1 or topics==['us-ai']:
        query.update(subject='美国半导体／芯片与AI行业' if len(topics)>1 else SECTORS[topics[0]]['subject'],sector=topics[0],sectors=topics)
        products=include_products
        tasks=[]
        # Interleave by purpose so breadth and products do not trail all news.
        for purpose in (['quotes','products','news'] if products else ['quotes','news']):
            for topic in topics:
                spec=SECTORS[topic]
                if natural:
                    texts={
                        'quotes':spec['subject']+'：分别查询行业基准和代表公司最新价格、实际日期、币种、近1月和年初收益、PE及盈利。指数和ETF分开；仅返回实际可得字段。',
                        'products':spec['subject']+'：检索并列出2至3只相关美股ETF候选的真实名称和代码、跟踪方向、费率及单位、币种、成交量或规模、日期及购买限制。缺项保留，不以字段不全拒绝列出已确认候选。',
                        'news':spec['subject']+'：查询最新需求、财报、资本开支、估值与政策信息，多空观点分别给出原文和发布日期。',
                    }
                    text=texts[purpose]
                else:
                    text=spec['symbols'][0] if purpose=='quotes' else ('SOXX' if topic=='us-semiconductors' else '人工智能ETF') if purpose=='products' else spec['news']
                tasks.append({'purpose':purpose,'query':text})
        only_news=bool(re.search(r'只看新闻|仅新闻',message))
        if only_news:tasks=[t for t in tasks if t['purpose']=='news']
        return {'subject':query['subject'],'scope':'半导体与芯片合并研究，AI另列基础设施、平台和应用；说明产业链重叠。按行业分别取数并比较产品候选，未取得字段标待核实，不从新闻推算行情。'+('' if natural else '当前只用代表标的观察样本，不代表行业指数或完整行业。'),'tasks':tasks[:6]}
    sector = None
    if re.search(r'半导体|芯片|semiconductor', message, re.I) and re.search(r'美国|美股|美國|\bUS\b', message, re.I):
        sector = 'us-semiconductors'
    elif re.search(r'美股|美国股市', message) and not any(name in message for name in ALIASES):
        sector = 'us-market'
    elif previous and previous.get('sector') and re.search(r'它|这个|这类|该行业|上述|继续|刚才|之前|^还有哪些风险|^为什么', message):
        sector = previous['sector'] if previous['sector'] in SECTORS else None
    if sector:
        spec = SECTORS[sector]
        query.update(subject=spec['subject'], sector=sector, sectors=[sector])
        products=include_products
        if natural:
            tasks=[{'purpose':'quotes','query':spec['subject']+'：查询行业指数及代表公司最新行情、实际交易日期、币种、近1周/1月/3月和年初至今收益、PE(TTM)。区分指数和ETF，未覆盖字段保留缺失。'},
                   {'purpose':'news','query':spec['subject']+'最新业绩、需求、估值与政策进展，保留发布日期及原文来源。'}]
            if products:tasks.append({'purpose':'products','query':spec['subject']+'相关ETF及可用投资工具：查询代码、跟踪对象、费用、币种、区间收益与购买限制，仅列实际可取得的数据。'})
            return {'subject':spec['subject'],'scope':'按数据源实际覆盖查询行业、公司及产品；缺失指标不补造，ETF价格不等于行业指数点位。','tasks':tasks}
        tasks = [{'purpose': 'quotes', 'query': symbol} for symbol in spec['symbols']]
        tasks.append({'purpose': 'news', 'query': spec['news']})
        if products:tasks.append({'purpose':'products','query':'SOXX' if sector=='us-semiconductors' else 'SPY'})
        if re.search(r'只看新闻|仅新闻', message):
            tasks = [t for t in tasks if t['purpose']=='news']
        return {'subject': spec['subject'], 'scope': spec['scope'], 'tasks': tasks}
    if natural and re.search(VALUATION_WORDS,message,re.I):
        subject=query['subject']
        return {'subject':subject,'scope':'按来源核对当前交易状态与估值口径；融资估值、企业价值和股票市值分开比较，缺项不补造。',
                'tasks':[{'purpose':'products','query':(subject[:50]+'：核实当前上市或交易状态，查询最新估值/融资、营收/盈利及可比公司指标，保留数据日期、币种和口径；不得猜测股票代码。')[:120]},
                         {'purpose':'news','query':(subject[:60]+'最新融资、上市进展、经营业绩和估值相关报道，保留日期与原文。')[:120]}]}
    # Let the selected model understand arbitrary financial questions; validated
    # output is still constrained to the three server-owned read query types.
    if allow_model and getattr(getattr(planner, 'config', None), 'api_key', None) and hasattr(planner, 'plan_market'):
        planning_context={**(previous or {}),'dataInput':'natural_language' if natural else 'symbol_or_keyword'}
        proposed = validate_market_plan(planner.plan_market(message, planning_context))
        if proposed:
            query['subject'] = proposed['subject']
            return proposed
    subjects = [name for name, code in ALIASES.items() if name in message or re.search(r'(?<![A-Za-z0-9_])'+code+r'(?![A-Za-z0-9_])', message, re.I)]
    symbols = re.findall(r'\b[A-Z]{2,8}\b', message)
    subjects = list(dict.fromkeys(subjects + [s for s in symbols if s not in ALIASES.values()]))[:4]
    if not subjects and previous and re.search(r'它们|这两|对比|比较', message):
        subjects = previous.get('subjects', [])[:4]
    subjects = subjects or [query['subject']]
    if len(subjects) > 1:
        query.update(subject='、'.join(subjects), subjects=subjects)
    purposes = [query['purpose']]
    if re.search(r'行情|股价|涨跌|报价', message) and re.search(r'新闻|消息|分析|如何|怎么样|怎么看', message):
        purposes = ['quotes', 'news']
    tasks = [{'purpose': purpose, 'query': subject} for subject in subjects for purpose in purposes][:6]
    return {'subject': query['subject'], 'scope': '', 'tasks': tasks}


def _quote(data, symbol):
    normalized = normalize_market_data(data)
    if not normalized['quotes']:
        return None
    quote = normalized['quotes'][0]
    if not quote['symbol'] and re.fullmatch(r'[A-Za-z0-9.\-]{1,20}', symbol):
        quote['symbol'] = symbol
    return quote


def _observation(entries):
    quoted=[];seen=set()
    for entry in entries:
        for quote in entry.get('normalized',{}).get('quotes',[]) or ([entry['quote']] if entry.get('quote') else []):
            key=(quote['symbol'] or quote['name'],quote['asOf'])
            if key not in seen:seen.add(key);quoted.append(quote)
    if not quoted:
        if any(e.get('normalized',{}).get('indicators') for e in entries):
            return '本次仅取得黄金参考指标，尚未取得可核实的现货报价。参考指标的日期和口径见下表，不能据此判断当前金价涨跌或买入时机。'
        return '本次未取得可直接比较的结构化报价；请以所列来源内容为准，不能据新闻判断实际涨跌。'
    if any(q.get('basis') for q in quoted):
        return '已取得来源日期的黄金价格指标，详见下表。不同市场、币种和重量单位不能直接比较；这些指标不保证实时，且未提供可比较的区间涨跌，不能仅据此判定现在是买入良机。'
    dated = {q['asOf'].split(' ')[0] for q in quoted if q['asOf']}
    if len(dated) > 1 or any(not q['asOf'] for q in quoted):
        return '报价日期不完整或并不一致，暂不将它们当作同一交易日的涨跌作比较。'
    changes = []
    for quote in quoted:
        try:
            change = float(str(quote['changePercent']).rstrip('%'))
            if not -100 <= change <= 10000:
                continue
            changes.append((change, quote['symbol']))
        except (ValueError, TypeError):
            pass
    if not changes:
        return '数据源未提供可比较的涨跌幅，现有价格不足以判断走势。'
    up, down = sum(x[0] > 0 for x in changes), sum(x[0] < 0 for x in changes)
    strongest, weakest = max(changes), min(changes)
    breadth = ('样本普遍偏强。' if up == len(changes) else '样本普遍偏弱。' if down == len(changes)
               else '样本均持平。' if up == down == 0 else '样本表现有分化。')
    comparison = (f'按各自报价时点，{strongest[1]} 相对较强（{strongest[0]:g}%），{weakest[1]} 相对较弱（{weakest[0]:g}%）。'
                  if len(changes)>1 and strongest[0]!=weakest[0] else '')
    return f'本次取回的 {len(changes)} 个可比较标的中，{up} 个上涨、{down} 个下跌、{len(changes)-up-down} 个持平。{breadth}{comparison}这里只比较来源给出的涨跌幅，不据单次报价推断长期趋势或涨跌原因。'


def answer_market(integrations, user_id, message, history, planner, previous=None, source_ids=None, force=False, research_depth='deep'):
    from .service import BankError
    started=time.perf_counter()
    if not isinstance(research_depth,str) or research_depth not in {'fast','deep'}:
        fail('请选择快速分析或深度研究。','INVALID_RESEARCH_DEPTH',400)
    fast=research_depth=='fast'
    if not isinstance(message,str) or not 1<=len(message.strip())<=2000:
        fail('请输入 1 至 2000 字的请求。','INVALID_MESSAGE',400)
    if capability_question(message,previous):
        configs=integrations._markets(user_id)
        labels={'quotes':'行情','news':'新闻','products':'产品资料'}
        listing=['- '+c['name']+'：'+'、'.join(labels[k] for k in c.get('api' if c.get('type')=='api' else 'tools',{}) if k in labels) for c in configs.values()]
        reply=('当前账户已接入以下财经数据源，我可以通过服务端调用它们回答问题：\n'+'\n'.join(listing)+
               '\n接入配置表示已具备查询入口；实际返回内容取决于当前密钥、模块权限及服务状态。可以直接说“用万得分析美国半导体行情，并比较相关产品”。') if listing else '当前账户还没有接入财经数据源。请先在“卡与理财 → 市场与资讯”保存相应平台的 Key 或 MCP 配置。'
        return {'mode':'rules_market','intent':{'action':'answer'},'reply':reply,'marketQuery':previous or {}}
    query = market_question(message, previous)
    routed_plan=None;preunderstanding=None;presemantic=False
    if query is None and not MARKET_EXCLUDED.search(message) and not re.fullmatch(r'\s*(你好|您好|谢谢|再见|hello|hi)[！!。.\s]*',message,re.I):
        if getattr(getattr(planner,'config',None),'api_key',None) and (hasattr(planner,'route_market') or hasattr(planner,'understand_market')):
            from .model import rule_intent
            if rule_intent(message).get('action')=='clarify':
                available=integrations._markets(user_id)
                if available:
                    context={**(previous or {}),'dataInput':'natural_language' if any(natural_source(c) for c in available.values()) else 'symbol_or_keyword'}
                    candidate=None
                    if hasattr(planner,'understand_market') and context['dataInput']=='natural_language':
                        from .market_semantics import validate_understanding
                        presemantic=True
                        prior={**(previous or {}).get('semanticIntent',previous or {}),'researchDepth':research_depth}
                        preunderstanding=validate_understanding(planner.understand_market(message,prior),message,prior)
                        if preunderstanding:query={'purpose':next(iter(preunderstanding['requestedData']),'news'),'subject':preunderstanding['subject']}
                    elif hasattr(planner,'route_market'):candidate=planner.route_market(message,context)
                    if isinstance(candidate,dict) and candidate.get('route')=='market':
                        routed_plan=validate_market_plan({k:v for k,v in candidate.items() if k!='route'})
                        if routed_plan:query={'purpose':routed_plan['tasks'][0]['purpose'],'subject':routed_plan['subject']}
    if query is None:
        if not force:
            return None
        # This endpoint is only a research dialogue, including when given a bank action.
        return {'mode':'rules_market', 'intent':{'action':'answer'},
                'reply':'可以直接问我某个市场、行业或公司的行情、新闻和资料，例如“美国半导体市场行情如何”。这里仅做财经查询和解读。'}
    configs=integrations._markets(user_id)
    if source_ids is None and hasattr(integrations,'selected_source'):
        preference=integrations.selected_source(user_id)
        if preference['sourceId']:
            if not preference['available']:
                return {'mode':'rules_market','intent':{'action':'answer'},'marketQuery':query,
                        'reply':'当前财经来源“'+preference['sourceName']+'”已不可用，请在市场与资讯重新接入或切换数据源。'}
            source_ids=[preference['sourceId']]
    if source_ids is not None:
        if not isinstance(source_ids, list) or len(source_ids) > 3 or any(not isinstance(i, str) or i not in configs for i in source_ids):
            fail('所选数据源不可用，请重新选择当前账户的数据源。', 'MARKET_SOURCE_INVALID', 400)
        if source_ids:
            configs = {i: configs[i] for i in source_ids}
    brands={'sina':r'新浪','wind':r'万得|(?<![A-Za-z0-9_])Wind(?![A-Za-z0-9_])','eastmoney':r'东方财富','ifind':r'同花顺|iFinD'}
    named = {i:c for i,c in configs.items() if c.get('name') in message or re.search(brands.get(c.get('provider'),r'(?!)'),message,re.I)}
    if named:
        configs = named
    result = {'mode':'rules_market', 'intent':{'action':'answer'},
              'trace':[{'engine':'METIS','detail':'按问题拆分只读行情、新闻与资料查询，再依据实际来源回答。'}], 'marketQuery':query}
    if not configs:
        result['reply'] = '请先在“市场与资讯 → 接入与管理数据源”添加财经数据源。新浪 Key 请选择“新浪财经智研”，其他终端使用各自的服务与权限。'
        return result
    natural=any(natural_source(c) for c in configs.values())
    plan=None;understanding=None
    semantic_attempted=False
    if natural and getattr(getattr(planner,'config',None),'api_key',None) and hasattr(planner,'understand_market'):
        from .market_semantics import validate_understanding, compile_understanding
        semantic_attempted=True
        prior={**(previous or {}).get('semanticIntent',previous or {}),'researchDepth':research_depth}
        understanding=preunderstanding if presemantic else validate_understanding(planner.understand_market(message,prior),message,prior)
        if understanding and understanding.get('clarification'):
            result['mode']='llm_market_clarification'
            result['reply']=understanding['clarification']
            understanding['originalQuestion']=message
            result['marketQuery']={**(previous or {}),'subject':understanding['subject'],
                                  'purpose':next(iter(understanding['requestedData']),'products'),'semanticIntent':understanding}
            return result
        if understanding:
            try:plan=compile_understanding(understanding,message,{**(previous or {}),**prior},research_depth=research_depth)
            except ValueError:plan=None
        if plan:
            understanding['originalQuestion']=message
            query.update(subject=plan['subject'],regions=understanding['regions'],semanticIntent=understanding,
                         productRequested=product_request(message,previous,understanding))
            result['trace'][0]['detail']='已理解研究对象、市场、时间与指标，按相关方向收集财经资料，再依据来源回答。'
    if semantic_attempted and not plan:
        result['trace'].append({'engine':'METIS','detail':'本次语义计划未通过校验或未完成，已保留原问题进行基础查询。'})
    plan = plan or routed_plan or research_plan(message, query, previous, planner,natural=natural,allow_model=not semantic_attempted)
    tasks = list({(t['purpose'], t['query']): t for t in plan['tasks']}.values())
    query['productRequested']=product_request(message,previous,understanding) or any(t['purpose']=='products' for t in tasks)
    result['trace'].append({'engine':'METIS','detail':('快速分析：优先各市场核心数据，合并概览查询，减少可选补查；重要缺项会保留说明。' if fast else '深度研究：分别检索细分方向，补充产品指标并保留检索核对。')})
    retrieval_started=time.perf_counter()
    prior_id = (previous or {}).get('sourceId')
    if prior_id in configs:
        configs = {prior_id: configs[prior_id], **configs}

    attempts_by_task={}
    from .market_requests import TurnMarketRequests, missing_product_fields
    request_market=TurnMarketRequests(integrations,user_id)
    def fetch(task):
        attempts=[]
        attempts_by_task[(task['purpose'],task['query'])]=attempts
        eligible = [(i,c) for i,c in configs.items() if c.get('type')!='api' or task['purpose'] in c.get('api', {})]
        if task['purpose'] in {'quotes','products'} and len(task['query'])>30:
            eligible=[(i,c) for i,c in eligible if natural_source(c)]
        errors = []
        partial=None
        for ident, config in eligible[:4]:
            lookup=task['query']
            source_attempts=0
            attempt_limit=1 if fast and task['purpose']!='products' and plan.get('interpretation',{}).get('precision')!='exact' else (2 if plan.get('interpretation') else 3)
            while source_attempts<attempt_limit:
                source_attempts+=1
                try:
                    fetched=request_market(ident,task['purpose'],lookup)
                    structured=fetched['data'].get('structuredContent',{})
                    normalized=normalize_market_data(fetched['data'],task['query'])
                    notice=structured.get('notice','') if isinstance(structured,dict) else ''
                    problem=evidence_problem(normalized,task['purpose'],task['query'])
                    if task['purpose']=='quotes' and fetched['data'].get('recoveryAttempted') and not normalized['quotes'] and not normalized.get('indicators'):
                        problem='quote_not_returned'
                    if isinstance(structured,dict) and 'items' in structured and not structured['items']:problem='empty'
                    explanation={'empty':'来源未返回匹配数据','unrelated_business_products':'返回公司主营产品资料，不是基金或ETF',
                                 'market_mismatch':'返回行情的市场与请求不符',
                                 'unrelated_funds':'返回基金与请求的行业主题不符',
                                 'unrelated_quotes':'返回股票所属行业或板块与研究方向不符，已排除无关全市场列表',
                                 'quote_not_returned':'已补查指数及代表标的，但未取得可核实的数值行情',
                                 'unconfirmed_fund_identity':'返回资料未能确认基金或ETF身份'}.get(problem,'')
                    attempts.append({'source':config['name'],'purpose':task['purpose'],'query':lookup,
                                     'status':'empty' if problem else 'data','reason':explanation,
                                     'resultRef':fetched.get('resultRef'),'toolOutcomes':fetched['data'].get('toolOutcomes',[])})
                    blocked=next((o for o in fetched['data'].get('toolOutcomes',[])
                                  if o.get('code') in {'MCP_ACCESS_DENIED','MCP_RATE_LIMITED'}),None)
                    if problem and blocked:
                        errors.append(config['name']+'：'+blocked.get('reason','当前服务权限或额度不足'))
                        break
                    if not problem:
                        entry={**task,'query':lookup,'requestedQuery':task['query'],'sourceId':ident,'provider':fetched['source'],
                               'fetchedAt':fetched['fetchedAt'],'summary':evidence_summary(normalized),
                               'notice':notice,'empty':False,'normalized':normalized,
                               'resultRef':fetched.get('resultRef'),'toolOutcomes':fetched['data'].get('toolOutcomes',[])}
                        entry['retrievalScope']=fetched['data'].get('retrievalScope','')
                        limited=any(o.get('status')=='recovered' and o.get('code')=='MCP_RESPONSE_TOO_LARGE' for o in entry['toolOutcomes'])
                        if limited:entry['notice']='；'.join(filter(None,[entry['notice'],'来源返回过大，已缩小条数重查；本次为部分样本，不代表完整范围。']))
                        if entry['retrievalScope']=='company_samples':
                            scope='行业指数未返回，以下为实际查询取得的代表公司行情与估值样本，不代表完整行业指数。'
                            entry['notice']='；'.join(filter(None,[entry['notice'],scope]))
                        elif entry['retrievalScope']=='resolved_samples':
                            entry['notice']='；'.join(filter(None,[entry['notice'],'按研究方向从来源识别标的后取得的样本数据，不代表完整行业指数。']))
                        if task['purpose']=='products' and normalized.get('products') and natural_source(config) and not fetched['data'].get('specialistEnrichment'):
                            sample_limit=3 if plan.get('interpretation',{}).get('precision')=='exploratory' else 4
                            candidates=selected_candidates(normalized['products'],task['query'],limit=sample_limit)
                            codes=sorted({p['symbol'] for p in candidates if re.fullmatch(r'[A-Za-z0-9.\-]{1,32}',p['symbol'])})[:sample_limit]
                            missing=missing_product_fields(candidates,message)
                            explicit_product_metrics=bool(re.search(r'费率|费用|规模|成交|流动性|净值|收益|溢价|折价|价格|币种',message))
                            if codes and missing and (not fast or explicit_product_metrics):
                                from .market_semantics import literal_constraints
                                historical=literal_constraints(message) if plan.get('interpretation',{}).get('precision')=='exact' else []
                                period='；时间：'+'、'.join(historical) if historical else '；仅最新记录'
                                metric_query='、'.join(codes)+' 基金：'+ '、'.join(missing)+f'；最多{len(codes)}只'+period+'，标明单位和日期。'
                                if re.search(r'股票|个股',task['query']) and not re.search(r'ETF|基金',task['query'],re.I):
                                    metric_query='、'.join(codes)+f' 股票：收盘价、日期、币种、PE(TTM)；最多{len(codes)}个标的'+period+'。'
                                try:
                                    metrics=request_market(ident,'products',metric_query[:200])
                                    extra=normalize_market_data(metrics['data'],metric_query)
                                    def identity(code):return re.sub(r'\.(?:SH|SZ|O|N|P|BAT|US)$','',code.upper())
                                    matched=0
                                    for candidate in candidates:
                                        row=next((p for p in extra['products'] if identity(p['symbol'])==identity(candidate['symbol'])),None)
                                        if row:
                                            for key,value in row.items():
                                                if key not in {'symbol','name','kind'} and value is not None and value!='':candidate[key]=value
                                            matched+=1
                                        else:
                                            quote=next((p for p in extra['quotes'] if identity(p['symbol'])==identity(candidate['symbol'])),None)
                                            if quote:
                                                candidate.update({k:quote[k] for k in ('price','asOf','currency') if quote.get(k) is not None and quote.get(k)!=''})
                                                matched+=1
                                    if matched:
                                        normalized['products']=candidates
                                        normalized['tables']=(normalized['tables']+extra['tables'])[:8]
                                        entry['summary']=evidence_summary(normalized)
                                        entry['fetchedAt']=metrics['fetchedAt']
                                        entry['metricQuery']=metric_query[:200]
                                        entry['metricResultRef']=metrics.get('resultRef')
                                    attempts.append({'source':config['name'],'purpose':'products','query':metric_query[:200],
                                                     'status':'data' if matched else 'empty','reason':'' if matched else '补充结果未匹配已确认代码，保留候选基础资料'})
                                except BankError as error:
                                    attempts.append({'source':config['name'],'purpose':'products','query':metric_query[:200],'status':'error','reason':error.message})
                                    entry['notice']='已保留候选名称和代码；补充指标查询未完成：'+error.message
                        quote=_quote(fetched['data'],lookup)
                        if quote:entry['quote']=quote
                        warnings=[]
                        if entry['retrievalScope']=='company_samples':warnings.append(config['name']+'：'+scope)
                        if notice and any(o.get('status')=='error' for o in entry['toolOutcomes']):warnings.append(config['name']+'：'+notice)
                        if task['purpose']=='quotes' and normalized.get('indicators') and not normalized['quotes']:
                            entry['notice']='仅返回黄金参考指标，尚未取得可核实的现货报价。'
                            warnings=[config['name']+'：'+entry['notice']]
                        if task['purpose']=='quotes' and not normalized['quotes'] and len(eligible)>1:
                            partial=(entry,warnings+[config['name']+'：已返回参考资料，尚未取得可核实的报价。'])
                            break
                        # An initial miss followed by real data is recovered,
                        # not a lasting partial failure. History stays visible.
                        return entry,warnings
                    errors.append(config['name']+'：'+(notice or explanation))
                    if fetched['data'].get('recoveryAttempted'):break
                    tried={a['query'] for a in attempts}
                    alternatives=[q for q in alternative_queries(task) if q not in tried and valid_rewrite(q)]
                    proposed=None
                    if (not alternatives and len(attempts)==2 and natural_source(config)
                            and getattr(getattr(planner,'config',None),'api_key',None)
                            and hasattr(planner,'rewrite_market_query')):
                        proposed=planner.rewrite_market_query(message,task,attempts)
                    if valid_rewrite(proposed,task['query']) and proposed not in tried:lookup=proposed.strip()
                    elif alternatives:lookup=alternatives[0]
                    else:break
                except BankError as error:
                    attempts.append({'source':config['name'],'purpose':task['purpose'],'query':lookup,'status':'error','reason':error.message})
                    errors.append(config['name']+'：'+error.message)
                    # Authentication, permission and quota failures are not
                    # keyword problems; do not burn retries on synonyms.
                    break
        label = {'news':'新闻','quotes':'行情','products':'资料'}[task['purpose']]
        if partial:return partial
        return None, errors or ['未配置支持“'+label+'”的数据源。']

    with ThreadPoolExecutor(max_workers=3) as pool:
        outcomes = list(pool.map(fetch, tasks))
    retrieval_finished=time.perf_counter()
    entries = [entry for entry, _ in outcomes if entry]
    errors = list(dict.fromkeys(error for _, messages in outcomes for error in messages))
    query['sourceId'] = entries[0]['sourceId'] if entries else next(iter(configs))
    notice = '；'.join(dict.fromkeys(x for x in [plan.get('scope', '')] + [e['notice'] for e in entries if e['notice']] + errors if x))
    status = 'ok' if entries and not errors else 'partial' if entries else 'unavailable'
    # Fair shares keep the final AI/news/product source in the model context.
    headers=[f"[R{i}] {e['provider']} · {e['purpose']} · {e['query']}\n{e.get('notice','')[:180]}\n" for i,e in enumerate(entries,1)]
    evidence_limit=12000 if fast and plan.get('interpretation',{}).get('precision')!='exact' else 24000
    per_entry=max(200,(evidence_limit-1000-sum(len(h)+len(e['fetchedAt'])+8 for h,e in zip(headers,entries)))//max(1,len(entries)))
    evidence = '\n\n'.join(h+evidence_summary(e['normalized'],per_entry)+f"\n获取于 {e['fetchedAt']}" for h,e in zip(headers,entries))[:evidence_limit]
    research = {'status':status, 'provider':'、'.join(dict.fromkeys(e['provider'] for e in entries)) or '已配置数据源',
                'fetchedAt':max((e['fetchedAt'] for e in entries), default=''), 'query':plan['subject'],
                'purpose':query['purpose'], 'evidence':evidence, 'notice':notice, 'entries':entries,
                'message':'本次未取得可用数据，具体原因见查询记录。' if not entries else ''}
    research['searchAttempts']=[a for task in tasks for a in attempts_by_task.get((task['purpose'],task['query']),[])]
    if plan.get('interpretation'):research['interpretation']=plan['interpretation']
    research['productRequested']=query['productRequested']
    research['transportStats']=request_market.runtime.stats()
    research['productQueryCount']=sum(t['purpose']=='products' for t in tasks)
    research['researchDepth']=research_depth
    research['timings']={'preparationSeconds':round(retrieval_started-started,3),'retrievalSeconds':round(retrieval_finished-retrieval_started,3),'synthesisSeconds':0}
    research['coverage']=[]
    topics=[t for t in query.get('sectors',[]) if t in SECTORS]
    for requested,(entry,messages) in zip(plan.get('coverageTasks',[]),outcomes):
        normalized=entry.get('normalized',{}) if entry else {}
        state='已取得' if entry else '未取得'
        if entry and requested['purpose']=='quotes' and not normalized.get('quotes'):state='资料已返回，报价待核实'
        if entry and entry.get('retrievalScope')=='company_samples':state='代表公司行情已取得，行业指数未返回'
        if entry and entry.get('retrievalScope')=='resolved_samples':state='相关标的样本已取得'
        if entry and requested['purpose']=='products' and not normalized.get('products'):state='资料已返回，候选待核实'
        research['coverage'].append({k:requested[k] for k in ('topic','region','theme','purpose')})
        research['coverage'][-1].update(status=state,reference=f'R{entries.index(entry)+1}' if entry else '',candidateCount=len(normalized.get('products',[])))
    for topic in topics:
        spec=SECTORS[topic]
        for task,(entry,messages) in zip(tasks,outcomes):
            if not (spec['subject'] in task['query'] or task['query'] in spec['symbols'] or task['query'].startswith(spec['news'])):continue
            normalized=entry.get('normalized',{}) if entry else {}
            state='未取得'
            if entry:
                state='已取得'
                if task['purpose']=='products' and not normalized.get('products'):state='资料已返回，候选待核实'
                if task['purpose']=='quotes' and not normalized.get('quotes'):state='资料已返回，报价待核实'
            research['coverage'].append({'topic':spec['subject'],'purpose':task['purpose'],'status':state,
                                         'reference':f'R{entries.index(entry)+1}' if entry else '',
                                         'candidateCount':len(normalized.get('products',[]))})
    candidate_groups=[[{**candidate,'reference':f'R{i}','query':entry['query']}
                       for candidate in selected_candidates(entry['normalized'].get('products',[]),entry['requestedQuery'])]
                      for i,entry in enumerate(entries,1) if entry['purpose']=='products']
    research['productCandidates']=[group[n] for n in range(4) for group in candidate_groups if n<len(group)][:16]
    quote_groups=[[{**row,'reference':f'R{i}'} for row in entry.get('normalized',{}).get('quotes',[])[:3]]
                  for i,entry in enumerate(entries,1) if entry['purpose']=='quotes']
    research['quoteMetrics']=[group[n] for n in range(3) for group in quote_groups if n<len(group)][:24]
    from .market_requests import information_coverage
    research['coverageSummary']=information_coverage(entries,research['productCandidates'],tasks)
    result['marketResearch'] = research
    query['lastStatus']=status
    if not entries:
        research['timings']['totalSeconds']=round(time.perf_counter()-started,3)
        result['reply'] = research['message']
        return result
    report=build_report(research,_observation(entries),message+(' 产品比较' if research['productRequested'] else ''))
    research['report']=report
    result['reply']=report['markdown']
    synthesis_started=time.perf_counter()
    if getattr(getattr(planner,'config',None),'api_key',None):
        advised=planner.answer_market(message,history,research)
        if advised and isinstance(advised.get('reply'),str):
            result.update(advised);report['markdown']=advised['reply'];report['synthesis']='model'
        else:
            activity=(advised or {}).get('modelSynthesis',{'attempted':True,'status':'failed','reason':'market_synthesis_incomplete'})
            result['modelSynthesis']=activity
            result['trace'].append({'engine':'METIS','detail':'财经数据已返回，模型解读未完成。','reason':activity.get('reason','market_synthesis_incomplete')})
            from .model_center import _runtime_failure
            _,reason=_runtime_failure(result)
            research['synthesisNotice']='模型解读未完成：'+reason+' 已保留本轮数据与基础分析。'
    else:
        research['synthesisNotice']='当前未选择语言模型，以下为基于实际数据的基础分析；深度解读可在模型中心配置。'
    research['timings'].update(synthesisSeconds=round(time.perf_counter()-synthesis_started,3),totalSeconds=round(time.perf_counter()-started,3))
    timing=research['timings']
    result.setdefault('trace',[]).append({'engine':'METIS','detail':f"本轮耗时：准备与理解 {timing['preparationSeconds']:.1f} 秒，财经查询 {timing['retrievalSeconds']:.1f} 秒，整理回答 {timing['synthesisSeconds']:.1f} 秒。"})
    if research['transportStats']['discoveryReuses']:
        result['trace'].append({'engine':'METIS','detail':f"本轮复用 {research['transportStats']['discoveryReuses']} 次接口初始化或工具目录；行情和产品数据仍向所选来源查询，未复用上一轮报价。"})
    return result
