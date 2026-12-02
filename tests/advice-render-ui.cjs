'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs'),path=require('node:path');
const root=path.join(__dirname,'..'),script=fs.readFileSync(path.join(root,'assets/demo.js'),'utf8');
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function render(nativeModelAnswer){
 const window={},context=vm.createContext({window,esc,URL,Date,Set,money:v=>'¥'+v});
 vm.runInContext(fs.readFileSync(path.join(root,'assets/market-report-ui.js'),'utf8'),context);
 vm.runInContext(script.slice(script.indexOf('function webResearchText('),script.indexOf('function marketResearchHTML(')),context);
 return context.financialAdviceHTML({nativeModelAnswer,title:'生日安排',recommendedBudget:500,safeCap:600,summary:'方案摘要',budgetBasis:'保留必要账单',
  modelNarrative:'## 安排建议\n先看**预算和路线**。\n\n| 时段 | 安排 |\n| --- | --- |\n| 晚间 | 散步 |\n\n- 下雨时改为室内。\n<script>bad()</script>',
  steps:[{title:'餐饮',detail:'核对价格',amount:300,service:'life'}],warnings:['营业时间待核实'],source:'DeepSeek',followUp:'补充人数'});
}
test('native model answer renders headings, emphasis, tables and lists safely',()=>{
 const html=render(true);assert.match(html,/<h3>安排建议<\/h3>/);assert.match(html,/<strong>预算和路线<\/strong>/);
 assert.match(html,/<table>/);assert.match(html,/<ul>/);assert.ok(!html.includes('<script>'));assert.match(html,/&lt;script&gt;/);
});
test('server budget reference is collapsed while the complete model answer remains visible',()=>{
 const html=render(true);assert.match(html,/<details class="advice-server-plan"><summary>/);
 assert.match(html,/服务端参考预算/);assert.ok(html.indexOf('模型完整回答')<html.indexOf('advice-server-plan'));
 assert.ok(!html.includes('<details class="advice-server-plan" open'));
});
test('structured plans retain their original visible steps',()=>{
 const html=render(false);assert.ok(!html.includes('advice-server-plan'));assert.match(html,/<small>建议预算<\/small>/);
 assert.match(html,/<ol><li>/);
});
