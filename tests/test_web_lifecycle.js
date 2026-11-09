// Synthetic DOM lifecycle only. This does not certify Firefox or video decoding.
const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
const path = require('node:path');
class Node {
  constructor(tag) { this.tagName=tag.toUpperCase(); this.children=[]; this.style={}; this.classList={add(){}}; this.contentWindow={}; }
  appendChild(node) { node.parent=this; this.children.push(node); }
  insertBefore(node) { this.appendChild(node); }
  remove() { if(this.parent) this.parent.children=this.parent.children.filter(n=>n!==this); this.parent=null; }
  setAttribute() {}
  querySelectorAll(tag) { return this.children.flatMap(n=>[...(n.tagName===tag.toUpperCase()?[n]:[]),...n.querySelectorAll(tag)]); }
}
const stage=new Node('div'), timers=new Map(), listeners=new Map(); let id=0, probeStatus='accessible';
const eventTarget={addEventListener:(name,fn)=>listeners.set(name,fn), removeEventListener:name=>listeners.delete(name)};
const context=vm.createContext({Date,URL,URLSearchParams,AbortController,location:{search:''},getComputedStyle:()=>({objectFit:'contain'}),
  document:{...eventTarget,body:new Node('body'),getElementById:name=>name==='stage'?stage:new Node('div'),createElement:tag=>new Node(tag)},
  window:eventTarget,Image:class extends Node {constructor(){super('img');this.naturalWidth=10;this.naturalHeight=10;}set src(v){this._src=v;queueMicrotask(()=>this.onload?.());}},
  setTimeout:(fn,delay)=>{const token=++id;timers.set(token,{fn,delay});return token;},clearTimeout:token=>timers.delete(token),setInterval(){},
  fetch:async url=>({ok:true,json:async()=>({status:probeStatus,url:'http://dashboard.invalid/'})})});
let script=fs.readFileSync(path.join(__dirname,'../player/player_local.html'),'utf8').match(/<script>([\s\S]*?)<\/script>/)[1];
script=script.replace('    init();','    globalThis.lab={set:s=>{state=s;currentIndex=0;renderCurrent();},next:nextItem,status:()=>renderState};');
vm.runInContext(script,context);
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const fixture={playlist:[{id:1,duration_sec:4,content:{content_type:'web',url:'/media/fallback.png',web_url:'http://dashboard.invalid/',web_timeout:1}},
  {id:2,duration_sec:4,content:{content_type:'image',url:'/media/image.png'}}]};
(async()=>{
  context.lab.set(fixture);await flush();
  const frame=stage.querySelectorAll('iframe')[0];assert.ok(frame);frame.onload();
  assert.equal(context.lab.status(),'web_display_started');
  // No handshake is required: load cancels the loading timeout and reveals the frame.
  assert.equal(frame.style.visibility,'visible');
  assert.equal([...timers.values()].some(t=>t.delay===1000),false);
  listeners.get('message')({source:{},origin:'http://dashboard.invalid',data:{type:'digital-signage-ready'}});
  assert.equal(context.lab.status(),'web_display_started');
  listeners.get('message')({source:frame.contentWindow,origin:'http://dashboard.invalid',data:{type:'digital-signage-ready'}});
  assert.equal(context.lab.status(),'web_confirmed');
  const late=frame.onload;
  context.lab.next();await flush();late();
  assert.equal(stage.querySelectorAll('iframe').length,0);
  assert.equal(context.lab.status(),'visible');
  assert.equal(listeners.has('message'),false);assert.equal(listeners.has('securitypolicyviolation'),false);
  context.lab.set(fixture);await flush();
  [...timers.values()].find(t=>t.delay===1000).fn();
  assert.equal(context.lab.status(),'web_timeout');assert.equal(stage.querySelectorAll('iframe').length,0);
  context.lab.next();await flush();
  probeStatus='unavailable';context.lab.set(fixture);await flush();
  assert.equal(context.lab.status(),'web_unavailable');assert.equal(stage.querySelectorAll('iframe').length,0);
  context.lab.next();await flush();
  assert.equal(timers.size,1);
  console.log('PASS synthetic web lifecycle, readiness, timeout, fallback and callback cleanup');
})().catch(error=>{console.error(error);process.exitCode=1;});
