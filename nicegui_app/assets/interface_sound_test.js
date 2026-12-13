// Engine doubles only: these do not establish browser autoplay or listening quality.
import {createInterfaceSound} from './interface_sound.js';

const assert = value => { if (!value) throw new Error('Semantic sound contract failed'); };
const scope = 'a'.repeat(64), documentId = 'b'.repeat(32);
const recipes = {
  success: {priority: 10, cooldownMs: 600, tones: [[392, 0, .13, .052], [494, .085, .13, .052]]},
  warning: {priority: 20, cooldownMs: 1200, tones: [[392, 0, .115, .048]]},
  error: {priority: 25, cooldownMs: 1500, tones: [[330, 0, .125, .042]]},
};
function target() {
  const listeners = new Map();
  return {
    addEventListener(name, callback) { const values = listeners.get(name) || []; values.push(callback); listeners.set(name, values); },
    removeEventListener(name, callback) { listeners.set(name, (listeners.get(name) || []).filter(x => x !== callback)); },
    fire(name, event = {}) { for (const callback of [...(listeners.get(name) || [])]) callback(event); },
    listenerCount() { return [...listeners.values()].reduce((n, v) => n + v.length, 0); },
  };
}
function storage(values = new Map(), blocked = false) {
  return {values, getItem(k) { if (blocked) throw new Error('unavailable'); return values.get(k) ?? null; },
    setItem(k,v) { if (blocked) throw new Error('unavailable'); values.set(k,v); }};
}
function fixture(options = {}) {
  const cookies = options.cookies || new Map();
  const doc = Object.assign(target(), {hidden: false, querySelectorAll: () => []});
  Object.defineProperty(doc, 'cookie', {
    get() { if (options.blocked) throw new Error('unavailable'); return [...cookies].map(([k,v])=>k+'='+v).join('; '); },
    set(value) { if (options.blocked) throw new Error('unavailable'); const pair=value.split(';')[0], at=pair.indexOf('='); cookies.set(pair.slice(0,at),pair.slice(at+1)); },
  });
  let now = 100000, created = 0, resolveResume = null;
  const nodes = [], contexts = [], played = [], channels = [];
  class Context {
    constructor() { if (options.unavailable) throw new Error('no audio'); created++; this.state=options.suspended?'suspended':'running'; this.currentTime=0; contexts.push(this); }
    createPeriodicWave() { if (options.decodeFailure) throw new Error('wave failure'); return {}; }
    createOscillator() {
      if (options.nodeFailure) throw new Error('node failure');
      const node=Object.assign(target(), {stops:0, disconnects:0, frequency:{setValueAtTime() {}}, setPeriodicWave() {},
        connect() {return this;}, start() {this.started=true;}, stop() {this.stops++;}, disconnect() {this.disconnects++;}});
      nodes.push(node); return node;
    }
    createGain() { return {gain:{setValueAtTime() {},linearRampToValueAtTime() {},exponentialRampToValueAtTime() {}},connect() {return this;},disconnect() {}}; }
    resume() { if (options.resumeFailure) return Promise.reject(new Error('resume failure'));
      return new Promise(resolve => {resolveResume=()=>{this.state='running';resolve();};}); }
    suspend() {this.state='suspended';return Promise.resolve();}
    close() {this.state='closed';return Promise.resolve();}
  }
  const host=Object.assign(target(), {document:doc,Date:{now:()=>now},performance:{now:()=>now},
    location:{protocol:'https:'},localStorage:options.localStorage || storage(undefined,options.blocked),
    sessionStorage:options.sessionStorage || storage(undefined,options.blocked),AudioContext:Context,
    CustomEvent:class {constructor(name, data) {this.type=name;this.detail=data.detail;}},
    dispatchEvent(event) {played.push(event.detail.kind);},
    BroadcastChannel: class {constructor(name) {this.name=name;Object.assign(this,target());channels.push(this);}
      postMessage(message) {this.lastMessage=message;} close() {this.closed=true;}}});
  const engine=createInterfaceSound({scope:options.scope||scope,documentId,recipes,initial:{}},host);
  return {engine,host,doc,cookies,nodes,played,contexts,channels,created:()=>created,tick(n=2000) {now+=n;},
    resolve() {resolveResume?.();},gesture() {doc.fire('pointerdown',{type:'pointerdown',isTrusted:true});},
    event(id='operation-1') {return {id,at:now,documentId};}, enable() {engine.set('sound_feedback',true);}};
}

