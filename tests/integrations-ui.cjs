'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs'),path=require('node:path');
const code=fs.readFileSync(path.join(__dirname,'../assets/integrations-ui.js'),'utf8');
const status=name=>({markets:name?[{id:'market',name,url:'https://market.example/mcp',tools:{}}]:[],authorization:[{id:'wechat',name:'微信',configured:false,status:'待配置',description:'机构授权'}]});
const deferred=()=>{let resolve;const promise=new Promise(r=>resolve=r);return {resolve,promise};};
function harness(request){
  let uid='A';const handlers={},notice={textContent:'',classList:{toggle(){}}};
  const root={innerHTML:'',addEventListener:(name,fn)=>{handlers[name]=fn;},setAttribute(){},querySelector:()=>notice,querySelectorAll:()=>[]};
  const selections=[],window={},context=vm.createContext({window,document:{getElementById:()=>root},URL,Set,Date,JSON,confirm:()=>true});
  vm.runInContext(code,context);
  window.TroposIntegrationsUI.init({identity:()=>uid,request,onSelection:value=>selections.push(value)});
  return {ui:window.TroposIntegrationsUI,root,handlers,selections,select:value=>{uid=value;}};
}
test('unconfigured services show an honest empty state and escape source names',async()=>{
  const h=harness(async()=>status('终端 <script>alert(1)</script>'));
  await h.ui.refresh();assert.ok(h.root.innerHTML.includes('&lt;script&gt;'));assert.ok(!h.root.innerHTML.includes('<script>'));
  assert.match(h.root.innerHTML,/待配置/);assert.match(h.root.innerHTML,/等待配置机构应用/);assert.match(h.root.innerHTML,/来源与获取时间/);
});
test('account switch removes previous configuration before the next response arrives',async()=>{
  const wait=deferred();let n=0;const h=harness(()=>++n===1?Promise.resolve(status('A 的私人终端')):wait.promise);
  await h.ui.refresh();assert.match(h.root.innerHTML,/A 的私人终端/);
  h.select('B');const pending=h.ui.refresh();assert.ok(!h.root.innerHTML.includes('A 的私人终端'));
  wait.resolve(status('B 的终端'));await pending;assert.match(h.root.innerHTML,/B 的终端/);
});
test('a late response from the prior account cannot overwrite current market sources',async()=>{
  const a=deferred(),b=deferred();let n=0;const h=harness(()=>++n===1?a.promise:b.promise);
  const first=h.ui.refresh();h.select('B');const second=h.ui.refresh();
  b.resolve(status('当前 B'));await second;a.resolve(status('旧 A'));await first;
  assert.match(h.root.innerHTML,/当前 B/);assert.ok(!h.root.innerHTML.includes('旧 A'));
});
test('API sources expose API query types and keep MCP settings inactive',async()=>{
  const value={markets:[{id:'api-news',name:'新闻 API',type:'api',provider:'newsapi',apiKeyConfigured:true,authMode:'header',keyName:'X-Api-Key',api:{news:{url:'https://newsapi.org/v2/everything',queryKey:'q',arguments:{}}}}],authorization:[]};
  const h=harness(async()=>value);await h.ui.refresh();
  assert.match(h.root.innerHTML,/API Key 接入/);assert.match(h.root.innerHTML,/data-ix-mode="mcp" hidden disabled/);
  assert.match(h.root.innerHTML,/财经新闻/);assert.match(h.root.innerHTML,/已配置，留空保留/);assert.match(h.root.innerHTML,/NewsAPI（新闻搜索）/);
});
test('switching the connection mode toggles fieldsets without discarding typed values',async()=>{
  const h=harness(async()=>status(null));await h.ui.refresh();
  const sections=[{dataset:{ixMode:'mcp'},hidden:false,disabled:false},{dataset:{ixMode:'api'},hidden:true,disabled:true}];
  const form={querySelectorAll:()=>sections};const before=h.root.innerHTML;
  h.handlers.change({target:{matches:s=>s==='[data-ix-type]',value:'api',form}});
  assert.equal(sections[0].disabled,true);assert.equal(sections[1].disabled,false);assert.equal(h.root.innerHTML,before);
});
test('saving an API preset sends only API credentials and does not require MCP tool fields',async()=>{
  const requests=[];const h=harness(async(url,options)=>{requests.push({url,options});return options?{markets:[{id:'new-api',name:'财经新闻',type:'api',provider:'newsapi',apiKeyConfigured:true,api:{news:{url:'https://newsapi.org/v2/everything'}}}],authorization:[]}:status(null);});
  await h.ui.refresh();
  const form={dataset:{ixForm:'config'},reportValidity:()=>true,elements:{type:{value:'api'},name:{value:'财经新闻'},provider:{value:'newsapi'},apiKey:{value:'PRIVATE_API_KEY'}}};
  form.closest=()=>form;h.handlers.submit({target:form,preventDefault(){}});await new Promise(setImmediate);
  const body=requests[1].options.body;
  assert.equal(body.type,'api');assert.equal(body.provider,'newsapi');assert.equal(body.apiKey,'PRIVATE_API_KEY');
  assert.ok(!('token' in body));assert.ok(!('tools' in body));assert.ok(!('protocolVersion' in body));assert.ok(!h.root.innerHTML.includes('PRIVATE_API_KEY'));
});
test('API setup defaults to automatic provider matching with custom details hidden',async()=>{
  const h=harness(async()=>status(null));await h.ui.refresh();
  assert.match(h.root.innerHTML,/请选择 API Key 所属服务商/);assert.match(h.root.innerHTML,/Alpha Vantage（新闻、行情、标的资料）/);
  assert.match(h.root.innerHTML,/data-ix-api-advanced hidden/);assert.match(h.root.innerHTML,/高级设置（自定义服务才需要）/);
  assert.match(h.root.innerHTML,/无需逐项填写接口地址/);
});

