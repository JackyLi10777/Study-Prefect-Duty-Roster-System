// Exercise the actual component: a notice for A must never display global latest B.
import assert from 'node:assert/strict';
import component from '../nicegui_app/ui/member_live.js';

globalThis.document = {hidden: false};
globalThis.location = {origin: 'https://synthetic.example.test'};
Object.defineProperty(globalThis, 'navigator', {configurable: true, value: {onLine: true}});
let timer = 0;
globalThis.setTimeout = () => ++timer;
globalThis.clearTimeout = () => {};
globalThis.Vue = {h(tag, props, children) {
  if (children === undefined && (typeof props === 'string' || Array.isArray(props))) [props, children] = [{}, props];
  return {tag, props: props || {}, children};
}};
const flatten = node => !node || typeof node !== 'object' ? [] : Array.isArray(node) ? node.flatMap(flatten) : [node, ...flatten(node.children)];
const row = {post: 'study', seatIndex: 1, variableContext: true, postLabel: 'Study Room'};
function roster(id, date, name, version) {
  return {scheduleId: id, dates: [date], version, rows: [row], cells: [{...row, date, state: 'assigned', name,
    context: {displayLabel: id + ' room', serviceStart: '15:40', serviceEnd: '17:00'}}]};
}
const a = roster('A', '2027-01-04', 'Notice person', 2);
const b = roster('B', '2027-02-01', 'Other week person', 8);
const duty = {scheduleId: 'A', date: a.dates[0], post: 'study', seatIndex: 1, seat: 'study-1', version: 2,
  serviceStart: '15:40', serviceEnd: '17:00', room: '407'};
const emitted = [];
const vm = {home: true, shareOrigin: 'https://weave.example.test', noticePublication: 'A', initialNotice: {status: 'assigned', version: 2, dates: a.dates, duties: [duty], roster: a},
  initial: {readVersion: 'r1', membershipActive: true, name: 'Synthetic', ownDuties: [], latestPublishedRoster: b,
    posts: {study: 'Study Room'}, blockers: [], requests: [], referenceTime: '2027-01-04T00:00:00Z'},
  labels: new Proxy({locale: 'en'}, {get: (target, key) => target[key] || String(key)}),
  $emit: (event, packet) => emitted.push({event, packet}), $nextTick: fn => fn(), $el: {closest: () => null}};
Object.assign(vm, component.data.call(vm));
for (const [key, method] of Object.entries(component.methods)) vm[key] = method.bind(vm);
for (const [key, getter] of Object.entries(component.computed)) Object.defineProperty(vm, key, {get: () => getter.call(vm)});
vm.rosterOpen = true;
const rendered = () => flatten(component.render.call(vm));
const table = () => rendered().find(n => n.tag === 'table');
assert.equal(vm.cellText(row, a.dates[0]), 'Notice person');
assert.equal(vm.cellContext(row, a.dates[0]), 'A room · 15:40–17:00');
assert.equal(vm.visibleDuties[0].scheduleId, 'A');
assert(JSON.stringify(table()).includes('Notice person'));
assert(!JSON.stringify(table()).includes('Other week person'));
assert(rendered().some(n => n.tag === 'summary' && n.children === 'viewNoticeRoster'));
vm.prepareCaption();
assert(vm.caption.startsWith('captionUpdated\n'));
assert(!vm.caption.includes('captionPolicy'));
const first = {...vm, noticeRequested: false, snapshot: {...vm.snapshot,
  latestPublishedRoster: {...b, version: 1}}};
component.methods.prepareCaption.call(first);
assert(first.caption.includes('captionPolicy'));
first.snapshot.latestPublishedRoster.cells = [{...b.cells[0], state: 'day_closed'}];
component.methods.prepareCaption.call(first);
assert(!first.caption.includes('captionPolicy'));
assert(vm.caption.includes('4 January 2027') && vm.caption.includes('v2'));
assert(vm.caption.endsWith('https://weave.example.test/members?publication=A'));

// A revision refresh updates personal duties and full table together, clearing old share text.
vm.refresh('timer');
assert.equal(emitted.at(-1).packet.checkNotice, false);
const a3 = roster('A', a.dates[0], 'Updated notice person', 3);
vm.acknowledge(vm.sequence, {status: 'ok', changed: true, snapshot: {...vm.snapshot, readVersion: 'r2'},
  notice: {...vm.notice, version: 3, duties: [{...duty, version: 3}], roster: a3}});
assert.equal(vm.visibleDuties[0].version, 3);
assert.equal(vm.cellText(row, a.dates[0]), 'Updated notice person');
assert.equal(vm.caption, '');

// A newer month cannot be combined with an earlier notification. A home read
// already underway when leaving the calendar must not bring back old actions.
vm.snapshot.rosterRevision = 'week-3';
vm.selectDutyView('calendar');
const month = vm.calendarMonth;
vm.calendarAcknowledge(vm.calendarSequence, {status: 'ok', snapshot: {month, duties: [], rosterRevision: 'week-4'}});
assert.equal(emitted.at(-1).event, 'refresh');
assert.notEqual(vm.calendarState, 'ok');
vm.selectDutyView('list');
assert.equal(vm.visibleDuties.length, 0);
assert(!table());
const older = vm.sequence;
vm.acknowledge(older, {status: 'ok', changed: false, snapshot: {readVersion: 'r2'}});
assert.equal(vm.visibleDuties.length, 0);
assert.equal(vm.sequence, older + 1);
vm.acknowledge(vm.sequence, {status: 'ok', changed: true, snapshot: {...vm.snapshot, readVersion: 'r3', rosterRevision: 'week-4'},
  notice: {...vm.notice, version: 4, duties: [{...duty, version: 4}], roster: {...a3, version: 4}}});
