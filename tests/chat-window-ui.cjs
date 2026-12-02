'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const source=fs.readFileSync(require('node:path').join(__dirname,'../assets/chat-ui.js'),'utf8');
const component=source.slice(source.indexOf('/* Change only the chat layout;'));

function setup(saved){
  const nodes={},storage=new Map(saved?[['tropos-chat-window-size',JSON.stringify(saved)]]:[]);
  function node(id,height=30){
    const listeners={},props=new Map(),classes=new Set(),attrs={};
    return nodes[id]={height,listeners,props,attrs,hidden:false,style:{setProperty:(k,v)=>props.set(k,v)},
      classList:{add:c=>classes.add(c),remove:c=>classes.delete(c),toggle:(c,on)=>on?classes.add(c):classes.delete(c),contains:c=>classes.has(c)},
      addEventListener:(name,fn)=>{listeners[name]=fn;},setAttribute:(k,v)=>{attrs[k]=v;},
      getBoundingClientRect:()=>({height:props.has('--chat-height')?parseFloat(props.get('--chat-height')):height,width:672}),
      scrollIntoView(){},focus(){},setPointerCapture(){},hasPointerCapture:()=>false,
      fire(name,extra={}){listeners[name]?.({preventDefault(){},...extra});}};
  }
  const panel=node('assistantChatWindow',900),workspace=node('assistantWorkspace');
  workspace.getBoundingClientRect=()=>({width:1200});
  const log=node('chatLog');Object.assign(log,{scrollHeight:6000,clientHeight:300,scrollTop:350,innerHTML:'existing long dialogue'});
  const settings=node('chatWindowSettings',300);settings.open=true;
  settings.getBoundingClientRect=()=>({height:settings.open?300:30});
  const expand=node('chatWindowExpand'),reset=node('chatWindowReset'),handle=node('chatWindowResize');
  panel.children=[node('heading',90),settings,log,node('composer',70),node('footer',50)];
  const document={getElementById:id=>nodes[id],addEventListener:(name,fn)=>{document[name]=fn;}};
  const window={innerWidth:1400,innerHeight:900,addEventListener(){}};
  vm.runInNewContext(component,{document,window,getComputedStyle:()=>({marginTop:'0',marginBottom:'0'}),
    sessionStorage:{getItem:key=>storage.get(key)||null,setItem:(key,value)=>storage.set(key,value)},
    fetch:()=>{throw Error('resizing must never request data');}});
  return {panel,workspace,log,settings,expand,reset,handle,document,storage};
}

test('drag adjusts width and height without replacing messages or moving older reading position',()=>{
  const h=setup();h.handle.fire('pointerdown',{button:0,pointerId:1,clientX:672,clientY:900});
  h.handle.fire('pointermove',{pointerId:1,clientX:792,clientY:1100});
  h.handle.fire('pointerup',{pointerId:1});
  assert.equal(parseFloat(h.panel.props.get('--chat-height')),1100);
  assert.ok(parseFloat(h.workspace.props.get('--chat-width'))>56);
  assert.equal(h.log.innerHTML,'existing long dialogue');assert.equal(h.log.scrollTop,350);
  assert.equal(JSON.parse(h.storage.get('tropos-chat-window-size')).height,1100);
});

test('expanded reading folds settings and Escape restores previous window',()=>{
  const h=setup();const original=h.panel.props.get('--chat-height');
  h.expand.fire('click');assert.equal(h.settings.open,false);
  assert.equal(h.workspace.classList.contains('chat-window-wide'),true);
  assert.equal(h.expand.attrs['aria-expanded'],'true');
  h.document.keydown({key:'Escape'});
  assert.equal(h.settings.open,true);assert.equal(h.workspace.classList.contains('chat-window-wide'),false);
  assert.equal(h.panel.props.get('--chat-height'),original);assert.equal(h.log.scrollTop,350);
});

test('keyboard resizing keeps a readable minimum and reset restores default dimensions',()=>{
  const h=setup();for(let i=0;i<30;i++)h.handle.fire('keydown',{key:'ArrowUp'});
  assert.ok(parseFloat(h.panel.props.get('--chat-height'))>=parseFloat(h.panel.props.get('--chat-min-height')));
  h.handle.fire('keydown',{key:'ArrowRight'});assert.ok(parseFloat(h.workspace.props.get('--chat-width'))>56);
  h.reset.fire('click');assert.equal(h.panel.props.get('--chat-height'),'900px');assert.equal(h.workspace.props.get('--chat-width'),'56%');
});

test('saved dimensions restore without restoring or sending chat content',()=>{
  const h=setup({height:1200,width:60});
  assert.equal(h.panel.props.get('--chat-height'),'1200px');assert.equal(h.workspace.props.get('--chat-width'),'60%');
  assert.deepEqual(Object.keys(JSON.parse(h.storage.get('tropos-chat-window-size'))).sort(),['height','width']);
});