test('market dialogue asks a full question and continues the returned conversation',async()=>{
  const requests=[];
  const h=harness(async(url,options)=>{if(!options)return status('新浪');requests.push({url,body:options.body});return {reply:'查询结果 <unsafe>',conversation:{id:'research-chat',version:requests.length},marketResearch:{status:'ok',entries:[{provider:'新浪',query:'SOXX',fetchedAt:'2026-11-26',summary:'真实依据',quote:{name:'半导体 ETF',symbol:'SOXX',price:100,changePercent:1,asOf:'2026-11-26'}}]}};});
  await h.ui.refresh();assert.match(h.root.innerHTML,/直接问财经问题/);assert.match(h.root.innerHTML,/美国半导体市场行情如何/);
  const submit=async message=>{const form={dataset:{ixForm:'chat'},reportValidity:()=>true,elements:{message:{value:message},chatSource:{value:'market'}}};form.closest=()=>form;h.handlers.submit({target:form,preventDefault(){}});await new Promise(setImmediate);};
  await submit('美国半导体市场行情如何');
  assert.equal(requests[0].url,'/api/integrations/chat');assert.equal(requests[0].body.message,'美国半导体市场行情如何');
  assert.deepEqual(Array.from(requests[0].body.sourceIds),['market']);assert.match(h.root.innerHTML,/&lt;unsafe&gt;/);assert.ok(!h.root.innerHTML.includes('<unsafe>'));
  assert.match(h.root.innerHTML,/<table>/);assert.match(h.root.innerHTML,/查看来源与查询依据/);
  await submit('这个行业有哪些风险');assert.equal(requests[1].body.conversationId,'research-chat');assert.equal(requests[1].body.conversationVersion,1);
  assert.notEqual(requests[1].body.requestKey,requests[0].body.requestKey);
});

test('uncertain research retry reuses the original question and request key',async()=>{
  const bodies=[];let attempts=0;
  const h=harness(async(url,options)=>{if(!options)return status('新浪');bodies.push(options.body);if(++attempts===1)throw new Error('连接中断');return {reply:'恢复结果',conversation:{id:'research-retry',version:1}};});
  await h.ui.refresh();
  const form={dataset:{ixForm:'chat'},reportValidity:()=>true,elements:{message:{value:'美国半导体市场行情如何'},chatSource:{value:''}}};form.closest=()=>form;
  h.handlers.submit({target:form,preventDefault(){}});await new Promise(setImmediate);assert.match(h.root.innerHTML,/重试本次提问/);
  const button={dataset:{ixAction:'chat-retry'}};h.handlers.click({target:{closest:()=>button}});await new Promise(setImmediate);
  assert.equal(bodies[1].requestKey,bodies[0].requestKey);assert.equal(bodies[1].message,bodies[0].message);
  assert.match(h.root.innerHTML,/恢复结果/);assert.ok(!h.root.innerHTML.includes('重试本次提问'));
});

test('late dialogue result from the previous account cannot appear in the current account',async()=>{
  const delayed=deferred();const h=harness(async(url,options)=>options?delayed.promise:status('当前数据源'));
  await h.ui.refresh();const form={dataset:{ixForm:'chat'},reportValidity:()=>true,elements:{message:{value:'美国半导体市场行情如何'},chatSource:{value:''}}};form.closest=()=>form;
  h.handlers.submit({target:form,preventDefault(){}});h.select('B');await h.ui.refresh();
  delayed.resolve({reply:'A 的旧回答',conversation:{id:'old-a',version:1}});await new Promise(setImmediate);
  assert.ok(!h.root.innerHTML.includes('A 的旧回答'));assert.ok(!h.root.innerHTML.includes('美国半导体市场行情如何</p>'));
});

test('terminal choices support named MCP profiles and API presets with custom read POST',async()=>{
  const h=harness(async()=>status(null));await h.ui.refresh();
  for(const name of ['万得 Wind','东方财富妙想','同花顺 iFinD'])assert.ok(h.root.innerHTML.includes(name));
  assert.match(h.root.innerHTML,/data-ix-mcp-provider/);assert.match(h.root.innerHTML,/自定义请求头/);assert.match(h.root.innerHTML,/只读 POST 查询/);
});

