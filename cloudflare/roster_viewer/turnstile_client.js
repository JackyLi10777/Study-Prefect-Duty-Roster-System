// Serialized into the two opt-in public assets; no secret or report data belongs here.
export function createTurnstileClient(host = globalThis) {
  const doc = host.document;
  const container = doc.getElementById('humanCheck');
  const status = doc.getElementById('humanCheckStatus');
  const retry = doc.getElementById('humanCheckRetry');
  let widget;
  let script;
  let token = '';
  let taken = false;
  let waiting;
  let timer;
  let loadTimer;
  let suspended = false;
  let generation = 0;
  let available = false;
  const unavailable = () => new Error('human_check_unavailable');
  function rejectWaiting() {
    if (timer !== undefined) host.clearTimeout(timer);
    timer = undefined;
    if (waiting) { const pending = waiting; waiting = undefined; pending.reject(unavailable()); }
  }
  function invalidate(message) {
    token = '';
    available = false;
    rejectWaiting();
    status.textContent = message;
  }
  function removeWidget() {
    generation += 1;
    available = false;
    if (loadTimer !== undefined) host.clearTimeout(loadTimer);
    loadTimer = undefined;
    if (widget !== undefined && host.turnstile) host.turnstile.remove(widget);
    widget = undefined;
    if (script) { script.onload = null; script.onerror = null; script.remove(); script = undefined; }
  }
  function start() {
    if (suspended || widget !== undefined || script) return;
    // A fragment may contain a share decryption key. Never load the provider on it.
    const allowedFragment = !host.location.hash || (container.dataset.action === 'public_support' && ['#viewer', '#public'].includes(host.location.hash));
    if (host.location.hostname !== container.dataset.hostname || !allowedFragment) {
      invalidate('請從網站入口重新開啟。 · Reopen this page from the website entrance.');
      return;
    }
    status.textContent = '請完成安全驗證。 · Please complete the security check.';
    const current = ++generation;
    available = true;
    function render() {
      if (suspended || current !== generation) return;
      if (loadTimer !== undefined) host.clearTimeout(loadTimer);
      loadTimer = undefined;
      try {
        const rendered = host.turnstile.render(container, {
          sitekey: container.dataset.sitekey,
          action: container.dataset.action,
          'response-field': false,
          callback(value) {
            if (suspended || taken || current !== generation || typeof value !== 'string' || !value || value.length > 2048) return;
            token = value;
            status.textContent = '驗證完成。 · Check complete.';
            if (waiting) {
              const pending = waiting; waiting = undefined;
              host.clearTimeout(timer); timer = undefined;
              const result = token; token = ''; taken = true; pending.resolve(result);
            }
          },
          'expired-callback': () => { if (current === generation) reset(); },
          'timeout-callback': () => { if (current === generation) { invalidate('驗證逾時，請重試。 · Check timed out; retry.'); removeWidget(); } },
          'error-callback': () => { if (current === generation) { invalidate('驗證未完成，請重試。 · Check unavailable; retry.'); removeWidget(); } },
        });
        // Provider callbacks may fire before render returns a widget identifier.
        if (suspended || current !== generation || !available) host.turnstile.remove(rendered);
        else widget = rendered;
      } catch { invalidate('驗證未能載入，請重試。 · Check could not load; retry.'); removeWidget(); }
    }
    if (host.turnstile) { render(); return; }
    script = doc.createElement('script');
    script.src = 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit';
    script.async = true;
    script.onload = render;
    script.onerror = () => { if (current === generation) { invalidate('驗證未能載入，請重試。 · Check could not load; retry.'); removeWidget(); } };
    loadTimer = host.setTimeout(() => { invalidate('驗證載入逾時，請重試。 · Check loading timed out; retry.'); removeWidget(); }, 20_000);
    doc.head.appendChild(script);
  }
  function reset() {
    invalidate('請重新完成安全驗證。 · Complete a fresh security check.');
    removeWidget();
    taken = false;
    start();
  }
  function takeToken() {
    if (suspended || waiting) return Promise.reject(unavailable());
    if (taken) return Promise.reject(unavailable());
    if (token) { const result = token; token = ''; taken = true; return Promise.resolve(result); }
    start();
    if (!available) return Promise.reject(unavailable());
    if (token) { const result = token; token = ''; taken = true; return Promise.resolve(result); }
    return new Promise((resolve, reject) => {
      waiting = {resolve, reject};
      timer = host.setTimeout(() => invalidate('驗證逾時，請重試。 · Check timed out; retry.'), 60_000);
    });
  }
  retry.addEventListener('click', () => {
    reset();
    doc.dispatchEvent(new host.Event('sing-yin-human-check-retry'));
  });
  host.addEventListener('pagehide', () => { suspended = true; invalidate(''); removeWidget(); });
  host.addEventListener('pageshow', event => {
    if (event.persisted) {
      suspended = false; taken = false; start();
      doc.dispatchEvent(new host.Event('sing-yin-human-check-retry'));
    }
  });
  start();
  return Object.freeze({takeToken, reset});
}