Deno.test('effects are off on arrival; enabling and ordinary gestures are silent', () => {
  const f=fixture(); assert(!f.engine.read().sound_feedback && f.created()===0);
  f.gesture(); assert(f.created()===0);
  assert(!f.engine.play('success',f.event()));
  f.enable(); assert(f.played.length===0 && f.created()===0);
  f.gesture(); assert(f.created()===1 && f.played.length===0);
  assert(f.engine.play('success',f.event('fresh')) && f.played.length===1);
});
Deno.test('explicit sample obeys mute, volume and trusted activation', () => {
  const f=fixture(); assert(!f.engine.sample({type:'click',isTrusted:true}));
  f.enable(); assert(!f.engine.sample({type:'click',isTrusted:false}));
  assert(f.created()===0); f.engine.set('sound_volume',0); f.gesture(); assert(f.created()===0);
  f.engine.set('sound_volume',.35); assert(f.engine.sample({type:'click',isTrusted:true}));
  assert(f.played.join(',')==='success');
});
Deno.test('muting cancels every scheduled source immediately and stays silent', () => {
  const f=fixture(); f.enable(); f.gesture(); assert(f.engine.play('success',f.event()));
  const stops=f.nodes.map(n=>n.stops); f.engine.set('sound_feedback',false);
  assert(f.nodes.every((n,i)=>n.stops>stops[i] && n.disconnects>0));
  f.tick(); f.enable(); assert(f.played.length===1);
  assert(!f.engine.play('success',f.event()) && f.played.length===1);
});
Deno.test('a deliberate same-account choice survives a new document', () => {
  const f=fixture(); f.enable(); f.engine.set('sound_volume',.21);
  const g=fixture({cookies:f.cookies,localStorage:f.host.localStorage});
  assert(g.engine.read().sound_feedback && g.engine.read().sound_volume===.21);
  assert(g.created()===0 && g.played.length===0);
});
Deno.test('account change does not inherit opt-in and blocks the old tab', () => {
  const f=fixture(); f.enable(); f.gesture();
  const g=fixture({scope:'c'.repeat(64),cookies:f.cookies,localStorage:f.host.localStorage});
  assert(!g.engine.read().sound_feedback); assert(!f.engine.play('success',f.event()));
  f.host.fire('storage',{key:'sy-sound-current-owner-v1',newValue:'c'.repeat(64)});
  assert(!f.engine.set('sound_feedback',true));
});
Deno.test('same-origin mute event stops the other document without replay', () => {
  const f=fixture(); f.enable(); f.gesture(); assert(f.engine.play('success',f.event()));
  f.host.fire('storage',{key:'sy-sound-preferences-v1:'+scope,
    newValue:JSON.stringify({version:1,scope,sound_feedback:false,sound_volume:.35})});
  assert(!f.engine.read().sound_feedback && f.nodes.every(n=>n.disconnects>0));
  f.tick(); assert(!f.engine.play('success',f.event('new')));
});
Deno.test('preference channel honors scoped mute and ignores another account', () => {
  const f=fixture();f.enable();f.gesture();assert(f.engine.play('success',f.event()));
  const channel=f.channels.find(c=>c.name==='sy-sound-preferences-v1');
  channel.fire('message',{data:{type:'preference',scope:'c'.repeat(64),value:{}}});
  assert(f.engine.read().sound_feedback);
  channel.fire('message',{data:{type:'preference',scope,value:{version:1,scope,sound_feedback:false,sound_volume:.35}}});
  assert(!f.engine.read().sound_feedback && f.nodes.every(n=>n.disconnects>0));
});
Deno.test('corrupt scoped preferences fail quiet and an explicit new choice can work', () => {
  const f=fixture(); f.cookies.set('sy-sound-preferences-v1',encodeURIComponent('{broken'));
  assert(!f.engine.read().sound_feedback); f.enable(); f.gesture(); assert(f.engine.play('success',f.event()));
});
Deno.test('blocked persistence retains a quiet in-document choice without identity transfer', () => {
  const f=fixture({blocked:true}); f.enable(); f.gesture();
  // Without a provable shared owner marker effects fail quiet; workflows still run.
  assert(f.engine.read().sound_feedback && !f.engine.play('success',f.event()));
  assert(!fixture({blocked:true}).engine.read().sound_feedback);
});
Deno.test('resume completion never plays old outcomes', async () => {
  const f=fixture({suspended:true}); f.enable(); f.gesture();
  assert(!f.engine.play('success',f.event())); f.resolve(); await Promise.resolve();
  assert(f.played.length===0); assert(!f.engine.play('success',f.event()));
  f.tick(); assert(f.engine.play('success',f.event('fresh')));
});
Deno.test('hidden document consumes outcomes and never queues them on return', () => {
  const f=fixture(); f.enable(); f.gesture(); f.doc.hidden=true; f.doc.fire('visibilitychange');
  assert(!f.engine.play('success',f.event())); f.doc.hidden=false; assert(f.played.length===0);
  assert(!f.engine.play('success',f.event()));
});
Deno.test('invalid, stale and prior-document events cannot play', () => {
  const f=fixture(); f.enable(); f.gesture(); const event=f.event(); f.tick();
  for (const [kind,packet] of [['unknown',f.event()],['success',event],['success',{...f.event(),documentId:'d'.repeat(32)}],
    ['success',{...f.event(),at:NaN}]]) assert(!f.engine.play(kind,packet));
  assert(f.played.length===0);
});
Deno.test('rapid outcomes obey cooldowns and priority/concurrency without a queue', () => {
  const f=fixture(); f.enable(); f.gesture(); assert(f.engine.play('success',f.event('one')));
  f.tick(200); assert(!f.engine.play('success',f.event('two')));
  assert(f.engine.play('warning',f.event('attention'))); f.tick(200);
  assert(f.engine.play('error',f.event('failed'))); assert(f.nodes[0].disconnects>0);
  f.tick(); assert(f.played.length===3); assert(!f.engine.play('success',f.event('two')));
});
Deno.test('callbacks and engine remounts cannot replay a handled operation', () => {
  const f=fixture(); f.enable(); f.gesture(); assert(f.engine.play('success',f.event())); f.engine.dispose();
  const g=fixture({cookies:f.cookies,localStorage:f.host.localStorage,sessionStorage:f.host.sessionStorage}); g.gesture();
  assert(!g.engine.play('success',g.event()) && g.played.length===0);
});
Deno.test('corrupt or full dedup ledger suppresses outcomes rather than evicting them', () => {
  for (const value of ['{broken',JSON.stringify(Array.from({length:256},(_,i)=>'op'+i)),JSON.stringify(['repeat','repeat'])]) {
    const s=storage(); s.setItem('sy-sound-handled-v1:'+documentId,value);
    const f=fixture({sessionStorage:s}); f.enable(); f.gesture(); assert(!f.engine.play('success',f.event()));
  }
});
Deno.test('unavailable audio, rejected resume and wave/node failure stay supplementary', async () => {
  for (const options of [{unavailable:true},{decodeFailure:true},{nodeFailure:true},{suspended:true,resumeFailure:true}]) {
    const f=fixture(options); f.enable(); f.gesture(); assert(!f.engine.play('success',f.event()));
    f.engine.set('sound_feedback',false); f.engine.dispose();
    assert(f.contexts.every(c=>c.state==='closed'));
  }
  await Promise.resolve();
});
Deno.test('logout and page disposal cancel owned sources and remove listeners', () => {
  const f=fixture(); f.enable(); f.gesture(); assert(f.engine.play('success',f.event())); f.engine.accountExit();
  assert(f.nodes.every(n=>n.disconnects>0) && !f.engine.set('sound_feedback',true));
  f.host.fire('pagehide'); assert(f.doc.listenerCount()===0 && f.host.listenerCount()===0);
  assert(f.contexts.every(c=>c.state==='closed'));
  assert(f.channels.every(c=>c.closed));
});
Deno.test('ended sources disconnect without changing music or producing another cue', () => {
  const f=fixture(); f.enable(); f.gesture(); assert(f.engine.play('success',f.event()));
  for (const node of f.nodes) node.fire('ended');
  assert(f.nodes.every(n=>n.disconnects>0) && f.played.length===1);
});
