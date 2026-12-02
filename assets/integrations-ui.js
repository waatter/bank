/* Market sources and institutional handoffs are separate from sandbox products. */
(function () {
  'use strict';
  const labels = {news:'财经新闻',quotes:'市场行情',products:'产品资料'};
  const providerDescriptions={sina:'自动接入新浪财经快讯、股票行情和标的搜索。保存后可直接在银行助手提问。',alphavantage:'自动配置：财经新闻、股票行情、标的资料。实际数据范围与时效取决于服务商权限。',wind:'万得 Wind：按问题自动调用股票、基金、指数、债券、宏观、新闻及公告等专项查询；识别产品后补查指标。实际权限以接口回执为准。',eastmoney:'东方财富妙想：自动发现只读接口，按 A 股、港股、美股、基金、指数等类型匹配查询，不再限定美股。',ifind:'同花顺 iFinD：填写 mcp.51ifind.com 生成的 MCP Key，自动配置股票、港美股、基金、指数、债券、宏观、期货及新闻公告查询。无需填写接口地址。',newsapi:'自动配置：新闻搜索。该服务商不提供行情和产品查询。',custom:'其他服务商可在高级设置中配置一次，之后只需选择数据源使用。'};
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  let adapter, data, selected = '', result = null, discovered = [], serial = 0, owner = null, busy = false;
  let notice = '', failed = false, handoff = null;
  let dialogue=[], chatConversation=null, pendingChat=null, chatSource='', draftMessage='';
  let revealLatest=false;
  let pendingSelection=null;
  const mount = () => document.getElementById('integrationsMount');
  const current = () => data?.markets.find(s => s.id === selected);
  function adoptData(value){
    data=value;
    if(value.selection){chatSource=value.selection.sourceId||'';adapter.onSelection?.({...value.selection,hasSources:value.markets.length>0});}
    if(!current())selected=data.markets.find(s=>s.id===chatSource)?.id||data.markets[0]?.id||'';
  }
  function changeSource(ident){
    const operation=run(()=>adapter.request('/api/integrations/selection',{method:'POST',body:{sourceId:ident||null}}),value=>{
      adoptData(value);if(ident)selected=ident;result=null;discovered=[];
      notice='财经来源已切换为“'+(value.selection?.sourceName||'自动匹配')+'”，银行助手已同步。';
    });
    pendingSelection=operation;
    operation.finally(()=>{if(pendingSelection===operation){pendingSelection=null;
      mount()?.querySelectorAll('[data-ix-chat-source],[data-ix-service]').forEach(el=>{el.value=chatSource;});}});
    return operation;
  }
  function safeURL(value) {
    try { const u = new URL(value); return u.protocol === 'https:' && !u.username && !u.password ? u.href : ''; } catch (_) { return ''; }
  }
  function links(value, out = new Set(), depth = 0) {
    if (depth > 7 || out.size >= 15 || value == null) return out;
    if (typeof value === 'string') {
      for (const match of value.matchAll(/https:\/\/[^\s<>"\]\[{}]+/g)) { const url = safeURL(match[0]); if (url) out.add(url); }
    } else if (Array.isArray(value)) value.slice(0,80).forEach(v => links(v,out,depth+1));
    else if (typeof value === 'object') Object.values(value).slice(0,80).forEach(v => links(v,out,depth+1));
    return out;
  }
  function resultHTML() {
    if (!result) return '<div class="ix-empty"><strong>连接你的财经数据源</strong><p>通过 MCP 或 API Key 添加数据源后，可按关键词查询新闻、行情和产品资料。这里会展示来源与获取时间。</p></div>';
    const content = Array.isArray(result.data.content) ? result.data.content : [];
    const texts = content.filter(c => c.type === 'text').map(c => c.text).join('\n\n');
    const structured = result.data.structuredContent;
    const citations = [...links(result.data)];
    return `<article class="ix-result"><div class="ix-meta"><b>${esc(result.source)} · ${esc(labels[result.purpose])}</b><span>获取于 ${esc(new Date(result.fetchedAt).toLocaleString('zh-CN'))}</span></div>${texts ? `<pre>${esc(texts.slice(0,40000))}</pre>` : ''}${structured ? `<details ${texts?'':'open'}><summary>查看结构化数据</summary><pre>${esc(JSON.stringify(structured,null,2).slice(0,40000))}</pre></details>` : ''}${!texts&&!structured?'<p>服务返回了非文本内容，暂无法展示。请查看来源服务。</p>':''}${citations.length?`<div class="ix-links">${citations.map((u,i)=>`<a href="${esc(u)}" target="_blank" rel="noopener noreferrer">来源 ${i+1} ↗</a>`).join('')}</div>`:''}<p class="ix-muted">${esc(result.note)} 外部资讯不改变页面中演示产品的价格、风险等级或申购规则。</p></article>`;
  }
  function researchHTML(research) {
    if(!research)return '';
    if(research.report&&window.TroposMarketReport)return window.TroposMarketReport.render(research);
    const entries=research.entries||[], quotes=entries.filter(e=>e.quote);
    const table=quotes.length?`<div class="ix-quote-scroll"><table><caption>本次取得的行情 · 日期与币种以来源为准</caption><thead><tr><th>标的</th><th>价格</th><th>涨跌幅</th><th>报价时间</th><th>来源</th></tr></thead><tbody>${quotes.map(e=>`<tr><td>${esc(e.quote.name)} (${esc(e.quote.symbol)})</td><td>${esc(e.quote.price)} ${esc(e.quote.currency)}</td><td>${e.quote.changePercent==null?'—':esc(String(e.quote.changePercent).replace(/%$/,''))+'%'}</td><td>${esc(e.quote.asOf||'未提供')}</td><td>${esc(e.provider)}</td></tr>`).join('')}</tbody></table></div>`:'';
    return `${table}<p class="ix-muted">${esc(research.notice||'数据覆盖范围以服务商返回内容为准。')}</p><details class="ix-evidence"><summary>查看来源与查询依据</summary>${entries.map((e,i)=>`<article><b>[R${i+1}] ${esc(e.provider)} · ${esc(e.query)}</b><small>获取于 ${esc(e.fetchedAt)}</small><pre>${esc(e.summary)}</pre>${[...links(e.summary)].slice(0,4).map(u=>`<a href="${esc(u)}" target="_blank" rel="noopener noreferrer">查看原文 ↗</a>`).join(' ')}</article>`).join('')}</details>`;
  }
  function chatHTML() {
    return `<section class="ix-dialogue" aria-label="财经自由对话"><div class="ix-chat-heading"><div><h3>直接问财经问题</h3><p>说出你关心的市场、行业或公司，自动查询行情与资讯，再整理回答。可以接着追问。</p></div><button class="btn" type="button" data-ix-action="chat-new">新话题</button></div>${!dialogue.length?`<div class="ix-chat-examples">${['美国半导体市场行情如何？','英伟达和 AMD 的最新行情与新闻','最近美股有哪些重要消息？'].map(q=>`<button class="btn" type="button" data-ix-question="${esc(q)}">${esc(q)}</button>`).join('')}</div>`:''}<div class="ix-chat-log" role="log" aria-label="财经对话记录，可上下滚动浏览" aria-live="polite" tabindex="0">${dialogue.map(row=>`<article class="ix-chat-message ${row.role==='user'?'is-user':'is-assistant'}"><b>${row.role==='user'?'你':'财经助手'}</b>${row.research?.report&&window.TroposMarketReport?researchHTML(row.research):`<p class="ix-chat-prose">${esc(row.content)}</p>${researchHTML(row.research)}`}</article>`).join('')}</div><form data-ix-form="chat" class="ix-chat-form"><label>你的问题<textarea name="message" data-ix-chat-input rows="3" maxlength="2000" placeholder="例如：美国半导体市场行情如何？结合最新报价和新闻分析一下。" required>${esc(draftMessage)}</textarea></label><div class="ix-chat-controls"><label>财经查询数据源（银行助手同步）<select name="chatSource" data-ix-chat-source><option value="">自动匹配已接入的数据源</option>${data.markets.map(s=>`<option value="${esc(s.id)}" ${chatSource===s.id?'selected':''}>${esc(s.name)}</option>`).join('')}</select></label><button class="btn solid" ${pendingChat?'disabled':''}>查询并回答</button>${pendingChat?'<button class="btn" type="button" data-ix-action="chat-retry">重试本次提问</button>':''}</div><p class="ix-muted">使用已接入的数据服务。深度解读使用模型中心当前选择的模型；未选择模型时显示真实数据与基础观察。${pendingChat?'上次提问正在等待结果或结果未明；重试会沿用原查询凭证。':''}</p></form></section>`;
  }
  function storeDialogue() {
    try{sessionStorage.setItem('tropos-market-dialogue:'+owner,JSON.stringify({conversation:chatConversation,pending:pendingChat,dialogue:dialogue.slice(-20)}));}catch(_){}
  }
  function sendChat(message) {
    if(busy)return;
    if(!pendingChat){
      const requestKey=globalThis.crypto?.randomUUID?.()||('market_'+Date.now().toString(36)+'_'+Math.random().toString(36).slice(2));
      pendingChat={message,requestKey,sourceIds:chatSource?[chatSource]:[],...(chatConversation?{conversationId:chatConversation.id,conversationVersion:chatConversation.version}:{})};
      dialogue.push({role:'user',content:message});draftMessage='';storeDialogue();render();
    }
    const body={...pendingChat};
    run(()=>adapter.request('/api/integrations/chat',{method:'POST',body}),value=>{
      if(!value.conversation?.id||typeof value.reply!=='string')throw new Error('查询返回格式异常，请重试本次提问。');
      chatConversation=value.conversation;pendingChat=null;
      dialogue.push({role:'assistant',content:value.reply,research:value.marketResearch});dialogue=dialogue.slice(-20);
      revealLatest=true;
      storeDialogue();notice='已根据本次查询结果回答，可以继续追问。';
    });
  }
  function configHTML() {
    const c=current() || {}, tools=c.tools || {}, api=c.api || {}, kind=c.type || 'mcp';
    const modeOptions=values=>values.map(([v,label])=>`<option value="${v}" ${v===(c.authMode||'bearer')?'selected':''}>${label}</option>`).join('');
    return `<details class="ix-config" ${data.markets.length?'':'open'}><summary>接入与管理数据源（MCP / API Key）</summary><p class="ix-muted">两种接入方式任选。配置属于当前账户，密钥只在服务端使用，重启后需重新填写；长期配置方式见接入说明。</p><form data-ix-form="config" autocomplete="off"><div class="ix-fields"><label>数据源名称<input name="name" value="${esc(c.name||'')}" placeholder="选填，默认使用服务商名称" maxlength="60" ${kind==='mcp'?'required':''}></label><label>接入方式<select name="type" data-ix-type><option value="mcp" ${kind==='mcp'?'selected':''}>MCP 接入</option><option value="api" ${kind==='api'?'selected':''}>API Key 接入</option></select></label></div>
    <fieldset class="ix-mode-fields" data-ix-mode="mcp" ${kind==='api'?'hidden disabled':''}><div class="ix-fields"><label>金融终端<select name="mcpProvider" data-ix-mcp-provider>${[['custom','其他 MCP 服务'],['sina','新浪财经智研'],['wind','万得 Wind'],['eastmoney','东方财富妙想'],['ifind','同花顺 iFinD']].map(([v,label])=>`<option value="${v}" ${v===(c.provider||'custom')?'selected':''}>${label}</option>`).join('')}</select></label><label>MCP 服务地址<input name="url" type="url" autocomplete="off" spellcheck="false" data-lpignore="true" data-1p-ignore value="${esc(c.url||'')}" placeholder="示例：https://example.com/mcp" required></label><label>访问令牌（如需要）<input name="token" type="password" autocomplete="new-password" data-lpignore="true" data-1p-ignore placeholder="${c.id&&kind==='mcp'?'留空保留当前令牌':'示例：your-access-token（可选）'}"></label><label>认证方式<select name="mcpAuthMode"><option value="bearer" ${c.authMode!=='header'?'selected':''}>Bearer Token</option><option value="header" ${c.authMode==='header'?'selected':''}>自定义请求头（原样传入令牌）</option></select></label><label>请求头名称<input name="mcpKeyName" value="${esc(c.keyName||'X-Api-Key')}" placeholder="使用 Bearer 时无需修改"></label><label>协议版本<select name="protocolVersion">${['2025-11-25','2025-06-18','2025-03-26','2026-07-28'].map(v=>`<option ${v===(c.protocolVersion||'2025-11-25')?'selected':''}>${v}</option>`).join('')}</select></label></div><p class="ix-muted">先保存并“检查连接”。系统可自动匹配接收自然语言问题的只读接口；Wind、东方财富官方地址按专项服务分流。下面的工具映射可选，适用于需要固定参数的自定义服务。</p><datalist id="ixTools">${discovered.map(t=>`<option value="${esc(t.name)}">${esc(t.title||t.name)}</option>`).join('')}</datalist>${Object.entries(labels).map(([id,label])=>`<div class="ix-tool-row"><strong>${label}</strong><label>工具名称<input name="${id}Tool" list="ixTools" value="${esc(tools[id]?.name||'')}" placeholder="服务提供的工具名"></label><label>关键词参数名<input name="${id}Key" value="${esc(tools[id]?.queryKey??'query')}" placeholder="query / keyword / symbol"></label><details><summary>固定参数</summary><label>JSON 对象<textarea name="${id}Args" rows="2">${esc(JSON.stringify(tools[id]?.arguments||{}))}</textarea></label></details></div>`).join('')}</fieldset>
    <fieldset class="ix-mode-fields" data-ix-mode="api" ${kind!=='api'?'hidden disabled':''}><div class="ix-fields"><label>API 服务商<select name="provider" data-ix-api-provider required><option value="" ${!c.provider?'selected':''} disabled>请选择 API Key 所属服务商</option><option value="sina" ${c.provider==='sina'?'selected':''}>新浪财经智研（基础服务）</option><option value="wind" ${c.provider==='wind'?'selected':''}>万得 Wind</option><option value="eastmoney" ${c.provider==='eastmoney'?'selected':''}>东方财富妙想</option><option value="ifind" ${c.provider==='ifind'?'selected':''}>同花顺 iFinD（MCP Key 自动配置）</option><option value="alphavantage" ${c.provider==='alphavantage'?'selected':''}>Alpha Vantage（新闻、行情、标的资料）</option><option value="newsapi" ${c.provider==='newsapi'?'selected':''}>NewsAPI（新闻搜索）</option><option value="custom" ${c.provider==='custom'?'selected':''}>其他服务商（高级设置）</option></select></label><label>API Key<input name="apiKey" type="password" autocomplete="off" ${c.apiKeyConfigured?'':'required'} placeholder="${c.apiKeyConfigured?'已配置，留空保留；更换服务需重填':'填写财经数据服务商提供的密钥'}"></label></div><p class="ix-muted">选择 API Key 所属服务商，填入密钥后保存，系统会自动配置其支持的查询服务。无需逐项填写接口地址。保存后，也可以到“银行助手”直接问新闻、行情和公司资料。</p>
    <p class="ix-service-summary" data-ix-api-capabilities>${esc(providerDescriptions[c.provider]||'请先选择服务商，显示名称可以留空。')}</p><details class="ix-api-advanced" data-ix-api-advanced ${c.provider!=='custom'?'hidden':''}><summary>高级设置（自定义服务才需要）</summary><fieldset class="ix-mode-fields" data-ix-api-custom ${c.provider!=='custom'?'hidden disabled':''}><div class="ix-fields"><label>密钥传递方式<select name="authMode">${modeOptions([['bearer','Authorization: Bearer'],['header','自定义请求头'],['query','查询参数']])}</select></label><label>密钥字段名（Bearer 无需修改）<input name="keyName" value="${esc(c.keyName||'X-Api-Key')}" placeholder="X-Api-Key / api_key / token"></label></div><p class="ix-muted">只填写需要的查询接口，其余留空。按服务商文档选择 GET 或只读 POST 查询，并返回 JSON 数据。</p>${Object.entries(labels).map(([id,label])=>`<div class="ix-api-row"><h3>${label}</h3><div class="ix-fields"><label>请求方式<select name="${id}Method"><option value="GET" ${api[id]?.method!=='POST'?'selected':''}>GET 查询</option><option value="POST" ${api[id]?.method==='POST'?'selected':''}>只读 POST 查询（JSON）</option></select></label><label>HTTPS 接口地址<input name="${id}Url" type="url" value="${esc(api[id]?.url||'')}" placeholder="https://数据商提供的查询接口"></label><label>关键词 / 代码参数名<input name="${id}ApiQuery" value="${esc(api[id]?.queryKey??'q')}" placeholder="q / keyword / symbol；无需关键词可留空"></label></div><details><summary>固定参数（可选）</summary><label>JSON 对象<textarea name="${id}ApiArgs" rows="2">${esc(JSON.stringify(api[id]?.arguments||{}))}</textarea></label></details></div>`).join('')}</fieldset></details></fieldset>
    <div class="ix-actions"><button class="btn solid" type="submit">${c.id?'保存配置':'添加数据源'}</button>${c.id?'<button class="btn" type="button" data-ix-action="new">再添加一个</button><button class="btn" type="button" data-ix-action="test">检查连接</button>':''}${c.id&&!c.persistent?'<button class="btn" type="button" data-ix-action="remove">移除此数据源</button>':''}</div></form>${discovered.length?`<div class="ix-tools"><h3>发现 ${discovered.length} 个只读工具</h3>${discovered.map(t=>`<details><summary>${esc(t.name)}${t.title?' · '+esc(t.title):''}</summary><p>${esc(t.description||'')}</p><pre>${esc(JSON.stringify(t.inputSchema,null,2))}</pre></details>`).join('')}</div>`:''}</details>`;
  }
  function render() {
    const root=mount(); if(!root) return;
    const priorScroll=root.querySelector('.ix-chat-log')?.scrollTop||0;
    if(!data) {root.innerHTML='<section class="ix-panel"><h2>市场与资讯</h2><p role="status">'+esc(notice||'正在读取接入设置…')+'</p><button class="btn" data-ix-action="refresh">重新读取</button></section>';return;}
    const c=data.markets.find(s=>s.id===chatSource), available=c&&c.type!=='api'?Object.keys(labels):Object.keys(c?.api||{});
    root.innerHTML=`<section class="ix-panel"><div class="ix-heading"><div><span class="ix-eyebrow">外部数据 · 只读查询</span><h2>市场与资讯</h2><p>查新闻、看行情，再核对来源和时间。</p></div><span class="ix-badge">${data.markets.length} 个数据源</span></div><p class="ix-notice ${failed?'ix-error':''}" role="status" aria-live="polite">${esc(notice)}</p>${chatHTML()}<details class="ix-direct-query"><summary>按类型查询（可选）</summary>${data.markets.length?`<form data-ix-form="query" class="ix-query"><label>数据源<select name="service" data-ix-service>${!chatSource?'<option value="" selected>请选择共用数据源</option>':''}${data.markets.map(s=>`<option value="${esc(s.id)}" ${s.id===chatSource?'selected':''}>${esc(s.name)} · ${s.type==='api'?'API Key':'MCP'}</option>`).join('')}</select></label><label>查询内容<select name="purpose">${(available.length?available:Object.keys(labels)).map(id=>`<option value="${id}">${labels[id]}</option>`).join('')}</select></label><label class="ix-keyword">关键词或产品代码<input name="query" maxlength="200" placeholder="${c?.provider==='sina'?'例如：英伟达、NVDA、600519':c?.provider==='alphavantage'?'例如：AAPL、IBM；资料可输入名称':'例如：A 股、黄金、某只基金代码'}" required></label><button class="btn solid" ${!available.length?'disabled':''}>获取最新信息</button></form>`:''}${resultHTML()}</details>${configHTML()}</section><section class="ix-panel"><div class="ix-heading"><div><span class="ix-eyebrow">由你决定 · 前往机构确认</span><h2>连接微信、支付宝与银行</h2><p>在官方页面确认授权，凭证由机构核验。</p></div></div><div class="ix-providers">${data.authorization.map(p=>`<article><span class="ix-badge">${esc(p.status)}</span><h3>${esc(p.name)}</h3><p>${esc(p.description)}</p><button type="button" class="btn ${p.configured?'solid':''}" data-ix-auth="${p.id}" ${p.configured?'':'disabled'}>${p.configured?'前往授权 ↗':'等待配置机构应用'}</button></article>`).join('')}</div>${handoff?`<div class="ix-handoff"><p>请在机构页面核对权限。此次跳转尚未完成授权。</p><div class="ix-actions"><a class="btn solid" href="${esc(handoff.url)}">打开官方授权网页 ↗</a>${handoff.appUrl?`<a class="btn" href="${esc(handoff.appUrl)}">打开银行 App ↗</a>`:''}</div><p class="ix-muted">App 入口需要设备已安装对应应用；无法打开时，请使用官方网页。</p></div>`:''}${data.callback?`<p class="ix-muted">${esc(data.callback.message)}</p>`:''}<details class="ix-config"><summary>首次接入需要什么？</summary><p>微信网站应用需要 AppID 与已登记的回调域名；支付宝需要开放平台应用与回调地址；银行由所选机构提供授权页及 App 跳转协议。</p><p>在本机 <code>.local/integrations.json</code> 中填写机构配置，操作示例见项目文档“财经与机构接入说明”。未完成机构凭证交换前，不会显示“已连接”，也不会获取真实流水。</p></details></section>`;
    root.setAttribute('aria-busy',String(busy));
    root.querySelectorAll('button,input,select,textarea').forEach(el=>{if(busy)el.disabled=true;});
    const log=root.querySelector('.ix-chat-log');
    if(log){
      log.scrollTop=priorScroll;
      const latest=log.lastElementChild;
      if(revealLatest&&latest)log.scrollTop+=latest.getBoundingClientRect().top-log.getBoundingClientRect().top-12;
    }
    revealLatest=false;
  }
  async function run(operation, success, rerender=true) {
    if(busy || !adapter) return;
    const uid=adapter.identity(), seq=++serial; busy=true; notice='正在处理…'; failed=false;
    const status=mount()?.querySelector('[role="status"]');if(status)status.textContent=notice;
    mount()?.querySelectorAll('button').forEach(b=>{b.dataset.ixDisabled=b.disabled?'1':'0';b.disabled=true;});
    try {
      const value=await operation();
      if(seq!==serial || uid!==adapter.identity())return;
      success(value);notice=notice==='正在处理…'?'已完成。':notice;
    } catch(error) {if(seq===serial&&uid===adapter.identity()){notice=error.message||'操作未完成，请重试。';failed=true;}}
    finally {if(seq===serial&&uid===adapter.identity()){busy=false;if(rerender&&(!failed||pendingChat))render();else {const el=mount()?.querySelector('[role="status"]');if(el){el.textContent=notice;el.classList.toggle('ix-error',failed);}mount()?.querySelectorAll('button').forEach(b=>{b.disabled=b.dataset.ixDisabled==='1';delete b.dataset.ixDisabled;});}}}
  }
  async function refresh() {
    if(!adapter||!mount())return;
    const uid=adapter.identity();
    if(uid!==owner){
      ++serial;owner=uid;data=null;result=null;selected='';discovered=[];busy=false;notice='';handoff=null;
      dialogue=[];chatConversation=null;pendingChat=null;chatSource='';draftMessage='';
      pendingSelection=null;adapter.onSelection?.({sourceId:null,sourceName:uid?'正在读取…':'请先登录',available:true});
      revealLatest=false;
      try{const saved=JSON.parse(sessionStorage.getItem('tropos-market-dialogue:'+uid)||'null');
        if(saved?.conversation&&/^[A-Za-z0-9_-]{1,128}$/.test(saved.conversation.id)&&Number.isInteger(saved.conversation.version))chatConversation=saved.conversation;
        if(Array.isArray(saved?.dialogue)){dialogue=saved.dialogue.filter(r=>['user','assistant'].includes(r.role)&&typeof r.content==='string').slice(-20);revealLatest=dialogue.length>0;}
        if(saved?.pending&&typeof saved.pending.message==='string'&&/^[A-Za-z0-9_-]{1,128}$/.test(saved.pending.requestKey))pendingChat=saved.pending;
      }catch(_){}render();
    }
    if(!uid){notice='请先进入账户，再查看外部接入。';render();return;}
    await run(()=>adapter.request('/api/integrations'),value=>{adoptData(value);notice='';});
  }
  function init(value) {
    if(adapter)return;adapter=value;
    mount()?.addEventListener('input',event=>{if(event.target.matches('[data-ix-chat-input]'))draftMessage=event.target.value;});
    mount()?.addEventListener('change',event=>{
      if(event.target.matches('[data-ix-chat-source]')){if(busy){event.target.value=chatSource;return;}changeSource(event.target.value);return;}
      if(event.target.matches('[data-ix-mcp-provider]')){
        const form=event.target.form, provider=event.target.value;
        const presets={sina:{name:'新浪财经智研',url:'https://mcp.finance.sina.com.cn/mcp-http',mode:'header',header:'X-Auth-Token',tools:{news:'newsFlashList',quotes:'globalStockQuoteRealtime',products:'globalStockSearchSymbols'}},
          wind:{name:'万得 Wind',url:'https://mcp.wind.com.cn/vserver_analytics_data/mcp/',mode:'bearer',header:'Authorization',tools:{quotes:'get_financial_data',products:'get_financial_data'}},
          eastmoney:{name:'东方财富妙想',url:'https://mxapi.eastmoney.com/mxds/mcp',mode:'header',header:'em_api_key',tools:{news:'mx_finance_search_news',quotes:'mx_us_finance_data',products:'mx_us_finance_data'}},
          ifind:{name:'同花顺 iFinD',url:'https://api-mcp.51ifind.com:8643/ds-mcp-servers/hexin-ifind-ds-mcp',mode:'header',header:'Authorization',tools:{}}};
        const preset=presets[provider];if(!preset)return;
        form.elements.name.value=preset.name;form.elements.url.value=preset.url;form.elements.mcpAuthMode.value=preset.mode;form.elements.mcpKeyName.value=preset.header;
        form.elements.token.value='';
        for(const id of Object.keys(labels)){form.elements[id+'Tool'].value=preset.tools[id]||'';form.elements[id+'Key'].value=provider==='wind'?'question':'query';}
        const el=mount().querySelector('[role="status"]');el.textContent=provider==='ifind'?'已填入 iFinD 官方综合服务，填写平台 MCP Key 即可自动匹配金融查询功能。':'已填入服务预设。请填写该平台的密钥后保存，实际权限以平台返回为准。';return;
      }
      if(event.target.matches('[data-ix-service]')){if(busy){event.target.value=selected;return;}changeSource(event.target.value);return;}
      if(event.target.matches('[data-ix-type]')){
        const form=event.target.form, kind=event.target.value;
        form.querySelectorAll('[data-ix-mode]').forEach(section=>{section.hidden=section.dataset.ixMode!==kind;section.disabled=section.hidden;});
        if(form.elements?.name)form.elements.name.required=kind==='mcp';
      }
      if(event.target.matches('[data-ix-api-provider]')){
        const form=event.target.form, custom=form.querySelector('[data-ix-api-custom]');custom.hidden=event.target.value!=='custom';custom.disabled=custom.hidden;
        form.querySelector('[data-ix-api-advanced]').hidden=custom.hidden;
        form.querySelector('[data-ix-api-capabilities]').textContent=providerDescriptions[event.target.value]||'';
      }
    });
    mount()?.addEventListener('submit',event=>{
      const form=event.target.closest('[data-ix-form]');if(!form)return;event.preventDefault();if(busy||!form.reportValidity())return;
      if(form.dataset.ixForm==='chat'){
        if(pendingChat)return;
        chatSource=form.elements.chatSource.value;sendChat(form.elements.message.value.trim());return;
      }
      if(form.dataset.ixForm==='query'){
        const body={purpose:form.elements.purpose.value,query:form.elements.query.value.trim()};
        run(()=>adapter.request(`/api/integrations/markets/${encodeURIComponent(chatSource)}/query`,{method:'POST',body}),v=>{result=v;notice='已获取来源服务返回的信息。';});
      }else{
        try{
          const kind=form.elements.type.value, body={id:selected||undefined,name:form.elements.name.value.trim(),type:kind};
          if(kind==='api'){
            Object.assign(body,{provider:form.elements.provider.value,apiKey:form.elements.apiKey.value});
            if(body.provider==='custom'){
              Object.assign(body,{authMode:form.elements.authMode.value,keyName:form.elements.keyName.value.trim(),api:{}});
              for(const id of Object.keys(labels)){const url=form.elements[id+'Url'].value.trim();if(url)body.api[id]={url,method:form.elements[id+'Method'].value,queryKey:form.elements[id+'ApiQuery'].value.trim(),arguments:JSON.parse(form.elements[id+'ApiArgs'].value||'{}')};}
            }
          }else{
            const tools={};for(const id of Object.keys(labels)){const name=form.elements[id+'Tool'].value.trim();if(name)tools[id]={name,queryKey:form.elements[id+'Key'].value.trim(),arguments:JSON.parse(form.elements[id+'Args'].value||'{}')};}
            Object.assign(body,{url:form.elements.url.value.trim(),token:form.elements.token.value,provider:form.elements.mcpProvider.value,authMode:form.elements.mcpAuthMode.value,keyName:form.elements.mcpKeyName.value.trim(),protocolVersion:form.elements.protocolVersion.value,tools});
          }
          run(()=>adapter.request('/api/integrations/markets',{method:'POST',body}),v=>{adoptData(v);selected=v.markets.find(s=>s.id===body.id)?.id||v.markets[v.markets.length-1].id;result=null;discovered=[];notice=kind==='api'?'API 数据源已保存，可以检查连接或输入关键词查询。':'MCP 服务已保存。请检查连接，并配置要使用的只读工具。';});
        }catch(_){const el=mount().querySelector('[role="status"]');el.textContent='固定参数需填写有效的 JSON 对象，例如 {}。';el.classList.add('ix-error');}
      }
    });
    mount()?.addEventListener('click',event=>{
      const button=event.target.closest('button');if(!button||busy)return;
      const action=button.dataset.ixAction;
      if(button.dataset.ixQuestion){draftMessage=button.dataset.ixQuestion;render();return;}
      if(action==='chat-retry'){if(pendingChat)sendChat(pendingChat.message);return;}
      if(action==='chat-new'){dialogue=[];chatConversation=null;pendingChat=null;draftMessage='';notice='已开始新的财经话题。';storeDialogue();render();return;}
      if(action==='refresh'){refresh();return;}
      if(action==='new'){selected='';result=null;discovered=[];render();return;}
      if(action==='test'){
        if(current()?.type==='api'&&!['wind','eastmoney','sina','ifind'].includes(current()?.provider)){
          const purpose=Object.keys(current().api||{})[0];
          const query=mount().querySelector('[data-ix-form="query"] [name="query"]')?.value?.trim() || (['alphavantage','sina'].includes(current().provider)||purpose==='quotes'?'AAPL':'finance');
          run(()=>adapter.request(`/api/integrations/markets/${encodeURIComponent(selected)}/query`,{method:'POST',body:{purpose,query}}),v=>{result=v;notice='API 已响应，试查结果已显示在上方，请核对服务商返回内容。';});
        }else run(()=>adapter.request(`/api/integrations/markets/${encodeURIComponent(selected)}/tools`,{method:'POST',body:{}}),v=>{discovered=v.tools;notice=`发现 ${v.tools.length} 个只读接口，实际数据权限以查询结果为准。`+(v.unavailable?.length?' 部分模块未完成连接：'+v.unavailable.map(x=>x.domain+'（'+x.reason+'）').join('；'):'');});
      }
      if(action==='remove'&&confirm('移除当前账户的这个数据源？'))run(()=>adapter.request(`/api/integrations/markets/${encodeURIComponent(selected)}`,{method:'DELETE',body:{}}),v=>{adoptData(v);selected=v.markets[0]?.id||'';result=null;discovered=[];notice='服务已移除。';});
      if(button.dataset.ixAuth){
        const p=data.authorization.find(p=>p.id===button.dataset.ixAuth);
        if(!p?.configured||!confirm(`即将前往${p.name}的机构页面。请在机构页面核对权限后授权；此次跳转不代表已连接账户。是否继续？`))return;
        run(()=>adapter.request('/api/integrations/authorization/'+p.id,{method:'POST',body:{confirmation:true}}),v=>{
          const url=safeURL(v.url);if(!url)throw new Error('机构授权地址无效。');
          handoff={...v,url};notice='授权入口已准备好。请选择官方网页，或使用机构配置的 App 跳转入口。';
        });
      }
    });
  }
  window.TroposIntegrationsUI={init,refresh,ready:()=>pendingSelection||Promise.resolve()};
})();
