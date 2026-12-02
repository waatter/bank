'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs'),path=require('node:path');
const script=fs.readFileSync(path.join(__dirname,'../assets/market-report-ui.js'),'utf8');
function renderer(){const window={};vm.runInContext(script,vm.createContext({window,URL,Set}));return window.TroposMarketReport;}
function research(markdown){return {status:'ok',report:{title:'行业研究',synthesis:'model',markdown,
  sources:[{id:'R1',provider:'测试终端',query:'行业行情',fetchedAt:'2026-11-27',summary:'已核对的报价资料',urls:['https://news.example/source']} ]}};}

test('semantic multi-direction reports preserve late citations beyond the old twelve-source cap',()=>{
  const data=research('最后一个研究方向的依据。[R18]');
  data.report.sources=Array.from({length:18},(_,i)=>({id:`R${i+1}`,provider:'测试终端',query:`方向${i+1}`,summary:'实际查询数据'}));
  const html=renderer().render(data);
  assert.match(html,/href="#market-report-\d+-R18"/);
  assert.match(html,/id="market-report-\d+-R18"/);
  assert.match(html,/依据本次 18 项查询/);
});

test('full-result downloads use opaque local references and show escaped module receipts',()=>{
  const data=research('事实。[R1]');
  Object.assign(data.report.sources[0],{resultRef:'safe_reference-123',metricResultRef:'https://evil.example/token',previewTruncated:true,
    toolOutcomes:[{tool:'get_fund_performance',status:'error',reason:'<script>bad()</script>'}]});
  const html=renderer().render(data);
  assert.match(html,/data-mr-result="safe_reference-123"/);
  assert.ok(!html.includes('data-mr-result="https:'));assert.ok(!html.includes('<script>'));
  assert.match(html,/get_fund_performance/);assert.match(html,/约 30 分钟/);assert.match(html,/（节选）/);
});
test('report renders logical sections, emphasis, tables and clickable real citations',()=>{
  const ui=renderer(),html=ui.render(research('## 一、结论\n**样本分化**，依据查询资料。[R1]\n\n## 二、最新行情\n| 代码 | 价格 |\n| --- | --- |\n| TEST | 100 |\n\n- 需核对估值。[R1]'));
  assert.match(html,/<h2>行业研究<\/h2>/);assert.match(html,/<h3>一、结论<\/h3>/);assert.match(html,/<strong>样本分化<\/strong>/);
  assert.match(html,/<table>/);assert.match(html,/<td>100<\/td>/);assert.match(html,/href="#market-report-\d+-R1"/);
  assert.match(html,/参考来源/);assert.match(html,/依据本次 1 项查询/);assert.match(html,/https:\/\/news.example\/source/);
});
test('model HTML and table values stay escaped; unrelated links cannot become sources',()=>{
  const html=renderer().render(research('## <img src=x onerror=alert(1)>\n| 代码 | 内容 |\n| --- | --- |\n| TEST | <script>alert(1)</script> |\n\n[伪造来源](https://evil.example/) [真实来源](https://news.example/source) [R99]'));
  assert.ok(!html.includes('<img'));assert.ok(!html.includes('<script>'));assert.match(html,/&lt;script&gt;/);
  assert.ok(!html.includes('href="https://evil.example/"'));assert.match(html,/>真实来源 ↗<\/a>/);assert.ok(!html.includes('-R99"'));
});
test('source anchors are unique between banking and finance report instances',()=>{
  const ui=renderer(),a=ui.render(research('结论。[R1]')),b=ui.render(research('结论。[R1]'));
  assert.notEqual(a.match(/id="(market-report-\d+-R1)"/)[1],b.match(/id="(market-report-\d+-R1)"/)[1]);
});
test('credentials in URL userinfo and non-HTTPS source links are not rendered',()=>{
  const data=research('事实。[R1]');data.report.sources[0].urls=['https://user:secret@private.example','javascript:alert(1)','http://legacy.example'];
  const html=renderer().render(data);assert.ok(!html.includes('href="http'));assert.ok(!html.includes('javascript:'));assert.ok(!html.includes('user:secret'));
});
test('model failure notice stays visible above factual report',()=>{
  const data=research('## 结论\n实际数据。[R1]');data.report.synthesis='facts';data.synthesisNotice='本次模型解读未完成，已保留真实数据。';
  const html=renderer().render(data);assert.match(html,/数据与基础分析/);assert.match(html,/本次模型解读未完成/);
});

test('coverage disclosure distinguishes missing and unrequested fields and escapes labels',()=>{
  const data=research('事实。[R1]');data.coverageSummary=[{label:'估值 PE',status:'已取得',detail:'2/3 个样本'},
    {label:'产品费率',status:'未查询',detail:'快速档未安排专项查询'},
    {label:'<script>bad()</script>',status:'未取得',detail:'待补齐'}];
  const html=renderer().render(data);
  assert.match(html,/本轮信息覆盖/);assert.match(html,/产品费率/);assert.match(html,/未查询/);
  assert.match(html,/&lt;script&gt;/);assert.ok(!html.includes('<script>'));
});
test('both assistants load and use the same report renderer',()=>{
  const root=path.join(__dirname,'..'),html=fs.readFileSync(path.join(root,'demo.html'),'utf8');
  assert.ok(html.indexOf('assets/market-report-ui.js')<html.indexOf('assets/demo.js'));
  for(const file of ['assets/demo.js','assets/integrations-ui.js'])assert.match(fs.readFileSync(path.join(root,file),'utf8'),/TroposMarketReport\.render\(research\)/);
});
test('ordinary DeepSeek replies also render paragraphs, headings, emphasis and tables safely',()=>{
  const html=renderer().format('先给结论。\n\n## 一、分析\n**关键依据**\n\n| 指标 | 数值 |\n| --- | --- |\n| 测试 | 100 |\n\n- 注意来源\n<script>bad()</script>');
  assert.match(html,/<h3>一、分析<\/h3>/);assert.match(html,/<strong>关键依据<\/strong>/);
  assert.match(html,/<table>/);assert.match(html,/<ul>/);assert.match(html,/&lt;script&gt;/);
  assert.ok(!html.includes('<script>'));assert.ok(!html.includes('参考来源'));
});
test('failed synthesis is labelled attempted instead of never called',()=>{
  const source=fs.readFileSync(path.join(__dirname,'../assets/demo.js'),'utf8');
  const begin=source.indexOf('function updateAssistantModelStatus('),end=source.indexOf('\nfunction ',begin+1);
  const node={textContent:''},context=vm.createContext({state:{},$:()=>node});
  vm.runInContext(source.slice(begin,end),context);
  context.updateAssistantModelStatus(null,{label:'DeepSeek',model:'deepseek-flash',usedForThisMessage:false,attemptedForThisMessage:true});
  assert.match(node.textContent,/已尝试调用，解读未完成/);assert.ok(!node.textContent.includes('本次未调用'));
  context.updateAssistantModelStatus(null,{label:'DeepSeek',usedForThisMessage:true,attemptedForThisMessage:true});
  assert.match(node.textContent,/本次已调用/);
});
test('retrieval history remains visible for model reports and escapes source text',()=>{
  const data=research('## 结论\n已取得数据。[R1]');
  data.searchAttempts=[{source:'测试终端',query:'美国半导体',status:'empty',reason:'未命中'},
                       {source:'测试终端',query:'费城半导体指数<script>',status:'data'}];
  const html=renderer().render(data);
  assert.match(html,/查看检索过程（2 次）/);assert.match(html,/已取得数据/);
  assert.match(html,/费城半导体指数&lt;script&gt;/);assert.ok(!html.includes('<script>'));
});
