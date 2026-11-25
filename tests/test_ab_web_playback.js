// Synthetic DOM checks for web items in the A/B runtime page (player/ab/release/player_local.html).
// Proves: no fallback image during normal web playback, duration-based advance,
// timeout/unavailable/blocked handling without a fallback, optional fallback only
// after a failure, and a mixed web/image/video rotation. No network, no browser.
const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
const path = require('node:path');

class Node {
  constructor(tag) {
    this.tagName = tag.toUpperCase(); this.children = []; this.style = {}; this.listeners = {};
    this.classList = {add() {}}; this.contentWindow = {}; this.attributes = {};
  }
  appendChild(node) { node.parent = this; this.children.push(node); }
  insertBefore(node) { this.appendChild(node); }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter(n => n !== this); this.parent = null; }
  setAttribute(name, value) { this.attributes[name] = value; }
  removeAttribute(name) { delete this.attributes[name]; }
  addEventListener(name, fn) { (this.listeners[name] ??= []).push(fn); }
  dispatch(name) { for (const fn of this.listeners[name] || []) fn(); }
  load() {} pause() {} play() { return Promise.resolve(); }
  get firstChild() { return null; }
  querySelectorAll(tag) {
    return this.children.flatMap(n => [...(n.tagName === tag.toUpperCase() ? [n] : []), ...n.querySelectorAll(tag)]);
  }
}

function boot() {
  const stage = new Node('div'), timers = new Map(), listeners = new Map(), fixed = new Map(), created = [];
  let id = 0;
  const probe = {mode: 'accessible'};
  const eventTarget = {addEventListener: (n, fn) => listeners.set(n, fn), removeEventListener: n => listeners.delete(n)};
  const element = name => name === 'stage' ? stage : (fixed.get(name) ?? fixed.set(name, new Node('div')).get(name));
  const context = vm.createContext({
    Date, URL, URLSearchParams, AbortController, location: {search: ''}, getComputedStyle: () => ({objectFit: 'contain'}),
    document: {...eventTarget, body: new Node('body'), getElementById: element,
      createElement: tag => { const node = new Node(tag); created.push(node); return node; }},
    window: eventTarget,
    Image: class extends Node { constructor() { super('img'); this.naturalWidth = 10; this.naturalHeight = 10; }
      set src(v) { this._src = v; queueMicrotask(() => this.onload?.()); } get src() { return this._src; } },
    setTimeout: (fn, delay) => { const token = ++id; timers.set(token, {fn, delay}); return token; },
    clearTimeout: token => timers.delete(token), setInterval() {},
    fetch: async url => {
      if (String(url).startsWith('/web-probe')) {
        if (probe.mode === 'hang') return new Promise(() => {});
        if (probe.mode === 'network') throw new Error('offline');
        return {ok: true, json: async () => ({status: probe.mode, url: 'http://dashboard.invalid/'})};
      }
      return {ok: true, json: async () => ({})};
    },
  });
  let script = fs.readFileSync(path.join(__dirname, '../player/ab/release/player_local.html'), 'utf8').match(/<script>([\s\S]*?)<\/script>/)[1];
  script = script.replace('    init();',
    '    globalThis.lab={set:s=>{state=s;currentIndex=0;renderCurrent();},next:nextItem,status:()=>renderState,index:()=>currentIndex};');
  vm.runInContext(script, context);
  const fire = delay => {
    const entry = [...timers.entries()].find(([, t]) => t.delay === delay);
    assert.ok(entry, `timer ${delay} ms esperado; existentes: ${[...timers.values()].map(t => t.delay)}`);
    timers.delete(entry[0]); entry[1].fn();
  };
  return {context, stage, timers, listeners, probe, fire, message: element('message'),
    lastVideo: () => created.filter(n => n.tagName === 'VIDEO').at(-1),
    imgs: () => stage.querySelectorAll('img'), frames: () => stage.querySelectorAll('iframe')};
}

