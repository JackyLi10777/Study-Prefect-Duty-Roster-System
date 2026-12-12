// Original Service Weave sound runtime. Project MIT license; no third-party audio.
export function createInterfaceSound(config, host) {
  const doc = host.document;
  const cookieKey = 'sy-sound-preferences-v1';
  const ownerKey = 'sy-sound-current-owner-v1';
  const scope = /^[a-f0-9]{64}$/.test(config.scope || '') ? config.scope : null;
  const documentId = /^[a-f0-9]{32}$/.test(config.documentId || '') ? config.documentId : null;
  const storageKey = `${cookieKey}:${scope}`;
  const ledgerKey = `sy-sound-handled-v1:${documentId}`;
  const recipes = config.recipes;
  const active = new Set();
  const seen = new Set();
  const listeners = [];
  let sessionChannel = null, preferenceChannel = null;
  let context = null, wave = null, closed = false, ownerBlocked = false;
  let volatileState = false, enabledSince = host.Date.now();
  let overflow = false, sampleNumber = 0;
  let lastCueAt = -Infinity;
  const lastKindAt = new Map();
  let memory = {version: 1, scope, sound_feedback: false, sound_volume: 0.35};
  const bounded = value => typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 1;
  const clean = value => value && value.version === 1 && value.scope === scope
    && typeof value.sound_feedback === 'boolean' && bounded(value.sound_volume)
    && Object.keys(value).length === 4 ? {...value} : null;
  const parse = raw => {
    if (typeof raw !== 'string' || raw.length > 1024) return null;
    try { return clean(JSON.parse(raw)); } catch { return null; }
  };
  const cookie = name => {
    try {
      const part = doc.cookie.split(';').map(value => value.trim()).find(value => value.startsWith(name+'='));
      return part ? decodeURIComponent(part.slice(name.length+1)) : null;
    } catch { return null; }
  };
  const putCookie = (name, value) => {
    try { doc.cookie = `${name}=${encodeURIComponent(value)}; Path=/; SameSite=Lax`
      + (host.location.protocol === 'https:' ? '; Secure' : '')
      + (name === cookieKey ? '; Max-Age=31536000' : ''); } catch { /* Memory remains usable. */ }
  };
  function read() {
    if (!scope) return {...memory, sound_feedback: false};
    if (volatileState) return memory;
    const raw = cookie(cookieKey);
    if (raw !== null) {
      try {
        const value = JSON.parse(raw);
        if (value.scope === scope) return (memory = clean(value) || {...memory, sound_feedback: false});
      } catch { return (memory = {...memory, sound_feedback: false}); }
    }
    try {
      const raw = host.localStorage.getItem(storageKey);
      if (raw !== null) return (memory = parse(raw) || {...memory, sound_feedback: false});
    } catch { /* This document's explicit choice can still work. */ }
    return memory;
  }
  function currentOwner() {
    try {
      const value = host.localStorage.getItem(ownerKey);
      if (value !== null) return value;
    } catch { /* Fall back to the shared cookie. */ }
    return cookie(ownerKey);
  }
  function eligible() {
    const value = read();
    return !closed && !ownerBlocked && scope && documentId && !doc.hidden
      && currentOwner() === scope && value.sound_feedback === true && value.sound_volume > 0;
  }
  function stop(entry) {
    active.delete(entry);
    for (const source of entry.sources) {
      try { source.stop(); } catch { /* Already ended or unavailable. */ }
      try { source.disconnect(); } catch { /* Audio failure stays supplementary. */ }
    }
    for (const gain of entry.gains) { try { gain.disconnect(); } catch { /* No throw. */ } }
  }
  function cancel() {
    for (const entry of [...active]) stop(entry);
  }
  function syncControls() {
    const state = read();
    for (const button of doc.querySelectorAll('[data-sy-sound-toggle]')) {
      button.setAttribute('aria-pressed', String(state.sound_feedback));
      const label = state.sound_feedback ? button.dataset.sySoundOff : button.dataset.sySoundOn;
      if (label) { button.setAttribute('aria-label', label); button.title = label; }
      const icon = button.querySelector('.q-icon');
      if (icon) {
        if (host.__syIconMotion?.setPersistentGlyph)
          host.__syIconMotion.setPersistentGlyph(button, state.sound_feedback ? 'volume_up' : 'volume_off', {animate: false});
        else icon.textContent = state.sound_feedback ? 'volume_up' : 'volume_off';
      }
      const text = button.querySelector('[data-sy-sound-state-label]');
      if (text) text.textContent = state.sound_feedback ? button.dataset.sySoundEnabled : button.dataset.sySoundDisabled;
    }
    for (const input of doc.querySelectorAll('[data-sy-sound-volume]')) input.value = String(Math.round(state.sound_volume*100));
    for (const button of doc.querySelectorAll('[data-sy-sound-preview]')) {
      button.disabled = !state.sound_feedback || state.sound_volume <= 0 || closed || ownerBlocked || !scope;
      button.setAttribute('aria-disabled', String(button.disabled));
    }
  }
  function set(name, value) {
    if (!scope || closed || ownerBlocked) return false;
    if (!(name === 'sound_feedback' && typeof value === 'boolean')
      && !(name === 'sound_volume' && bounded(value))) return false;
    memory = {...read(), [name]: value};
    volatileState = true;
    if (name === 'sound_feedback') enabledSince = host.Date.now();
    // Cancel before touching persistence or controls; muting is itself silent.
    if (!memory.sound_feedback || memory.sound_volume <= 0) cancel();
    try { host.localStorage.setItem(storageKey, JSON.stringify(memory)); } catch { /* This visit still works. */ }
    putCookie(cookieKey, JSON.stringify(memory));
    try { preferenceChannel?.postMessage({type: 'preference', scope, value: memory}); } catch {}
    syncControls();
    return true;
  }
  function accountExit() {
    ownerBlocked = true;
    cancel();
    try { host.localStorage.setItem(ownerKey, 'signed-out'); } catch { /* Cookie fallback below. */ }
    putCookie(ownerKey, 'signed-out');
    syncControls();
  }
  function unlock(event) {
    if (!event?.isTrusted || !eligible()) return;
    if (event.type === 'keydown' && !['Enter', ' '].includes(event.key)) return;
    if (event.target?.closest?.('[data-sy-sound-disable]')
      || (event.target?.closest?.('[data-sy-sound-toggle]') && read().sound_feedback)) return;
    try {
      if (!context || context.state === 'closed') {
        const Constructor = host.AudioContext || host.webkitAudioContext;
        if (!Constructor) return;
        context = new Constructor();
        const real = new Float32Array(4);
        const imag = new Float32Array([0, 1/1.26, 0.18/1.26, 0.08/1.26]);
        wave = context.createPeriodicWave(real, imag, {disableNormalization: true});
      }
      if (context.state === 'suspended') Promise.resolve(context.resume()).catch(() => {});
      // Resuming never replays a queued cue. A subsequent current event is required.
    } catch {
      try { Promise.resolve(context?.close()).catch(() => {}); } catch {}
      context = null; wave = null;
    }
  }
  function remember(id) {
    if (seen.has(id)) return false;
    if (seen.size >= 256) { overflow = true; return false; }
    seen.add(id);
    try { host.sessionStorage.setItem(ledgerKey, JSON.stringify([...seen])); } catch { /* In-document dedup remains exact. */ }
    return true;
  }
  function play(kind, event, preview = false) {
    try {
      const recipe = recipes[kind];
      if (!recipe || !event || event.documentId !== documentId || typeof event.id !== 'string'
        || !event.id || event.id.length > 128 || !Number.isFinite(event.at)
        || event.at < enabledSince || Math.abs(host.Date.now()-event.at) > 1500) return false;
      if (!preview && (!remember(event.id) || overflow)) return false;
      if (!eligible() || !context || context.state !== 'running') return false;
      const now = host.performance.now();
      if (now-lastCueAt < 180 || now-(lastKindAt.get(kind) ?? -Infinity) < recipe.cooldownMs) return false;
      if (active.size >= 2) {
        const weakest = [...active].sort((a,b) => a.priority-b.priority)[0];
        if (weakest.priority >= recipe.priority) return false;
        stop(weakest);
      }
      const entry = {priority: recipe.priority, sources: [], gains: [], remaining: recipe.tones.length};
      active.add(entry);
      lastCueAt = now;
      lastKindAt.set(kind, now);
      const level = read().sound_volume;
      try {
        for (const [frequency, offset, duration, peak] of recipe.tones) {
          const source = context.createOscillator();
          const gain = context.createGain();
          entry.sources.push(source); entry.gains.push(gain);
          source.setPeriodicWave(wave);
          const start = context.currentTime+offset;
          source.frequency.setValueAtTime(frequency, start);
          gain.gain.setValueAtTime(0, start);
          gain.gain.linearRampToValueAtTime(peak*level, start+0.008);
          gain.gain.exponentialRampToValueAtTime(0.000001, start+duration);
          gain.gain.setValueAtTime(0, start+duration+0.004);
          source.connect(gain).connect(context.destination);
          source.addEventListener('ended', () => {
            try { source.disconnect(); gain.disconnect(); } catch { /* No rejection. */ }
            if (--entry.remaining === 0) active.delete(entry);
          }, {once: true});
          source.start(start); source.stop(start+duration+0.004);
        }
      } catch { stop(entry); return false; }
      host.dispatchEvent(new host.CustomEvent('sy:sfx-played', {detail: {kind}}));
      return true;
    } catch { return false; }
  }
  function sample(event) {
    if (!event?.isTrusted) return false;
    unlock(event);
    return play('success', {id: `preview:${++sampleNumber}`, at: host.Date.now(), documentId}, true);
  }
  function onClick(event) {
    if (!event.isTrusted) return;
    const button = event.target.closest?.('[data-sy-sound-toggle],[data-sy-sound-preview],[data-sy-sound-enable],[data-sy-sound-disable]');
    if (button && !button.disabled) {
      if (button.hasAttribute('data-sy-sound-enable')) set('sound_feedback', true);
      else if (button.hasAttribute('data-sy-sound-disable')) set('sound_feedback', false);
      else if (button.hasAttribute('data-sy-sound-toggle')) set('sound_feedback', !read().sound_feedback);
      else sample(event);
    }
    if (event.target.closest?.('[data-testid="member-sign-out"],[data-testid="form-sign-out"],'
      +'[data-testid="administrator-logout"],[data-testid="guest-logout"],'
      +'[data-testid="mobile-administrator-logout"],[data-sy-sound-account-exit]')) accountExit();
  }
  function volume(event) {
    if (!event.isTrusted || !event.target.matches?.('[data-sy-sound-volume]')) return;
    const value = Number(event.target.value)/100;
    set('sound_volume', value);
  }
  function onStorage(event) {
    if (event.key === ownerKey && event.newValue !== scope) { ownerBlocked = true; cancel(); }
    if (event.key === storageKey) {
      memory = parse(event.newValue) || {...memory, sound_feedback: false};
      volatileState = true;
      enabledSince = host.Date.now();
      if (!memory.sound_feedback || memory.sound_volume <= 0) cancel();
    }
    syncControls();
  }
  function hidden() {
    if (!doc.hidden) return;
    cancel();
    try { Promise.resolve(context?.suspend()).catch(() => {}); } catch { /* No playback. */ }
  }
  function dispose() {
    if (closed) return;
    closed = true;
    cancel();
    for (const [target, name, callback, options] of listeners) target.removeEventListener(name, callback, options);
    listeners.length = 0;
    try { sessionChannel?.close(); } catch {}
    try { preferenceChannel?.close(); } catch {}
    sessionChannel = preferenceChannel = null;
    try { Promise.resolve(context?.close()).catch(() => {}); } catch { /* Browser close failure is silent. */ }
    context = wave = null;
  }
  function listen(target, name, callback, options) {
    const safe = event => { try { callback(event); } catch { cancel(); } };
    target.addEventListener(name, safe, options); listeners.push([target,name,safe,options]);
  }
  if (scope && documentId) {
    const initial = clean({version: 1, scope, ...config.initial});
    if (initial) memory = initial;
    try { host.localStorage.setItem(ownerKey, scope); } catch { /* Shared cookie fallback. */ }
    putCookie(ownerKey, scope);
    read();
    let ledger = null;
    try { ledger = host.sessionStorage.getItem(ledgerKey); } catch { /* In-document memory remains usable. */ }
    if (ledger !== null) {
      try {
        const values = JSON.parse(ledger);
        if (!Array.isArray(values) || values.length > 256 || new Set(values).size !== values.length
          || values.some(id => typeof id !== 'string' || !id || id.length > 128)) overflow = true;
        else for (const id of values) seen.add(id);
      } catch { overflow = true; /* Corrupt dedup evidence cannot authorize replay. */ }
    }
    listen(doc,'pointerdown',unlock,true);
    listen(doc,'keydown',unlock,true);
    listen(doc,'click',onClick,true);
    listen(doc,'input',volume,true);
    listen(doc,'visibilitychange',hidden);
    listen(host,'storage',onStorage);
    listen(host,'pagehide',dispose);
    listen(host,'sy:account-exit',accountExit);
    try {
      sessionChannel = new host.BroadcastChannel('sing-yin-guest-session-v1');
      listen(sessionChannel, 'message', event => {
        if (event.data?.type === 'session-ended') accountExit();
      });
      preferenceChannel = new host.BroadcastChannel('sy-sound-preferences-v1');
      listen(preferenceChannel, 'message', event => {
        if (event.data?.type !== 'preference' || event.data.scope !== scope) return;
        const value = clean(event.data.value);
        memory = value || {...memory, sound_feedback: false}; volatileState = true;
        enabledSince = host.Date.now();
        if (!memory.sound_feedback || memory.sound_volume <= 0) cancel();
        syncControls();
      });
    } catch { /* Owner cookie/storage still prevents account opt-in transfer. */ }
    syncControls();
  }
  return {scope, documentId, read, set, play, sample, syncControls, cancel, accountExit, dispose};
}
