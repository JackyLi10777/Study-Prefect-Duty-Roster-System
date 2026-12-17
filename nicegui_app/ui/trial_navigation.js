// Presentation context only. Never stores form inputs, credentials, authority or commands.
const storageKey = 'service-weave-owner-trial-navigation-v1';
const inboxPath = '/members/notifications';
const inboxFocus = /^[a-f0-9]{24}-(?:action|detail)$/;
const inboxPosition = /^(?:[0-9]|1[0-9])$/;
const taskId = '[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}';
const inboxTask = new RegExp('^/members/(?:(?:head/)?exchanges/' + taskId
  + '|exchanges/' + taskId + '/reversal'
  + '|reciprocal/' + taskId + '(?:/(?:return|confirm-return|planning|waiver|reversal))?'
  + '|head/reciprocal/' + taskId + '(?:/planning)?'
  + '|head/availability/requests/' + taskId + ')$');
const inboxViews = ['all','unread','needs_action','archived'];
function validInboxOrder(view, order) {
  return order === 'latest' || order === 'deadline' && view === 'needs_action';
}
function validInboxToken(token) {
  if (token.length > 80) return false;
  const parts = token.split('.');
  if (parts.length !== 4 && parts.length !== 5) return false;
  const [view, order, page, focus, position] = parts;
  return inboxViews.includes(view) && validInboxOrder(view, order)
    && /^[1-9][0-9]{0,9}$/.test(page) && Number(page) <= 2147483647 && inboxFocus.test(focus)
    && (position === undefined || inboxPosition.test(position));
}
const navigationControls = /[\u0000-\u001f\u007f-\u009f]/;
const safe = (value, approved = false) => {
  if (typeof value !== 'string' || value.length > 2048 || navigationControls.test(value)) return null;
  if (approved && (!value.startsWith('/') || value.startsWith('//') || value.includes('\\'))) return null;
  try {
    if (approved && navigationControls.test(decodeURI(value))) return null;
    const url = new URL(value, location.origin);
    if (url.origin !== location.origin || (approved && url.pathname !== value.split(/[?#]/, 1)[0])) return null;
    if (approved && (config.utilityRoutes || []).includes(url.pathname))
      return url.search || url.hash ? null : url.pathname;
    const memberPath = /^\/members(?:\/[A-Za-z0-9_-]+)*\/?$/.test(url.pathname);
    const operatorPath = config.role === 'operator' && (config.operatorRoutes.includes(url.pathname)
      || /^\/rosters\/[A-Za-z0-9_-]+(?:\/adjustments)?\/?$/.test(url.pathname));
    if (!(memberPath || operatorPath)) return null;
    const allowed = ['page','view','filter','year','week','publication','identity','request_id','stage','draft','task'];
    if (url.pathname === '/members/help' && [...url.searchParams].length === 1 && url.searchParams.get('reader') === 'true') {
      allowed.push('reader');
    }
    if (url.pathname === inboxPath) {
      const order = url.searchParams.getAll('order'), focus = url.searchParams.getAll('focus');
      const views = url.searchParams.getAll('view'), position = url.searchParams.getAll('position');
      if (order.length > 1 || order.length && !validInboxOrder(views.length === 1 ? views[0] : null, order[0])
          || focus.length > 1 || focus.length && !inboxFocus.test(focus[0])
          || position.length && (position.length !== 1 || views.length !== 1 || views[0] !== 'needs_action'
            || focus.length !== 1 || !inboxPosition.test(position[0]))) return null;
      allowed.push('order','focus','position');
    }
    if (url.searchParams.has('inbox') && inboxTask.test(url.pathname)) {
      const context = url.searchParams.getAll('inbox');
      if (context.length !== 1 || !validInboxToken(context[0])) return null;
      allowed.push('inbox');
    }
    if (['/members/exchanges/new','/members/reciprocal/new','/members/cover/new'].includes(url.pathname)) {
      allowed.push('date','post','index','version');
    }
    if (operatorPath || /^\/members\/head\/rosters(?:\/|$)/.test(url.pathname)) {
      allowed.push('mode','cp_edit','cp_version','custom_edit','custom_version','custom_copy','policy_year');
      allowed.push('from_task');
    }
    if ([...url.searchParams.keys()].some(key => !allowed.includes(key))) return null;
    return url.pathname + url.search + url.hash;
  } catch { return null; }
};
let memory = {key:config.key, origins:{}, views:{}, collapsed:false};
try {
  const previous = JSON.parse(sessionStorage.getItem(storageKey));
  if (previous?.key === config.key && previous.origins && typeof previous.origins === 'object' && !Array.isArray(previous.origins)
      && previous.views && typeof previous.views === 'object' && !Array.isArray(previous.views)) {
    // Older entries mixed global navigation with workflow origins. Retain only
    // explicitly contextual entries; view and sidebar preferences stay intact.
    const origins = Object.fromEntries(Object.entries(previous.origins)
      .filter(([, entry]) => entry?.kind === 'context'));
    memory = {key:config.key,origins,views:previous.views,collapsed:previous.collapsed === true,
      pendingNavigation:previous.pendingNavigation};
  }
} catch { /* Unavailable presentation storage leaves fixed parent links usable. */ }
function persist() {
  try {sessionStorage.setItem(storageKey, JSON.stringify(memory));} catch { /* Native links remain usable. */ }
}
persist();
const current = () => safe(location.pathname + location.search + location.hash);
const pathname = value => new URL(value, location.origin).pathname;
function name(value) {
  const path = pathname(value);
  return config.labels[value] || config.labels[path] || config.title;
}
function saveView() {
  const path = current();
  if (path) memory.views[path] = {scroll:Math.max(0, Math.min(100000, window.scrollY))};
}
function trim() {
  for (const group of [memory.origins, memory.views]) {
    const keys = Object.keys(group);
    for (const key of keys.slice(0, Math.max(0, keys.length - 30))) delete group[key];
  }
}
// Commit workflow origins only in the document that actually arrived. A native
// beforeunload cancellation (or a later reload/close) must not invent a visit.
const arrival = memory.pendingNavigation;
delete memory.pendingNavigation;
let focusArrival = false;
const arrivedPath = current();
const inboxReturn = config.inboxOrigin && safe(config.inboxOrigin.back);
// A tab opened before position was added may still hold the older exact return link.
const storedInbox = memory.origins[arrivedPath];
const legacyReturn = inboxReturn?.replace(/&position=[0-9]{1,2}$/, '');
if (storedInbox?.inbox === true && legacyReturn && legacyReturn !== inboxReturn
    && safe(storedInbox.path) === legacyReturn) storedInbox.path = inboxReturn;
function sameInboxView(left, right) {
  const a = new URL(left, location.origin), b = new URL(right, location.origin);
  return a.pathname === inboxPath && b.pathname === inboxPath
    && a.searchParams.get('view') === b.searchParams.get('view')
    && (a.searchParams.get('order') || 'latest') === (b.searchParams.get('order') || 'latest');
}
window.__syHasInboxOrigin = () => {
  const remembered = memory.origins[current()];
  return Boolean(inboxReturn && remembered?.inbox === true && safe(remembered.path) === inboxReturn);
};
const arrivedAtInboxFocus = location.pathname === inboxPath && inboxFocus.test(new URLSearchParams(location.search).get('focus') || '');
if (arrival && arrivedPath && safe(arrival.destination) === arrivedPath && safe(arrival.from) &&
    ['section','back','context'].includes(arrival.kind)) {
  const {destination, from, kind} = arrival;
  focusArrival = pathname(destination) !== pathname(from) && !location.hash && !arrivedAtInboxFocus;
  if (kind === 'section') {
    for (const key of Object.keys(memory.origins)) {
      if (safe(key) && pathname(key) === pathname(destination)) delete memory.origins[key];
    }
  } else if (kind === 'back') {
    delete memory.origins[from];
    if (memory.origins[destination]?.path === from) delete memory.origins[destination];
  } else if (typeof arrival.label === 'string' && arrival.label.length <= 256) {
    const prior = memory.origins[from];
    const fromInboxCard = inboxReturn && safe(from) === safe(config.inboxOrigin.view)
      && arrival.inboxFocus === config.inboxOrigin.focus;
    const priorInbox = prior?.inbox === true && safe(prior.path);
    const continuedInboxTask = inboxReturn && inboxTask.test(pathname(from)) && priorInbox
      && (priorInbox === inboxReturn || arrival.inboxNext === true && sameInboxView(priorInbox, inboxReturn));
    memory.origins[destination] = fromInboxCard || continuedInboxTask
      ? {kind:'context', path:inboxReturn, label:config.inboxOrigin.label, inbox:true}
      : {kind:'context', path:from, label:arrival.label};
  }
} else if (arrivedPath && memory.origins[arrivedPath]?.inbox === true) {
  // A copied task URL carries view state but does not prove a click from the inbox.
  const type = performance.getEntriesByType('navigation')[0]?.type;
  if (type !== 'reload' && type !== 'back_forward') delete memory.origins[arrivedPath];
}
persist();
function installNavigationControls(root) {
  const toggle = root.querySelector('[data-testid=trial-navigation-toggle]');
  const desktopStart = toggle?.parentElement;
  const mobileStart = root.querySelector('.trial-global-start');
  const panel = root.querySelector('[data-testid=trial-sidebar-panel]');
  const close = panel?.querySelector('[data-testid=trial-drawer-close]');
  if (!toggle || !mobileStart || !panel || !close) return;
  const mobile = matchMedia('(max-width:900px)');
  const nativePopover = typeof panel.showPopover === 'function';
  const controller = new AbortController();
  const signal = controller.signal;
  const update = () => {
    const open = mobile.matches && nativePopover ? panel.matches(':popover-open') : !memory.collapsed;
    const label = mobile.matches ? open ? config.closeNavigation : config.openNavigation
      : memory.collapsed ? config.expand : config.collapse;
    root.dataset.sidebarCollapsed = String(memory.collapsed);
    root.dataset.drawerOpen = String(mobile.matches && open);
    toggle.setAttribute('aria-expanded', String(open));
    toggle.setAttribute('aria-label', label);
    toggle.title = label;
    toggle.querySelector('.q-icon').textContent = mobile.matches ? 'menu'
      : memory.collapsed ? 'chevron_right' : 'chevron_left';
  };
  const adapt = () => {
    const toggleHadFocus = document.activeElement === toggle;
    const closeHadFocus = document.activeElement === close;
    const panelHadFocus = panel.contains(document.activeElement);
    if (nativePopover && panel.matches(':popover-open')) panel.hidePopover();
    const start = mobile.matches ? mobileStart : desktopStart;
    if (toggle.parentElement !== start) start.prepend(toggle);
    if (mobile.matches && nativePopover) {
      panel.setAttribute('popover', 'auto');
      toggle.setAttribute('popovertarget', panel.id);
      close.setAttribute('autofocus', '');
      root.dataset.drawerMode = 'mobile';
    } else {
      panel.removeAttribute('popover');
      toggle.removeAttribute('popovertarget');
      close.removeAttribute('autofocus');
      root.dataset.drawerMode = mobile.matches ? 'static' : 'desktop';
    }
    toggle.hidden = mobile.matches && !nativePopover;
    update();
    if (toggleHadFocus || mobile.matches && panelHadFocus || closeHadFocus && !mobile.matches) {
      toggle.focus({preventScroll:true});
    }
  };
  toggle.addEventListener('click', () => {
    if (!mobile.matches) {memory.collapsed = !memory.collapsed;persist();update();}
    // On mobile the native popovertarget action owns open/close and Escape.
  }, {signal});
  close.addEventListener('click', () => {
    if (nativePopover && panel.matches(':popover-open')) panel.hidePopover();
    toggle.focus({preventScroll:true});
  }, {signal});
  panel.addEventListener('toggle', event => {
    update();
    if (event.newState === 'open' && mobile.matches) close.focus({preventScroll:true});
  }, {signal});
  mobile.addEventListener('change', adapt, {signal});
  window.addEventListener('pagehide', () => controller.abort(), {once:true});
  adapt();
  return update;
}
function installSiteSettings(root) {
  const settings = root.querySelector('[data-testid=trial-site-settings]');
  const toggle = settings?.querySelector('summary');
  if (!settings || !toggle) return;
  const mobile = matchMedia('(max-width:900px)');
  const controller = new AbortController();
  const signal = controller.signal;
  const adapt = () => {
    const focused = settings.contains(document.activeElement);
    settings.open = !mobile.matches;
    if (focused && mobile.matches) toggle.focus({preventScroll:true});
    else if (document.activeElement === toggle && !mobile.matches)
      settings.querySelector('button,a[href]')?.focus({preventScroll:true});
  };
  // On compact screens the settings panel floats over the first task.
  const dismissOutside = event => {
    // WebKit can focus the outer layout between a press on a toolbar icon and its click.
    if (event.type === 'focusin' && settings.matches(':active')) return;
    if (!mobile.matches || !settings.open || settings.contains(event.target)
        || document.querySelector('dialog[open],.q-dialog')) return;
    settings.open = false;
  };
  document.addEventListener('pointerdown', dismissOutside, {signal});
  document.addEventListener('focusin', dismissOutside, {signal});
  settings.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !event.defaultPrevented && mobile.matches && settings.open
        && !document.querySelector('dialog[open],.q-dialog')) {
      settings.open = false;
      toggle.focus({preventScroll:true});
      event.preventDefault();
      event.stopPropagation();
    }
  }, {signal});
  mobile.addEventListener('change', adapt, {signal});
  window.addEventListener('pagehide', () => controller.abort(), {once:true});
  adapt();
}
function install() {
  const root = document.querySelector('.trial-navigation-enabled');
  const back = root?.querySelector('[data-testid=trial-context-back]');
  if (!root || !back) return false;
  const updateNavigationControls = installNavigationControls(root);
  installSiteSettings(root);
  if (focusArrival) {
    focusArrival = false;
    requestAnimationFrame(() => requestAnimationFrame(() => {
      if (document.activeElement && document.activeElement !== document.body) return;
      document.getElementById('main-content')?.focus({preventScroll:true});
    }));
  }
  const path = current();
  const remembered = path && memory.origins[path];
  const candidateOrigin = safe(remembered?.path);
  const primaryPage = config.entryKind ? config.entryKind === 'root' : config.primary.includes(location.pathname);
  const inboxCandidate = candidateOrigin && pathname(candidateOrigin) === inboxPath;
  const verifiedOrigin = !inboxCandidate || (remembered?.inbox === true && candidateOrigin === inboxReturn);
  const origin = !primaryPage && candidateOrigin && verifiedOrigin && (config.originParents || []).some(parent => {
    const expected=new URL(parent,location.origin), actual=new URL(candidateOrigin,location.origin);
    return expected.pathname===actual.pathname && [...expected.searchParams].every(([key,value])=>actual.searchParams.get(key)===value);
  }) ? candidateOrigin : null;
  const target = origin || config.parent;
  const sameParent = target === config.parent || (config.parent === '/members' && pathname(target) === '/members');
  function updateBackCaption() {
    if (!target || target === path) return;
    const originTitle = origin && (inboxCandidate ? config.inbox || config.inboxOrigin.label
      : config.labels[origin] || (sameParent && config.fallbackLabel) || config.labels[pathname(origin)] || remembered?.label);
    back.textContent = config.back + ' ' + (originTitle || config.fallbackLabel || name(target));
  }
  root.addEventListener('sy-navigation-labels', ({detail}) => {
    for (const key of ['title','labels','back','fallbackLabel','inbox','expand','collapse',
      'openNavigation','closeNavigation','navigationUnavailable']) config[key] = detail[key];
    updateNavigationControls?.();
    updateBackCaption();
    const theme = root.querySelector('[data-sy-theme-toggle]');
    if (theme) {
      const label = theme.getAttribute('aria-pressed') === 'true' ? theme.dataset.actionLight : theme.dataset.actionDark;
      theme.setAttribute('aria-label', label);
      theme.title = label;
    }
  });
  if (target && target !== path) {
    back.href = target;
    // A selected roster still belongs to My duties. Keep its query on Back.
    back.classList.toggle('is-parent-return', sameParent);
    // The saved return path survives a language change. Resolve its caption in the current language.
    updateBackCaption();
    back.style.removeProperty('display');
    back.classList.remove('hidden');
    back.hidden = false;
  } else {
    back.hidden = true;
  }
  // Replace only duplicated page-level "Back to..." links. Do not touch dialog
  // buttons, recovery controls, results, submit actions or domain links in cards.
  const cleanBackLinks = () => {
    // The existing editor supplies its actual mode after its authorized source
    // is loaded. Preserve that mode on ancestor links without another DB read.
    const mode=root.querySelector('[data-roster-mode]')?.dataset.rosterMode;
    if (['weekly','cp','custom'].includes(mode)) {
      const base=location.pathname.startsWith('/members/head/rosters')?'/members/head/rosters':'/rosters';
      for (const link of root.querySelectorAll('.trial-breadcrumbs a[href]')) {
        const url=new URL(link.getAttribute('href'),location.origin);
        if ([base,base+'/history'].includes(url.pathname)) {
          if(mode==='weekly')url.searchParams.delete('mode');else url.searchParams.set('mode',mode);
          link.setAttribute('href',url.pathname+url.search+url.hash);
        }
      }
    }
    // The shared full roster editor owns the exact mode/history/page return.
    // Its Head composition must keep that button, rather than add a second Back.
    if (root.querySelector('[data-testid=roster-back-to-list]')) {
      back.hidden = true;
      return;
    }
    const receiptReturn = origin && inboxCandidate
      ? [...document.querySelectorAll('[data-inbox-receipt-return]')].find(link => safe(link.getAttribute('href')) === origin)
      : null;
    if (origin && inboxCandidate) {
      if (receiptReturn) receiptReturn.hidden = false;
      for (const control of document.querySelectorAll('[data-inbox-receipt-next]')) {
        control.hidden = safe(control.dataset.inboxReceiptNext) !== origin;
      }
      back.hidden = Boolean(receiptReturn);
    }
    const links = [...root.querySelectorAll(':scope > a:not([data-testid=trial-context-back]), .trial-page-content > a, .member-workbench-header-actions > a, .sy-page-shortcuts > a')]
      .filter(link => !link.closest('dialog,.q-dialog,[role=dialog]')
        && !link.hasAttribute('data-inbox-receipt-return') && /^(返回|Return to\b|Back to\b)/i.test(link.textContent.trim()));
    for (const link of links) {
      if (!safe(link.getAttribute('href'))) continue;
      link.dataset.trialReturnLink = 'true';
      if (origin || primaryPage) link.hidden = true;
    }
    // Peer destinations opened from navigation have no workflow to return to.
    if (!origin && primaryPage) {
      back.hidden = true;
      return;
    }
    // A direct entry has no remembered origin. Keep the page's own return
    // route rather than replacing it with a less specific guessed parent.
    if (!origin && links.some(link => safe(link.getAttribute('href')))) {
      back.hidden = true;
      return;
    }
  };
  cleanBackLinks();
  const backLinks = new MutationObserver(cleanBackLinks);
  backLinks.observe(origin && inboxCandidate ? document.body : root,{childList:true,subtree:true});
  window.addEventListener('pagehide',()=>backLinks.disconnect(),{once:true});
  const stored = path && memory.views[path];
  if (!arrivedAtInboxFocus && stored && Number.isFinite(stored.scroll) && stored.scroll > 0) {
    let stopped = false;
    let timer;
    const interaction = new AbortController();
    const stop = () => {
      if (stopped) return;
      stopped = true;
      observer.disconnect();
      clearTimeout(timer);
      interaction.abort();
    };
    const restore = () => {
      if (stopped) return;
      if (document.documentElement.scrollHeight >= stored.scroll + innerHeight) {
        window.scrollTo({top:stored.scroll,behavior:'instant'});stop();
      }
    };
    const observer = new MutationObserver(restore);
    observer.observe(root,{subtree:true,childList:true});
    // Hover can mutate animated icons before pointerdown. Never restore an
    // old position after the user has begun targeting a control.
    for (const type of ['wheel','pointerover','pointermove','pointerdown','keydown']) {
      window.addEventListener(type,stop,{once:true,passive:true,capture:true,signal:interaction.signal});
    }
    window.addEventListener('pagehide',stop,{once:true,signal:interaction.signal});
    timer = setTimeout(stop,5000);
    restore();
  }
  let pendingNavigation = null;
  const prepareNavigation = (link, destination) => {
    const from = current();
    pendingNavigation = null;
    if (!destination || !from) return;
    const sectionNavigation = link.matches('[data-trial-primary],.trial-brand-link,.trial-global-brand')
      || link.closest('.trial-breadcrumbs');
    if (destination === from && !sectionNavigation) return;
    pendingNavigation = {from,destination,label:config.title,kind:sectionNavigation ? 'section'
      : link.matches('[data-testid=trial-context-back],[data-trial-return-link]') ? 'back' : 'context'};
    if (pathname(from) === inboxPath && inboxFocus.test(link.dataset.inboxFocus || '')) {
      pendingNavigation.inboxFocus = link.dataset.inboxFocus;
    }
  };
  window.__syNavigateApproved = (destination, inboxNext = false) => {
    const fixed = safe(destination, true);
    if (!fixed) {
      pendingNavigation = null;
      window.Quasar?.Notify?.create({message:config.navigationUnavailable,type:'warning'});
      return;
    }
    if (inboxNext) {
      const from = current();
      if (!from || !window.__syHasInboxOrigin() || !inboxTask.test(pathname(fixed))) return;
      pendingNavigation = {from, destination:fixed, label:config.title, kind:'context', inboxNext:true};
      window.location.assign(fixed);
      return;
    }
    // Utility pages outside the member workspace have no workflow origin.
    if (!(config.utilityRoutes || []).includes(fixed)) {
      const link=[...root.querySelectorAll('a[data-sy-guarded-navigation]')]
        .find(item=>safe(item.getAttribute('href'))===fixed);
      if(link)prepareNavigation(link,fixed);
      else pendingNavigation = {from:current(),destination:fixed,label:config.title,kind:'context'};
    } else pendingNavigation = null;
    window.location.assign(fixed);
  };
  document.addEventListener('click', event => {
    if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    const link = event.target.closest('a[href]');
    if (!link || link.hasAttribute('data-sy-guarded-navigation') ||
      (link.target && link.target.toLowerCase() !== '_self') || link.hasAttribute('download')) return;
    prepareNavigation(link,safe(link.getAttribute('href')));
  },true);
  window.addEventListener('pagehide',() => {
    saveView();trim();
    if (pendingNavigation) memory.pendingNavigation = pendingNavigation;
    persist();
  });
  return true;
}
if (!install()) {
  const observer = new MutationObserver(() => {if (install()) observer.disconnect();});
  observer.observe(document.documentElement,{childList:true,subtree:true});
  setTimeout(() => observer.disconnect(),5000);
}
