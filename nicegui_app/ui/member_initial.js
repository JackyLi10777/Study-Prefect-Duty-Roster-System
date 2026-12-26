// Page-local presentation only. No fetch, credentials, socket or refresh timer.
(() => {
  const template = document.getElementById('member-b-template');
  const guidance = document.querySelector('[data-member-b-guidance]');
  if (!template || !guidance || window.__syMemberPresentation) return;
  const generation = template.dataset.generation;
  let initial = null, owner = null, live = null, deadline = null, start = null;
  let state = 'INITIAL_INERT', terminal = false, pressed = false, pending = null, gestureTimer = null;
  let cleaning = false, keepLogoutRetry = false;
  const controller = new AbortController(), signal = controller.signal;
  let channel = null;
  const removeInitial = () => {initial?.remove(); initial = null; template.content.replaceChildren(); template.remove();};
  const stillCurrent = () => !terminal && !document.hidden && document.visibilityState !== 'prerender';
  const expired = () => start !== null && performance.now() - start >= 15000;
  const invalidate = reason => {
    if (cleaning) return;
    if (!terminal) {
      keepLogoutRetry = state === 'LIVE_OWNERSHIP' && reason === 'LOGOUT';
      terminal = true; state = reason;
    }
    cleaning = true; pending = null;
    try {
      clearTimeout(deadline); clearTimeout(gestureTimer); removeInitial();
      live ||= owner?.$el.closest('[data-member-b-live]');
      try {owner?.discardPresentation(); owner = null;}
      catch {console.error('Member presentation: owner cleanup failed');}
      // A failed owner operation stays retryable; it cannot skip our own teardown.
      if (live && !keepLogoutRetry) {live.removeAttribute('data-b-visible'); live.inert = true;}
      guidance.hidden = false;
      controller.abort(); channel?.close(); channel = null;
    } finally {cleaning = false;}
  };
  const eligible = vm => stillCurrent() && !expired() && owner === vm &&
    vm.presentation === generation && !vm.disposed && vm.state === 'ok' && !vm.inFlight;
  const transfer = async (vm, sequence) => {
    if (state === 'LIVE_OWNERSHIP' || terminal) return;
    if (expired()) {invalidate('EXPIRED'); return;}
    if (!eligible(vm) || sequence !== vm.sequence || state === 'LIVE_OWNERSHIP') return;
    if (pressed) {pending = {vm, sequence}; return;}
    const focus = initial?.contains(document.activeElement) ? document.activeElement : null;
    const href = focus?.getAttribute('href'), testId = focus?.dataset.testid;
    const requestProgress = initial?.querySelector('[data-b-requests]');
    const summarySelector = focus?.tagName === 'SUMMARY' ? requestProgress?.contains(focus)
      ? '[data-testid="member-request-progress"] > summary'
      : '[data-testid="member-latest-roster"] summary' : null;
    vm.dutiesOpen = initial?.querySelector('[data-b-action="duties"]')?.getAttribute('aria-expanded') !== 'false';
    const roster = initial?.querySelector('[data-b-roster]');
    vm.rosterOpen = !!roster?.open;
    const grid = vm.rosterOpen && roster.querySelector('.member-live-table');
    if (grid && grid.scrollWidth > grid.clientWidth) {
      const edge = grid.querySelector('thead th').getBoundingClientRect().right;
      const current = [...grid.querySelectorAll('th[data-day]')].find(cell => cell.getBoundingClientRect().right > edge + 1);
      if (current) vm.rosterDate = current.dataset.day;
    }
    await vm.$nextTick();
    if (!eligible(vm) || sequence !== vm.sequence) return;
    if (pressed) {pending = {vm, sequence}; return;}
    // Recheck time after DOM work; a suspended document never gains extra time.
    if (expired()) {invalidate('EXPIRED'); return;}
    live = vm.$el.closest('[data-member-b-live]');
    if (!live || live.dataset.memberBLive !== generation) {invalidate('BINDING_FAILURE'); return;}
    const details = vm.$el.querySelector('[data-testid="member-latest-roster"] details');
    if (details) details.open = vm.rosterOpen;
    const liveRequests = vm.$el.querySelector('[data-testid="member-request-progress"]');
    if (liveRequests) liveRequests.open = !!requestProgress?.open;
    removeInitial(); guidance.hidden = true;
    live.inert = false; live.setAttribute('data-b-visible', '');
    state = 'LIVE_OWNERSHIP'; pending = null; clearTimeout(deadline);
    if (focus) {
      const target = href ? [...live.querySelectorAll('a[href]')].find(a => a.getAttribute('href') === href)
         : summarySelector ? live.querySelector(summarySelector)
        : testId ? [...live.querySelectorAll('[data-testid]')].find(n => n.dataset.testid === testId) : null;
      (target || live).focus({preventScroll: true});
    }
  };
  const resumeGesture = () => {
    if (terminal) return;
    clearTimeout(gestureTimer);
    gestureTimer = setTimeout(() => {
      if (terminal) return;
      pressed = false;
      if (pending) {const {vm, sequence} = pending; pending = null; void transfer(vm, sequence).catch(() => invalidate('HANDOFF_FAILURE'));}
    }, 0);
  };
  const api = {
    get state() {return state;},
    attach(vm) {
      if (!stillCurrent() || expired() || vm.presentation !== generation || owner) {invalidate('BINDING_FAILURE'); return false;}
      owner = vm; state = 'VERIFICATION_PENDING'; return true;
    },
    verified(vm, sequence) {void transfer(vm, sequence).catch(() => invalidate('HANDOFF_FAILURE'));},
    invalidate,
  };
  try {
    window.addEventListener('pagehide', () => invalidate('DISPOSED'), {signal});
    window.addEventListener('pageshow', event => {if (event.persisted) invalidate('RESTORED');}, {signal});
    document.addEventListener('visibilitychange', () => {
      if (document.hidden && state !== 'LIVE_OWNERSHIP') invalidate('DISPOSED');
      else if (state !== 'LIVE_OWNERSHIP' && expired()) invalidate('EXPIRED');
    }, {signal});
    document.addEventListener('pointerdown', () => {clearTimeout(gestureTimer); pressed = true;}, {signal, capture: true});
    document.addEventListener('pointerup', resumeGesture, {signal});
    document.addEventListener('pointercancel', resumeGesture, {signal});
    document.addEventListener('keydown', () => {clearTimeout(gestureTimer); pressed = true;}, {signal, capture: true});
    document.addEventListener('keyup', resumeGesture, {signal});
    document.addEventListener('click', event => {
      const anchor = event.target.closest('a[href]');
      if (anchor && !event.defaultPrevented && !event.ctrlKey && !event.metaKey && !event.shiftKey && anchor.target !== '_blank') {
        if (initial?.contains(anchor) || live?.contains(anchor)) invalidate('NAVIGATION');
      }
    }, {signal});
    channel = new BroadcastChannel('sing-yin-guest-session-v1');
    channel.addEventListener('message', event => {if (event.data?.type === 'session-ended') invalidate('SESSION_ENDED');});
    window.__syMemberPresentation = api;
    if (!stillCurrent()) {invalidate('DISPOSED'); return;}
    const dark = document.documentElement.dataset.syResolvedTheme === 'dark';
    document.body.classList.toggle('body--dark', dark);
    document.body.classList.toggle('body--light', !dark);
    start = performance.now();
    deadline = setTimeout(() => {if (state !== 'LIVE_OWNERSHIP') invalidate('EXPIRED');}, 15000);
    initial = template.content.firstElementChild;
    template.before(initial);
    initial.addEventListener('click', event => {
      if (terminal || !initial) return;
      const toggle = event.target.closest('[data-b-action="duties"]');
      if (!toggle) return;
      const open = toggle.getAttribute('aria-expanded') !== 'true';
      toggle.setAttribute('aria-expanded', String(open));
      const heading = initial.querySelector('[data-b-duty-heading]');
      heading.textContent = open ? heading.dataset.expanded : heading.dataset.collapsed;
      toggle.textContent = open ? toggle.dataset.bHideDuties : toggle.dataset.bShowDuties;
      initial.querySelectorAll('[data-b-next]').forEach(node => {node.hidden = !open && node.dataset.bNext !== 'true';});
    }, {signal});
    guidance.hidden = true; state = 'INITIAL_PRESENTATION';
    if (sessionStorage.getItem('sy:route-focus') === 'main' && !location.hash) {
      sessionStorage.removeItem('sy:route-focus'); initial.focus({preventScroll: true});
    }
  } catch {
    invalidate('GUARD_FAILURE');
  }
})();
