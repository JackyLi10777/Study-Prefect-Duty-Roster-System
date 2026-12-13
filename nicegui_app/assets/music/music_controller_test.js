Deno.test('music off ignores an earlier playback promise', async () => {
  const original = {window: globalThis.window, document: globalThis.document, HTMLMediaElement: globalThis.HTMLMediaElement};
  let resolve;
  class Audio {
    readyState = 0;
    dataset = {};
    paused = true;
    play() { return new Promise(done => { resolve = done; }); }
    pause() { this.paused = true; }
  }
  const audio = new Audio();
  globalThis.window = {};
  globalThis.HTMLMediaElement = Audio;
  globalThis.document = {body: {dataset: {}}, querySelectorAll: () => [audio]};
  try {
    await import('./sing-yin-music-controller.js');
    const states = [];
    const controller = window.SingYinMusicController;
    const pending = controller.attempt(audio, {volume: 0.2, onState: state => states.push(state)});
    controller.pauseAll({state: 'off', onState: state => states.push(state)});
    resolve();
    const result = await pending;
    if (result.state !== 'cancelled' || states.at(-1) !== 'off' || states.includes('playing')) throw new Error('Late playback overwrote off');
  } finally {
    for (const [key, value] of Object.entries(original)) {
      if (value === undefined) delete globalThis[key]; else globalThis[key] = value;
    }
  }
});

Deno.test('tracks stay inert until playback and accessible seeking requires metadata', async () => {
  const original = {window: globalThis.window, document: globalThis.document, HTMLMediaElement: globalThis.HTMLMediaElement};
  class Audio {
    readyState = 0; duration = NaN; currentTime = 0; dataset = {}; paused = true; controls = false;
    events = new Map(); attributes = new Map(); playCalls = 0;
    addEventListener(type, listener) {
      this.events.set(type, [...(this.events.get(type) || []), listener]);
    }
    dispatch(type) { for (const listener of this.events.get(type) || []) listener(); }
    getAttribute(key) { return this.attributes.get(key) ?? null; }
    closest() { return {querySelector: selector => selector.includes('music-seek') ? seek : time}; }
    removeAttribute(key) { this.attributes.delete(key); }
    set src(value) { this.attributes.set('src', value); }
    load() { this.readyState = 0; this.duration = NaN; this.dispatch('emptied'); }
    pause() { this.paused = true; }
    play() {
      if (!this.getAttribute('src')) throw new Error('Missing source at the playback gesture');
      this.playCalls += 1; this.paused = false; return Promise.resolve();
    }
  }
  const seek = {disabled: true, value: '0', events: new Map(),
    setAttribute() {}, addEventListener(type, listener) { this.events.set(type, listener); }};
  const time = {textContent: ''};
  const audio = new Audio();
  const assert = (condition, message) => { if (!condition) throw new Error(message); };
  globalThis.window = {};
  globalThis.HTMLMediaElement = Audio;
  globalThis.document = {body: {dataset: {}}, querySelectorAll: () => [audio]};
  try {
    await import('./sing-yin-music-controller.js?inert-track-regression');
    const controller = window.SingYinMusicController;
    controller.bind(audio); controller.bind(audio);
    assert([...audio.events.values()].every(listeners => listeners.length === 1), 'Duplicate bindings');
    controller.selectTrack(audio, '/synthetic/first.wav');
    assert(!audio.getAttribute('src') && audio.playCalls === 0 && !audio.controls, 'Selection caused loading/playback');
    await controller.attempt(audio, {volume: 0.2});
    assert(audio.getAttribute('src') === '/synthetic/first.wav' && audio.playCalls === 1, 'Explicit playback did not load selected source');
    assert(!audio.controls, 'Controls exposed before metadata');
    audio.readyState = 1; audio.duration = 3; audio.dispatch('loadedmetadata');
    assert(!audio.controls && !seek.disabled, 'Valid metadata did not enable accessible seeking');
    seek.value = '500'; seek.events.get('input')();
    assert(audio.currentTime === 1.5 && time.textContent === '0:01 / 0:03', 'Seek did not update media time');
    audio.duration = Infinity; audio.dispatch('durationchange');
    assert(!audio.controls && seek.disabled, 'Unbounded duration exposed seeking');
    controller.selectTrack(audio, '/synthetic/second.wav');
    assert(!audio.getAttribute('src') && audio.paused && !audio.controls && audio.playCalls === 1, 'Changing track autoloaded or retained old controls');
    await controller.attempt(audio);
    assert(audio.getAttribute('src') === '/synthetic/second.wav' && audio.playCalls === 2, 'Second explicit playback used stale source');
  } finally {
    for (const [key, value] of Object.entries(original)) {
      if (value === undefined) delete globalThis[key]; else globalThis[key] = value;
    }
  }
});
