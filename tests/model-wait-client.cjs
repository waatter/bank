'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'../assets/backend-client.js'),'utf8');
test('assistant and model tests have no browser timer; ordinary operations retain their deadline',async()=>{
  const calls=[],timers=[],context=vm.createContext({window:{},sessionStorage:{getItem:()=>null,setItem(){}},
    AbortSignal:{timeout:ms=>{timers.push(ms);return {ms};}},
    fetch:async(url,options)=>{calls.push({url,options});return {ok:true,json:async()=>({ok:true})};}});
  vm.runInContext(source,context);const client=new context.window.TroposSandboxClient();
  for(const url of ['/api/agent','/api/integrations/chat','/api/model-center/personal/providers/kimi/test','/api/model-center/providers/deepseek/test']){
    await client.request(url,{method:'POST',body:{},authenticated:false});
    assert.ok(!Object.hasOwn(calls.at(-1).options,'signal'));
  }
  assert.equal(timers.length,0);
  await client.request('/api/health',{authenticated:false});
  assert.equal(calls.at(-1).options.signal.ms,65000);
  await client.request('/api/proposals/original/confirm',{method:'POST',authenticated:false});
  assert.equal(calls.at(-1).options.signal.ms,65000);
});