assert.equal(vm.visibleDuties[0].version, 4);
assert.equal(new URL(vm.href(vm.visibleDuties[0]), location.origin).searchParams.get('version'), '4');

// No assignments is different from unavailable: permitted empty notice still has a team roster.
vm.notice = {status: 'empty', duties: [], version: 3, dates: a.dates, roster: a3};
assert.equal(vm.visibleDuties.length, 0);
assert(table());
vm.rosterOpen = false;
vm.snapshot.blockers = [{code: 'EXCHANGE_POLICY_REQUIRED'}];
const noticeText = () => rendered().find(n => n.props['data-testid'] === 'notice-duty-status').children;
assert.equal(noticeText(), 'relatedEmpty');
assert(!rendered().some(n => n.props['data-testid'] === 'member-duty-list-view'));
assert(component.data.call({...vm, initialNotice: vm.notice}).rosterOpen);
vm.notice.roster = {...a3, cells: [{...a3.cells[0], state: 'day_closed', name: null}]};
assert.equal(noticeText(), 'relatedClosed');
assert(!rendered().some(n => n.children === 'policy'));
vm.rosterOpen = true;
assert.equal(noticeText(), 'relatedClosed');
vm.snapshot.blockers = [];
for (const status of ['withdrawn', 'unavailable', 'failed']) {
  vm.notice = {...vm.notice, status, roster: b};
  assert.equal(table(), undefined, status);
  const ids = rendered().map(n => n.props['data-testid']);
  assert(!ids.includes('member-duty-calendar-view'));
  assert.equal(ids.includes('notice-duty-home'), status !== 'failed');
  assert.equal(ids.includes('notice-duty-retry'), status === 'failed');
  if (status === 'failed') assert(!ids.includes('member-refresh'));
  const period = rendered().find(n => n.props['data-testid'] === 'notice-duty-version');
  if (status === 'withdrawn') {
    const statusRow = period.children.at(-1);
    assert.equal(statusRow.props.role, 'status');
    assert.equal(statusRow.children[0], 'relatedWithdrawn');
    assert.equal(statusRow.children[1].children, 'v3');
  } else assert.equal(period, undefined);
  assert.equal(vm.cellText(row, b.dates[0]), '');
  vm.caption = ''; vm.prepareCaption(); assert.equal(vm.caption, '');
}
vm.notice = {status: 'assigned', duties: [duty], dates: a.dates, version: 2};
assert.equal(table(), undefined); // absent roster never falls back to B

// Failed notice retries on the normal clock even when the home revision stays unchanged.
vm.notice = {status: 'failed'};
const beforeRetry = emitted.length;
vm.refresh('timer');
assert.equal(emitted.at(-1).packet.checkNotice, true);
vm.refresh('manual'); vm.refresh('manual');
vm.acknowledge(vm.sequence, {status: 'ok', changed: false, snapshot: {readVersion: 'r2'},
  notice: {status: 'assigned', duties: [duty], dates: a.dates, version: 3, roster: a3}});
assert.equal(emitted.length, beforeRetry + 2); // one queued follow-up, no parallel read
const current = vm.sequence;
vm.acknowledge(current - 1, {status: 'ok', changed: false, notice: {status: 'empty', roster: b}});
assert.equal(vm.notice.roster.scheduleId, 'A');
vm.acknowledge(current, {status: 'stale'});
assert.equal(table(), undefined);
assert(rendered().some(n => n.props['data-testid'] === 'member-stale'));
assert(!rendered().some(n => n.props['data-testid'] === 'member-refresh'));
assert(rendered().some(n => n.props['data-testid'] === 'notice-duty-retry'));
navigator.onLine = false;
assert(rendered().some(n => n.children === 'noticeOffline'));
assert(!rendered().some(n => n.props['data-testid'] === 'notice-duty-retry'));
navigator.onLine = true;

// Never retain old notice data if a changed home reply lacks its selected-notice projection.
vm.refresh('manual');
vm.acknowledge(vm.sequence, {status: 'ok', changed: true, snapshot: {...vm.snapshot, readVersion: 'r3'}});
assert.equal(vm.notice.status, 'failed');
assert.equal(table(), undefined);
assert(rendered().some(n => n.props['data-testid'] === 'notice-duty-retry'));

// Ordinary home remains the latest-published projection.
vm.noticePublication = undefined;
assert.equal(vm.cellText(row, b.dates[0]), 'Other week person');
assert(JSON.stringify(table()).includes('Other week person'));
vm.prepareCaption();
assert(vm.caption.includes('1 February 2027') && vm.caption.includes('v8'));
assert(vm.caption.endsWith('https://weave.example.test/members?publication=B'));
vm.shareOrigin = '';
vm.prepareCaption();
assert(!vm.caption.includes('https://') && !vm.caption.includes('/members'));
assert(vm.caption.includes('1 February 2027') && vm.caption.includes('v8'));
console.log('PASS: selected notice full roster, cells, captions, empty/denied/withdrawn/failed, revision refresh, coalescing and late replies; normal home stays latest');
