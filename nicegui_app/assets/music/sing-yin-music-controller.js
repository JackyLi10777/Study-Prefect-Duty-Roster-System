(() => {
  'use strict';

  if (window.SingYinMusicController) return;

  const STATE_ATTRIBUTE = 'syMusicAutoplay';
  const boundAudio = new WeakSet();
  const generations = new WeakMap();
  const continuity = new WeakMap();
  const cancelPending = () => {
    const pending = window.__syMusicDeferredScripts;
    if (pending) { delete pending.autoplay; delete pending['track-resume']; }
  };
  const advance = audio => {
    const next = (generations.get(audio) || 0) + 1;
    generations.set(audio, next);
    return next;
  };

  const classifyFailure = (error, audio) => {
    const name = String(error?.name || '');
    if (name === 'NotAllowedError') return 'blocked';
    if (name === 'NotSupportedError') return 'decoding';
    if (name === 'AbortError') return 'lifecycle';
    if (audio?.error?.code === 2) return 'transport';
    if (audio?.error?.code === 3 || audio?.error?.code === 4) return 'decoding';
    if (audio?.networkState === 2) return 'loading';
    if (audio?.networkState === 3) return 'decoding';
    return navigator.onLine === false ? 'transport' : 'error';
  };

  const publishState = (state, onState) => {
    document.body.dataset[STATE_ATTRIBUTE] = state;
    if (typeof onState === 'function') onState(state);
  };

  const attempt = (audio, { volume, onState } = {}) => {
    if (!(audio instanceof HTMLMediaElement)) {
      publishState('error', onState);
      return Promise.resolve({ ok: false, state: 'error' });
    }
    if (audio.isConnected === false || document.body.dataset.syLogout) {
      publishState('lifecycle', onState);
      return Promise.resolve({ok: false, state: 'lifecycle'});
    }
    cancelPending();
    audio.dataset.syContinuityPlaying = 'true';
    const generation = advance(audio);
    const latestVolume = window.SingYinAudioPreferences?.read?.().music_volume;
    if (typeof latestVolume === 'number') volume = latestVolume;
    if (Number.isFinite(Number(volume))) {
      audio.volume = Math.max(0, Math.min(1, Number(volume)));
      audio.dataset.syBaseVolume = String(audio.volume);
    }
    const source = audio.dataset.syTrackSrc;
    if (source && audio.getAttribute('src') !== source) audio.src = source;
    publishState(audio.readyState < 3 ? 'loading' : 'starting', onState);

    let playResult;
    try {
      // Keep play() inside the caller's trusted click task when attempt() is
      // invoked by the explicit retry control. Do not insert timers or awaits.
      playResult = audio.play();
    } catch (error) {
      playResult = Promise.reject(error);
    }
    return Promise.resolve(playResult)
      .then(() => {
        if (generations.get(audio) !== generation) return {ok: false, state: 'cancelled'};
        publishState('playing', onState);
        return { ok: true, state: 'playing' };
      })
      .catch((error) => {
        if (generations.get(audio) !== generation) return {ok: false, state: 'cancelled'};
        const state = classifyFailure(error, audio);
        publishState(state, onState);
        return { ok: false, state };
      });
  };

  const pause = (audio, { onState, state = 'paused' } = {}) => {
    cancelPending();
    if (audio instanceof HTMLMediaElement) {
      audio.dataset.syContinuityPlaying = 'false';
      advance(audio);
      audio.pause();
      continuity.get(audio)?.save();
    }
    publishState(state, onState);
  };

  const pauseAll = ({ onState, state = 'paused' } = {}) => {
    cancelPending();
    document.querySelectorAll('audio.sy-page-music-audio').forEach((audio) => {
      audio.dataset.syContinuityPlaying = 'false';
      advance(audio);
      audio.pause();
      continuity.get(audio)?.save();
    });
    publishState(state, onState);
  };

  const selectTrack = (audio, source, {cancelDeferred = true} = {}) => {
    if (!(audio instanceof HTMLMediaElement) || typeof source !== 'string' || !source) return false;
    if (cancelDeferred) cancelPending();
    advance(audio);
    audio.dataset.syContinuityPlaying = 'false';
    audio.pause();
    audio.controls = false;
    audio.removeAttribute('src');
    audio.load();
    audio.dataset.syTrackSrc = source;
    continuity.get(audio)?.save();
    return true;
  };

  const bindContinuity = (audio, {scope, tracks, context, onState} = {}) => {
    if (!(audio instanceof HTMLMediaElement) || continuity.has(audio)) return;
    const key = 'sing-yin:music-continuity:v1';
    const normalized = value => { try { return new URL(value, window.location.href).href; } catch { return ''; } };
    const allowed = new Map((Array.isArray(tracks) ? tracks : []).map(track => [normalized(track.source), track]));
    let previous = null, leaving = false;
    try { previous = JSON.parse(sessionStorage.getItem(key) || 'null'); } catch {}
    const hasPrevious = previous && typeof previous === 'object';
    // A click may precede this page's deferred continuity binding. It owns the
    // current selection/intent and must not be replaced by stored presentation.
    const userActed = ['true', 'false'].includes(audio.dataset.syContinuityPlaying);
    const sameOwner = hasPrevious && typeof scope === 'string' && scope.length === 64 && previous.scope === scope;
    const fresh = sameOwner && Number.isFinite(previous.updatedAt) && Date.now() - previous.updatedAt <= 43_200_000;
    const chosen = !userActed && fresh && allowed.get(previous.source);
    const rejected = !userActed && hasPrevious && (!sameOwner || !fresh || !chosen);
    if (chosen) {
      selectTrack(audio, chosen.source, {cancelDeferred:false});
      audio.dataset.syContinuityPlaying = previous.playing === true ? 'true' : 'false';
      const restore = () => {
        if (normalized(audio.dataset.syTrackSrc) !== normalized(chosen.source)) return;
        const position = Number(previous.position), duration = Number(audio.duration);
        if (Number.isFinite(position) && position >= 0) {
          try { audio.currentTime = Number.isFinite(duration) && duration > 1 ? Math.min(position, duration - .75) : position; } catch {}
        }
      };
      audio.addEventListener('loadedmetadata', restore, {once:true});
      audio.dispatchEvent(new CustomEvent('sy-track-restored', {detail:{id:chosen.id}}));
    } else {
      if (!userActed) audio.dataset.syContinuityPlaying = rejected ? 'false' : 'new';
      if (rejected) publishState('lifecycle', onState);
    }
    const save = () => {
      // Leaving a page without using the player must keep the default off.
      if (typeof scope !== 'string' || scope.length !== 64 || leaving
          || audio.dataset.syContinuityPlaying === 'new') return;
      const source = normalized(audio.dataset.syTrackSrc || '');
      if (!allowed.has(source)) return;
      try { sessionStorage.setItem(key, JSON.stringify({scope, source, context,
        position:Number.isFinite(audio.currentTime) ? audio.currentTime : 0,
        playing:audio.dataset.syContinuityPlaying === 'true', updatedAt:Date.now()})); } catch {}
    };
    continuity.set(audio, {save});
    audio.dataset.syContinuityReady = 'true';
    audio.addEventListener('play', () => { if (!audio.paused) { audio.dataset.syContinuityPlaying='true'; save(); } });
    audio.addEventListener('pause', () => { if (!leaving && audio.paused) { audio.dataset.syContinuityPlaying='false'; save(); } });
    let lastPositionSave = 0;
    audio.addEventListener('timeupdate', () => {
      const now = Date.now();
      if (now - lastPositionSave >= 2000) { lastPositionSave = now; save(); }
    });
    window.addEventListener('pagehide', () => { save(); leaving=true; }, {once:true});
  };

  const bind = (audio, { onState } = {}) => {
    if (!(audio instanceof HTMLMediaElement) || boundAudio.has(audio)) return;
    boundAudio.add(audio);
    // Native WebKit seek controls can throw while constructing time labels.
    // Reuse the page's play/pause/volume controls and a keyboard-accessible range.
    audio.controls = false;
    const transport = audio.closest?.('[data-sy-music-transport]');
    const seek = transport?.querySelector('[data-testid=music-seek]');
    const time = transport?.querySelector('[data-testid=music-time]');
    const playable = () => audio.readyState >= 1 && Number.isFinite(audio.duration) && audio.duration > 0;
    const formatTime = value => {
      const seconds = Math.max(0, Math.floor(Number(value) || 0));
      return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
    };
    const syncPosition = () => {
      if (!seek) return;
      seek.disabled = !playable();
      if (document.activeElement !== seek) seek.value = playable() ? String(Math.round(1000 * audio.currentTime / audio.duration)) : '0';
      const label = `${formatTime(audio.currentTime)} / ${playable() ? formatTime(audio.duration) : '—'}`;
      seek.setAttribute('aria-valuetext', label);
      if (time && time.textContent !== label) time.textContent = label;
    };
    seek?.addEventListener('input', () => {
      if (playable()) audio.currentTime = audio.duration * Math.max(0, Math.min(1000, Number(seek.value) || 0)) / 1000;
      syncPosition();
    });
    for (const event of ['loadedmetadata', 'durationchange', 'emptied', 'timeupdate']) audio.addEventListener(event, syncPosition);
    syncPosition();
    audio.addEventListener('pause', () => { if (audio.paused) { advance(audio); publishState('paused', onState); } });
    audio.addEventListener('playing', () => { if (!audio.paused) publishState('playing', onState); });
    audio.addEventListener('waiting', () => { if (!audio.paused) publishState('loading', onState); });
    audio.addEventListener('stalled', () => { if (!audio.paused) publishState(navigator.onLine === false ? 'transport' : 'loading', onState); });
    audio.addEventListener('error', () => publishState(classifyFailure(audio.error, audio), onState));
  };

  window.SingYinMusicController = Object.freeze({
    attempt,
    bind,
    classifyFailure,
    pause,
    pauseAll,
    selectTrack,
    bindContinuity,
  });
})();
