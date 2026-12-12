import {createAudioPreferences} from './browser_audio_preferences.js';
import './interface_sound_test.js';

const assert = (condition) => { if (!condition) throw new Error('Audio preference contract failed'); };
Deno.test('audio preferences preserve explicit values, filter data and survive a new page', () => {
  const document = {cookie: ''};
  const values = new Map();
  const storage = {getItem: k => values.get(k) ?? null, setItem: (k, v) => values.set(k, v)};
  const prefs = createAudioPreferences(document, storage);
  assert(JSON.stringify(prefs.read()) === '{"version":1}');
  prefs.seed({music_autoplay: false, music_volume: 0, prefects: ['private'], role: 'admin'});
  prefs.seed({music_autoplay: true, music_volume: 0.5});
  assert(prefs.read().music_autoplay === false && prefs.read().music_volume === 0);
  assert(!document.cookie.includes('private') && !document.cookie.includes('role'));
  assert(document.cookie.includes('; Secure') && document.cookie.includes('SameSite=Lax'));
  const nextPage = createAudioPreferences(document, storage);
  nextPage.set('music_autoplay', true);
  nextPage.set('music_volume', 0.85);
  assert(prefs.read().music_autoplay === true && prefs.read().music_volume === 0.85);
  for (const [key, value] of [['role', 'admin'], ['music_autoplay', 'true'], ['music_volume', Infinity]]) {
    let failed = false;
    try { prefs.set(key, value); } catch { failed = true; }
    assert(failed);
  }
});

Deno.test('blocked browser persistence keeps this visit usable', () => {
  const document = {get cookie() { throw new Error('blocked'); }, set cookie(_) { throw new Error('blocked'); }};
  const storage = {getItem: () => null, setItem: () => { throw new Error('read-only'); }};
  const prefs = createAudioPreferences(document, storage);
  prefs.set('music_autoplay', true);
  assert(prefs.read().music_autoplay === true);
});
