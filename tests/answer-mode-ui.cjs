'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const source=fs.readFileSync(require('node:path').join(__dirname,'../assets/demo.js'),'utf8');

function harness(blockedStorage=false){
  const inputs=[{value:'model'},{value:'finance'}],depths=[{value:'fast'},{value:'deep'}],hint={},bar={},depthControl={},depthHint={},listeners={},saved=new Map();
  const context=vm.createContext({Map,bankAPI:{userId:'account-a'},state:{persona:'A',chatBusy:false},
    sessionStorage:{getItem:key=>{if(blockedStorage)throw Error('blocked');return saved.get(key);},
      setItem:(key,value)=>{if(blockedStorage)throw Error('blocked');saved.set(key,value);}},
    $:id=>({'#assistantAnswerModeHint':hint,'#assistantMarketBar':bar,'#assistantResearchDepth':depthControl,'#assistantResearchDepthHint':depthHint}[id]),
    document:{querySelectorAll:selector=>selector.includes('assistantResearchDepth')?depths:inputs,addEventListener:(event,fn)=>{listeners[event]=fn;}}});
  const start=source.indexOf('const assistantAnswerModes='),end=source.indexOf('async function serverAgentReply',start);
  assert.ok(start>0&&end>start);
  vm.runInContext(source.slice(start,end),context);
  const update=()=>vm.runInContext('updateAssistantAnswerMode()',context);
  const choose=value=>listeners.change({target:{name:'assistantAnswerMode',value}});
  const chooseDepth=value=>listeners.change({target:{name:'assistantResearchDepth',value}});
  return {context,inputs,depths,hint,bar,depthControl,depthHint,saved,update,choose,chooseDepth};
}

test('choice hides financial provider, scopes preference by account and locks while sending',()=>{
  const h=harness();h.update();
  assert.equal(h.inputs[1].checked,true);assert.equal(h.bar.hidden,false);
  h.choose('model');
  assert.equal(h.inputs[0].checked,true);assert.equal(h.bar.hidden,true);
  assert.match(h.hint.textContent,/不调用已接入的财经来源/);
  h.context.bankAPI.userId='account-b';h.update();
  assert.equal(h.inputs[1].checked,true);assert.equal(h.bar.hidden,false);
  h.context.bankAPI.userId='account-a';h.context.state.chatBusy=true;h.update();
  assert.ok(h.inputs.every(input=>input.disabled));
  h.choose('finance');assert.equal(h.inputs[0].checked,true);
});

test('choice still works when browser storage is unavailable',()=>{
  const h=harness(true);h.choose('model');h.update();
  assert.equal(h.inputs[0].checked,true);assert.equal(h.bar.hidden,true);
});

test('research depth defaults to fast, is account scoped and follows answer mode visibility',()=>{
  const h=harness();h.update();assert.equal(h.depths[0].checked,true);
  h.chooseDepth('deep');assert.equal(h.depths[1].checked,true);assert.match(h.depthHint.textContent,/等待时间可能较长/);
  h.context.bankAPI.userId='account-b';h.update();assert.equal(h.depths[0].checked,true);
  h.context.bankAPI.userId='account-a';h.choose('model');assert.equal(h.depthControl.hidden,true);
  h.choose('finance');assert.equal(h.depthControl.hidden,false);assert.equal(h.depths[1].checked,true);
  h.context.state.chatBusy=true;h.update();h.chooseDepth('fast');assert.equal(h.depths[1].checked,true);
  assert.ok(h.depths.every(input=>input.disabled));
});
