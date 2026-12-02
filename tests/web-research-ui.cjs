'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs'),path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'../assets/demo.js'),'utf8');
const start=source.indexOf('function webResearchText('),end=source.indexOf('function financialAdviceHTML(',start);
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const context=vm.createContext({URL,Date,esc});vm.runInContext(source.slice(start,end),context);
const render=snippet=>context.webResearchHTML({status:'ok',provider:'DeepSeek Search',searchedAt:'2026-12-01T08:56:36Z',notice:'网页摘要用于本次回答。',sources:[{id:'R1',title:'生日礼物参考',url:'https://example.com/article',source:'example.com',snippet}]});
test('HTML and encoded HTML snippets become plain readable text without executable markup',()=>{
 const html=render('&lt;p class=&quot;ql-block&quot;&gt;作者：小明&lt;/p&gt;<p>生日参考 &amp; 购买要点</p><script>alert(1)</script><img src=x onerror=bad()>');
 assert.match(html,/作者：小明 生日参考 &amp; 购买要点/);
 for(const text of ['ql-block','<script','<img','onerror','alert(1)','&lt;p'])assert.ok(!html.includes(text));
});
test('long excerpts remain available behind an accessible native disclosure',()=>{
 const html=render('内容与注意事项。'.repeat(100));
 assert.match(html,/class="web-source-card"/);assert.match(html,/展开完整摘要/);assert.match(html,/<details class="web-source-more">/);
 assert.ok(html.match(/class="web-source-excerpt">([^<]*)/)[1].length<=181);
 assert.ok(html.match(/class="web-source-full">([^<]*)/)[1].length>180);
});
test('unsafe source links are not clickable and valid links retain their source labels',()=>{
 const html=context.webResearchHTML({status:'ok',sources:[{title:'不可信地址',url:'javascript:alert(1)',snippet:'原文'},{title:'带凭据地址',url:'https://user:secret@example.com',snippet:'原文'}]});
 assert.ok(!html.includes('href='));assert.ok(!html.includes('user:secret'));
 assert.match(render('短摘要'),/href="https:\/\/example.com\/article"/);
});
test('search metadata uses readable local time and headings without nested layout tables',()=>{
 const html=render('短摘要');assert.match(html,/2026\/12\/01 16:56/);assert.match(html,/1 条来源/);
 assert.match(html,/class="web-source-heading"/);assert.ok(!html.includes('<table'));
 assert.ok(!html.includes('展开完整摘要'));
});
test('missing results preserve an honest unavailable state',()=>{
 assert.match(context.webResearchHTML({status:'unavailable',message:'服务暂不可用'}),/服务暂不可用/);
 assert.match(context.webResearchHTML({status:'ok',sources:[]}),/本次未返回可展示的网页来源/);
});