const flush = () => new Promise(resolve => setImmediate(resolve));
const web = (extra = {}) => ({id: 1, duration_sec: 4, content: {content_type: 'web', url: null, web_url: 'http://dashboard.invalid/', web_timeout: 1, ...extra}});
const image = {id: 2, duration_sec: 5, content: {content_type: 'image', url: '/media/image.png'}};
const video = {id: 3, duration_sec: 10, content: {content_type: 'video', url: '/media/video.mp4'}};
const delays = t => [...t.values()].map(x => x.delay).sort((a, b) => a - b);

(async () => {
  // 1. Normal playback without fallback, then mixed rotation web -> image -> video -> web.
  {
    const p = boot();
    p.context.lab.set({playlist: [web(), image, video]});
    assert.equal(p.imgs().length, 0, 'nenhuma imagem enquanto a página carrega');
    await flush();
    const frame = p.frames()[0];
    assert.ok(frame, 'iframe criado para a URL');
    assert.equal(p.imgs().length, 0, 'sem contingência durante o carregamento');
    frame.onload();
    assert.equal(p.context.lab.status(), 'web_display_started');
    assert.equal(frame.style.visibility, 'visible');
    assert.equal(p.imgs().length, 0, 'sem contingência durante a reprodução normal');
    assert.deepEqual(delays(p.timers), [4000], 'somente a duração do item permanece agendada');
    p.fire(4000); await flush();                       // duração da URL -> imagem
    assert.equal(p.context.lab.index(), 1);
    assert.equal(p.context.lab.status(), 'visible');
    assert.equal(p.frames().length, 0);
    assert.equal(p.listeners.has('message'), false); assert.equal(p.listeners.has('securitypolicyviolation'), false);
    p.fire(5000); await flush();                       // duração da imagem -> vídeo
    assert.equal(p.context.lab.index(), 2);
    // The video is placed on stage only after loadeddata; drive the created element.
    const clip = p.lastVideo();
    assert.ok(clip, 'elemento <video> criado');
    clip.dispatch('loadeddata'); await flush();
    assert.equal(p.stage.querySelectorAll('video').length, 1, 'vídeo no stage');
    clip.dispatch('playing');
    assert.equal(p.context.lab.status(), 'visible');
    clip.dispatch('ended'); await flush();             // fim do vídeo -> volta para a URL
    assert.equal(p.context.lab.index(), 0);
    assert.ok(p.frames()[0], 'URL exibida novamente no ciclo seguinte');
    assert.equal(p.imgs().length, 0);
  }

  // 2. Load timeout without fallback: no image, early advance to the next item.
  {
    const p = boot();
    p.context.lab.set({playlist: [web(), image]}); await flush();
    p.fire(1000);                                      // web_timeout = 1 s (carga da página)
    assert.equal(p.context.lab.status(), 'web_timeout');
    assert.equal(p.frames().length, 0); assert.equal(p.imgs().length, 0);
    assert.deepEqual(delays(p.timers), [2000], 'avanço antecipado, sem esperar a duração inteira');
    p.fire(2000); await flush();
    assert.equal(p.context.lab.index(), 1); assert.equal(p.context.lab.status(), 'visible');
  }

  // 3. Site unavailable, probe network failure and frame blocked: same handling.
  for (const [mode, expected] of [['unavailable', 'web_unavailable'], ['network', 'web_unavailable'], ['blocked', 'web_blocked']]) {
    const p = boot(); p.probe.mode = mode;
    p.context.lab.set({playlist: [web(), image]}); await flush();
    assert.equal(p.context.lab.status(), expected, mode);
    assert.equal(p.frames().length, 0); assert.equal(p.imgs().length, 0, `${mode}: sem contingência exigida`);
    p.fire(2000); await flush();
    assert.equal(p.context.lab.index(), 1, `${mode}: playlist continua`);
  }

  // 4. CSP frame-src violation after the frame was inserted.
  {
    const p = boot();
    p.context.lab.set({playlist: [web(), image]}); await flush();
    p.listeners.get('securitypolicyviolation')({violatedDirective: 'frame-src'});
    assert.equal(p.context.lab.status(), 'web_blocked'); assert.equal(p.imgs().length, 0);
    p.fire(2000); await flush(); assert.equal(p.context.lab.index(), 1);
  }

  // 5. Probe that never answers is bounded (web_timeout + 5 s) and does not hang the playlist.
  {
    const p = boot(); p.probe.mode = 'hang';
    p.context.lab.set({playlist: [web(), image]}); await flush();
    p.fire(6000);
    assert.equal(p.context.lab.status(), 'web_timeout');
    p.fire(2000); await flush(); assert.equal(p.context.lab.index(), 1);
  }

  // 6. Single web item failing: neutral message, retried at the end of its duration (no fast loop).
  {
    const p = boot(); p.probe.mode = 'unavailable';
    p.context.lab.set({playlist: [web()]}); await flush();
    assert.equal(p.context.lab.status(), 'web_unavailable');
    assert.equal(p.message.style.display, 'flex');
    assert.equal(p.message.textContent, 'Página indisponível no momento.');
    assert.deepEqual(delays(p.timers), [4000], 'sem loop rápido de erro');
    p.probe.mode = 'accessible'; p.fire(4000); await flush();
    assert.ok(p.frames()[0], 'nova tentativa ao fim da duração');
    assert.equal(p.message.style.display, 'flex', 'mensagem segue na tela enquanto a nova tentativa carrega');
    p.frames()[0].onload();
    assert.equal(p.message.style.display, 'none', 'mensagem some quando a página carrega');
  }

  // 7. Optional fallback (existing playlists): never shown before or during normal playback,
  //    shown only after a failure, for the rest of the duration.
  {
    const p = boot();
    p.context.lab.set({playlist: [web({url: '/media/fallback.png'}), image]}); await flush();
    assert.equal(p.imgs().length, 0, 'contingência não aparece durante o carregamento');
    p.frames()[0].onload();
    assert.equal(p.imgs().length, 0, 'contingência não aparece durante a reprodução');
    p.fire(4000); await flush();
    p.context.lab.set({playlist: [web({url: '/media/fallback.png'}), image]}); await flush();
    p.fire(1000);
    assert.equal(p.context.lab.status(), 'web_timeout');
    assert.equal(p.imgs().length, 1, 'contingência exibida somente após a falha');
    assert.deepEqual(delays(p.timers), [4000], 'com contingência, a duração configurada é mantida');
  }

  // 8. No black gap (Raspberry Pi, 24/11/2026): the previous item stays on screen while the
  //    page loads hidden, and leaves only when the page is shown; it never stays behind it.
  {
    const p = boot();
    p.context.lab.set({playlist: [image, web()]}); await flush();
    assert.equal(p.imgs().length, 1, 'imagem do item anterior em exibição');
    p.fire(5000); await flush();                       // imagem -> URL
    assert.equal(p.context.lab.index(), 1);
    const frame = p.frames()[0];
    assert.ok(frame, 'iframe da URL criado');
    assert.equal(p.imgs().length, 1, 'imagem anterior segue na tela enquanto a página carrega');
    assert.equal(frame.parent.style.visibility, 'hidden', 'página carrega oculta');
    frame.onload();
    assert.equal(frame.parent.style.visibility, 'visible');
    assert.equal(p.imgs().length, 0, 'imagem anterior removida quando a página aparece');
  }

  // 8b. Page -> image and page -> video: the page stays until the next item is ready.
  {
    const p = boot();
    p.context.lab.set({playlist: [web(), video, web(), image]}); await flush();
    p.frames()[0].onload();
    p.fire(4000); await flush();                       // URL -> vídeo
    assert.equal(p.frames().length, 1, 'página segue na tela até o vídeo ter dados');
    p.lastVideo().dispatch('loadeddata'); await flush();
    assert.equal(p.frames().length, 0, 'página sai quando o vídeo entra');
    assert.equal(p.stage.querySelectorAll('video').length, 1);
    p.lastVideo().dispatch('ended'); await flush();    // vídeo -> URL
    assert.equal(p.stage.querySelectorAll('video').length, 1, 'último quadro do vídeo segue enquanto a página carrega');
    p.frames()[0].onload();
    assert.equal(p.stage.querySelectorAll('video').length, 0, 'vídeo sai quando a página aparece');
    p.fire(4000); await flush();                       // URL -> imagem (carregada e decodificada)
    assert.equal(p.frames().length, 0); assert.equal(p.imgs().length, 1);
    assert.equal(p.listeners.has('securitypolicyviolation'), false, 'listener da página removido');
  }

  // 8d. Video -> image: the image takes the screen only after decode(), never as a black frame.
  {
    const p = boot();
    let decoded;
    p.context.Image.prototype.decode = () => new Promise(resolve => { decoded = resolve; });
    p.context.lab.set({playlist: [video, image]}); await flush();
    p.lastVideo().dispatch('loadeddata'); await flush();
    p.lastVideo().dispatch('ended'); await flush();    // vídeo -> imagem
    assert.equal(p.imgs().length, 0, 'imagem ainda decodificando fora da tela');
    assert.equal(p.stage.querySelectorAll('video').length, 1, 'último quadro do vídeo segue na tela');
    decoded(); await flush();
    assert.equal(p.imgs().length, 1); assert.equal(p.stage.querySelectorAll('video').length, 0);
    assert.equal(p.context.lab.status(), 'visible');
  }

  // 8c. Failure without fallback in a playlist: the previous item stays until the early advance.
  {
    const p = boot();
    p.context.lab.set({playlist: [image, web()]}); await flush();
    p.probe.mode = 'unavailable';
    p.fire(5000); await flush();                       // imagem -> URL indisponível
    assert.equal(p.context.lab.status(), 'web_unavailable');
    assert.equal(p.imgs().length, 1, 'sem tela preta: item anterior até o avanço antecipado');
    assert.equal(p.message.style.display, 'none');
    p.fire(2000); await flush();
    assert.equal(p.context.lab.index(), 0); assert.equal(p.imgs().length, 1);
  }

  // 9. iframe error event: same no-fallback handling as other failures.
  {
    const p = boot();
    p.context.lab.set({playlist: [web(), image]}); await flush();
    p.frames()[0].onerror();
    assert.equal(p.context.lab.status(), 'web_error');
    assert.equal(p.frames().length, 0); assert.equal(p.imgs().length, 0);
    p.fire(2000); await flush(); assert.equal(p.context.lab.index(), 1);
  }

  // 10. Playlist change while the page is loading: frame, listeners and timers released.
  {
    const p = boot();
    p.context.lab.set({playlist: [web(), image]}); await flush();
    assert.ok(p.listeners.has('securitypolicyviolation'));
    p.context.lab.set({playlist: [image]}); await flush();
    assert.equal(p.frames().length, 0, 'iframe removido na troca de playlist');
    assert.equal(p.listeners.has('securitypolicyviolation'), false, 'listener removido');
    assert.deepEqual(delays(p.timers), [5000], 'timers da URL anterior descartados');
    assert.equal(p.context.lab.status(), 'visible');
  }

  // 11. Recovery: a failed page is retried on the next rotation and then displays normally.
  {
    const p = boot(); p.probe.mode = 'unavailable';
    p.context.lab.set({playlist: [web(), image]}); await flush();
    assert.equal(p.context.lab.status(), 'web_unavailable');
    p.fire(2000); await flush();                       // avanço antecipado -> imagem
    p.probe.mode = 'accessible';
    p.fire(5000); await flush();                       // imagem -> URL de novo
    assert.equal(p.context.lab.index(), 0);
    p.frames()[0].onload();
    assert.equal(p.context.lab.status(), 'web_display_started');
    assert.equal(p.imgs().length, 0);
  }

  console.log('PASS A/B web playback: no fallback during playback, duration advance, timeout/unavailable/blocked/error, single item, optional fallback, mixed web/image/video, no black gap between items, playlist change cleanup, retry recovery');
})().catch(error => { console.error(error); process.exitCode = 1; });