test('iFinD key-only save uses automatic preset without requiring custom API fields',async()=>{
  const requests=[];
  const h=harness(async(url,options)=>{requests.push({url,options});return options?{markets:[{id:'ifind',name:'同花顺 iFinD',provider:'ifind',type:'api',apiKeyConfigured:true,api:{news:{},quotes:{},products:{}}}],authorization:[]}:status(null);});
  await h.ui.refresh();
  assert.match(h.root.innerHTML,/iFinD（MCP Key 自动配置）/);
  const form={dataset:{ixForm:'config'},reportValidity:()=>true,elements:{type:{value:'api'},name:{value:''},provider:{value:'ifind'},apiKey:{value:'PRIVATE_IFIND_KEY'}}};
  form.closest=()=>form;h.handlers.submit({target:form,preventDefault(){}});await new Promise(setImmediate);
  const body=requests[1].options.body;
  assert.equal(body.provider,'ifind');assert.ok(!('api' in body));assert.ok(!('keyName' in body));
  assert.ok(!h.root.innerHTML.includes('PRIVATE_IFIND_KEY'));assert.match(h.root.innerHTML,/data-ix-api-advanced hidden/);
});

test('common source changes persist to the server and notify the banking assistant',async()=>{
  const requests=[];
  const value={markets:[{id:'wind',name:'Wind',type:'api',provider:'wind',api:{news:{},quotes:{},products:{}}},
    {id:'em',name:'东方财富',type:'api',provider:'eastmoney',api:{news:{},quotes:{},products:{}}}],authorization:[],
    selection:{sourceId:'wind',sourceName:'Wind',available:true,version:1}};
  const h=harness(async(url,options)=>{if(options){requests.push({url,body:options.body});return {...value,selection:{sourceId:options.body.sourceId,sourceName:options.body.sourceId==='em'?'东方财富':'自动匹配',available:true,version:2}};}return value;});
  await h.ui.refresh();assert.equal(h.selections.at(-1).sourceId,'wind');
  h.handlers.change({target:{matches:s=>s==='[data-ix-chat-source]',value:'em'}});await new Promise(setImmediate);
  assert.equal(requests[0].url,'/api/integrations/selection');assert.equal(requests[0].body.sourceId,'em');
  assert.equal(h.selections.at(-1).sourceId,'em');assert.match(h.root.innerHTML,/银行助手已同步/);
  assert.match(h.root.innerHTML,/<option value="em" selected>/);
  h.handlers.change({target:{matches:s=>s==='[data-ix-service]',value:'wind'}});await new Promise(setImmediate);
  assert.equal(requests[1].body.sourceId,'wind');assert.equal(h.selections.at(-1).sourceId,'wind');
});

test('a failed source switch keeps the previous shared selection',async()=>{
  const value={...status('Wind'),selection:{sourceId:'market',sourceName:'Wind',available:true,version:1}};
  const h=harness(async(url,options)=>{if(options)throw new Error('切换未完成');return value;});
  await h.ui.refresh();
  const before=h.selections.length;
  h.handlers.change({target:{matches:s=>s==='[data-ix-chat-source]',value:'missing'}});await new Promise(setImmediate);
  assert.equal(h.selections.at(-1).sourceId,'market');assert.equal(h.selections.length,before);
});

test('expired source is omitted from the dropdown without changing the shared preference',async()=>{
  const value={...status('Other'),selection:{sourceId:'old-wind',sourceName:'Wind',available:false,version:2}};
  const h=harness(async()=>value);await h.ui.refresh();
  assert.doesNotMatch(h.root.innerHTML,/Wind（需重新接入）/);assert.equal(h.selections.at(-1).sourceId,'old-wind');
});

test('banking readiness waits for the shared selection to be committed',async()=>{
  const delayed=deferred();
  const value={...status('Wind'),selection:{sourceId:'market',sourceName:'Wind',available:true,version:1}};
  const h=harness(async(url,options)=>options?delayed.promise:value);await h.ui.refresh();
  h.handlers.change({target:{matches:s=>s==='[data-ix-chat-source]',value:''}});
  let ready=false;const wait=h.ui.ready().then(()=>{ready=true;});await new Promise(setImmediate);assert.equal(ready,false);
  delayed.resolve({...value,selection:{sourceId:null,sourceName:'自动匹配',available:true,version:2}});
  await wait;assert.equal(ready,true);assert.equal(h.selections.at(-1).sourceId,null);
});

test('an old account selection response cannot change the new account source indicator',async()=>{
  const delayed=deferred();let reads=0;
  const h=harness(async(url,options)=>options?delayed.promise:{...status(++reads===1?'A source':'B source'),selection:{sourceId:'market',sourceName:reads===1?'A source':'B source',available:true}});
  await h.ui.refresh();h.handlers.change({target:{matches:s=>s==='[data-ix-chat-source]',value:''}});
  h.select('B');await h.ui.refresh();
  delayed.resolve({...status('A secret source'),selection:{sourceId:'old-a',sourceName:'A secret source',available:true}});
  await new Promise(setImmediate);assert.equal(h.selections.at(-1).sourceName,'B source');assert.ok(!h.root.innerHTML.includes('A secret source'));
});
