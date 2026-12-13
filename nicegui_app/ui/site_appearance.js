(() => {
  'use strict';

  const root = document.documentElement;
  const storageKey = 'sy:site-appearance:v1';
  const palettes = new Set(['default', 'coast', 'woodland']);
  const backgrounds = Object.freeze({
    default: '',
    plain: 'none',
    coast: "linear-gradient(160deg, #edf6f8, #c3dee4 58%, #eef3ef)",
    woodland: "linear-gradient(145deg, #fbf8e9, #d9e6d4 53%, #b6cfc2)",
  });
  const fixedPaths = new Set([
    '/', '/demo', '/dashboard', '/devotional', '/getting-started', '/guide', '/handover',
    '/platform', '/engineering', '/system-architecture', '/support',
    '/adjustments', '/audit', '/access-control', '/prefects', '/settings',
    '/rosters', '/rosters/history', '/rosters/new',
    '/members', '/members/setup', '/members/availability', '/members/availability-collections',
    '/members/rosters',
    '/members/reading', '/members/devotional', '/members/notifications',
    '/members/attendance', '/members/exchanges', '/members/exchanges/new',
    '/members/cover/new', '/members/reciprocal', '/members/reciprocal/new',
    '/members/security', '/members/security/attendance', '/members/security/coordination',
    '/members/security/data-lifecycle', '/members/security/deadlines',
    '/members/security/delivery', '/members/security/identities', '/members/security/manage',
    '/members/security/obligations', '/members/security/occupancy', '/members/security/transfers',
    '/members/support', '/members/help', '/members/head', '/members/head/settings',
    '/members/head/published', '/members/head/availability', '/members/head/availability/manage',
    '/members/head/availability-collections', '/members/head/departures', '/members/head/exchanges',
    '/members/head/memberships', '/members/head/policy-migration', '/members/head/reciprocal',
    '/members/head/reports', '/members/head/rosters', '/members/head/rosters/history',
  ]);
  const detailPaths = new Map([
    ['/rosters/', 'roster-detail'],
    ['/members/head/rosters/', 'head-roster-detail'],
    ['/members/exchanges/', 'exchange-detail'],
    ['/members/reciprocal/', 'return-cover-detail'],
    ['/members/attendance/history/', 'attendance-detail'],
    ['/members/security/attendance/history/', 'security-attendance-detail'],
    ['/members/head/exchanges/', 'head-exchange-detail'],
    ['/members/head/reciprocal/', 'head-return-cover-detail'],
    ['/members/head/availability/manage/', 'head-availability-person'],
    ['/members/head/availability/requests/', 'head-availability-request'],
    ['/members/head/availability-collections/', 'head-availability-collection'],
    ['/members/availability-collections/', 'availability-collection'],
  ]);
  const separateDetailPages = new Map([
    ['roster-detail', ['adjustments']],
    ['exchange-detail', ['reversal']],
    ['return-cover-detail', ['return', 'confirm-return', 'planning', 'reversal', 'waiver']],
    ['head-return-cover-detail', ['planning']],
  ]);
  const rosterModePaths = [
    '/rosters', '/rosters/history', '/members/head/rosters', '/members/head/rosters/history',
  ];
  const rosterModes = ['cp', 'custom'];
  const pageKeys = new Set([
    ...fixedPaths,
    ...detailPaths.values(),
    ...[...separateDetailPages].flatMap(([page, suffixes]) => suffixes.map((suffix) => page + '/' + suffix)),
    ...rosterModePaths.flatMap((path) => rosterModes.map((mode) => path + ':' + mode)),
  ]);
  const isBackground = (key) => typeof key === 'string' && Object.hasOwn(backgrounds, key);

  function pageKey() {
    const path = location.pathname.replace(/\/$/, '') || '/';
    if (path === '/members/head') {
      const query = new URLSearchParams(location.search);
      if (query.get('task') === 'settings') return '/members/head/settings';
      if (query.get('task') === 'published' || query.has('publication')) return '/members/head/published';
    }
    if (rosterModePaths.includes(path)) {
      const mode = new URLSearchParams(location.search).get('mode');
      if (rosterModes.includes(mode)) return path + ':' + mode;
    }
    if (fixedPaths.has(path)) return path;
    for (const [prefix, key] of detailPaths) {
      if (!path.startsWith(prefix)) continue;
      const [identity, suffix, extra] = path.slice(prefix.length).split('/');
      if (identity && !suffix) return key;
      if (identity && !extra && separateDetailPages.get(key)?.includes(suffix)) return key + '/' + suffix;
      return null;
    }
    return null;
  }

  function storedAppearance() {
    let saved = {};
    try {
      const raw = localStorage.getItem(storageKey);
      if (raw && raw.length <= 8192) saved = JSON.parse(raw) || {};
    } catch (_) {
      // A blocked or damaged local store falls back to the original look.
    }
    const pages = {};
    for (const key of pageKeys) {
      const value = saved.pages?.[key];
      if (isBackground(value)) pages[key] = value;
    }
    return {
      palette: palettes.has(saved.palette) ? saved.palette : 'default',
      background: isBackground(saved.background) ? saved.background : 'default',
      pages,
    };
  }

  let choices = storedAppearance();

  function setBackground(property, attribute, key) {
    const image = backgrounds[key];
    if (image) {
      root.style.setProperty(property, image);
      root.dataset[attribute] = key;
    } else {
      root.style.removeProperty(property);
      delete root.dataset[attribute];
    }
  }

  function applyAppearance() {
    if (choices.palette === 'default') delete root.dataset.sySitePalette;
    else root.dataset.sySitePalette = choices.palette;
    const page = pageKey();
    const reading = page === '/devotional' || page === '/members/devotional' || page === '/members/reading';
    const background = choices.pages[page] ?? (reading && choices.background === 'plain' ? 'default' : choices.background);
    setBackground('--sy-page-background', 'syPageBackground',
      background === 'default' && !reading ? 'plain' : background);
    setBackground('--sy-site-sidebar-background', 'sySiteSidebarBackground',
      choices.background === 'default' ? 'plain' : choices.background);
  }

  function refreshControls(dialog) {
    const page = pageKey();
    dialog.querySelector('[data-sy-appearance-field="palette"]').value = choices.palette;
    dialog.querySelector('[data-sy-appearance-field="global"]').value = choices.background;
    const control = dialog.querySelector('[data-sy-appearance-field="page"]');
    control.disabled = page === null;
    control.value = choices.pages[page] ?? 'inherit';
  }

  document.addEventListener('click', (event) => {
    const opener = event.target.closest?.('.sy-site-appearance-trigger');
    if (opener) {
      const dialog = document.getElementById(opener.getAttribute('aria-controls'));
      if (!dialog || dialog.open) return;
      refreshControls(dialog);
      dialog.addEventListener('close', () => opener.focus({preventScroll: true}), {once: true});
      // Let the native dialog restore focus inside the settings panel on WebKit.
      opener.focus({preventScroll: true});
      dialog.showModal();
    }
    event.target.closest?.('.sy-site-appearance-close')?.closest('dialog')?.close();
  });

  document.addEventListener('change', (event) => {
    const control = event.target.closest?.('[data-sy-appearance-field]');
    const dialog = control?.closest('.sy-site-appearance-dialog');
    if (!dialog) return;
    const {value} = control;
    switch (control.dataset.syAppearanceField) {
      case 'palette':
        if (!palettes.has(value)) return;
        choices.palette = value;
        break;
      case 'global':
        if (!isBackground(value)) return;
        choices.background = value;
        break;
      case 'page': {
        const page = pageKey();
        if (!page || (value !== 'inherit' && !isBackground(value))) return;
        if (value === 'inherit') delete choices.pages[page];
        else choices.pages[page] = value;
        break;
      }
      default:
        return;
    }
    applyAppearance();
    const status = dialog.querySelector('.sy-appearance-storage-status');
    try {
      localStorage.setItem(storageKey, JSON.stringify(choices));
      status.hidden = true;
    } catch (_) {
      status.hidden = false;
    }
  });

  window.addEventListener('storage', (event) => {
    if (event.key !== storageKey && event.key !== null) return;
    choices = storedAppearance();
    applyAppearance();
    const dialog = document.querySelector('.sy-site-appearance-dialog[open]');
    if (dialog) refreshControls(dialog);
  });
  window.addEventListener('popstate', applyAppearance);
  applyAppearance();
})();
