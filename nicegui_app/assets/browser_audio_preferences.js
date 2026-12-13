export function createAudioPreferences(document, storage, protocol = 'https:') {
  // Non-sensitive browser settings only. Never use this cookie for authority.
  const key = 'sy-audio-preferences-v1';
  const valid = (name, value) => ['music_autoplay', 'sound_feedback'].includes(name)
    ? typeof value === 'boolean'
    : ['music_volume', 'sound_volume'].includes(name)
      && typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 1;
  const clean = value => {
    const result = {version: 1};
    if (value?.version !== 1) return result;
    for (const [name, field] of Object.entries(value)) if (valid(name, field)) result[name] = field;
    return result;
  };
  const parse = raw => {
    if (!raw || raw.length > 1024) return {version: 1};
    try { return clean(JSON.parse(raw)); } catch { return {version: 1}; }
  };
  let memory = {version: 1};
  const read = () => {
    try {
      const cookie = document.cookie.split(';').map(part => part.trim()).find(part => part.startsWith(key + '='));
      if (cookie) return (memory = parse(decodeURIComponent(cookie.slice(key.length + 1))));
    } catch { /* Browser storage restrictions leave this visit usable. */ }
    try {
      const stored = storage.getItem(key);
      return stored === null ? memory : (memory = parse(stored));
    } catch { return memory; }
  };
  const write = value => {
    memory = clean(value);
    const raw = JSON.stringify(memory);
    try { storage.setItem(key, raw); } catch { /* Cookie may still work. */ }
    try {
      document.cookie = key + '=' + encodeURIComponent(raw) + '; Path=/; Max-Age=31536000; SameSite=Lax'
        + (protocol === 'https:' ? '; Secure' : '');
    } catch { /* Retain the bounded in-memory preference. */ }
    return memory;
  };
  return {
    read,
    set(name, value) {
      if (!valid(name, value)) throw new TypeError('Invalid audio preference');
      return write({...read(), [name]: value});
    },
    remove(name) {
      const values = read();
      delete values[name];
      return write(values);
    },
    seed(values) {
      const current = read();
      const merged = {...clean({version: 1, ...values}), ...current};
      return Object.keys(merged).length > 1 ? write(merged) : current;
    },
  };
}
