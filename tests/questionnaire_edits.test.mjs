// Run with Node 24: node --test tests/questionnaire_edits.test.mjs
import assert from 'node:assert/strict';
import {registerHooks} from 'node:module';
import test from 'node:test';

// NiceGUI exposes this dependency by its bare name in the browser.
const hooks = registerHooks({resolve(name, context, next) {
  if (name === 'availability_form_validation') {
    return {url: new URL('../nicegui_app/ui/availability_form_validation.js', import.meta.url).href, shortCircuit: true};
  }
  return next(name, context);
}});
const {default: form} = await import('../nicegui_app/ui/availability_form.js');
hooks.deregister();

function questionnaire(t, saved = true) {
  const events = [];
  const timers = new Map();
  let id = 0;
  t.mock.method(globalThis, 'setTimeout', (fn, delay) => {
    timers.set(++id, {fn, delay});
    return id;
  });
  t.mock.method(globalThis, 'clearTimeout', key => timers.delete(key));
  const initial = {
    state: 'ready', identity: {personId: 'example', membershipVersion: 1},
    collection: {collectionId: 'sample', version: 1, definitionVersion: 1},
    response: {revision: 1, weekdays: ['MONDAY'], firstEver: false, answerKind: 'weekdays', explanation: 'Original'},
  };
  if (!saved) initial.response = null;
  const labels = {FRIDAY: 'Fri', added: '+', applicationSavedPrefix: 'Current ', applicationApplied: 'applied'};
  const vm = {...form.data.call({initial, labels, initialLocale: 'en', initialGeneration: 'test'}),
    ...form.methods, connected: true, $emit: (name, payload) => events.push({name, payload})};
  for (const [key, get] of Object.entries(form.computed)) Object.defineProperty(vm, key, {get});
  return {events, timers, vm};
}

test('correcting a saved reply reads once and separates the receipt from current approval', t => {
  const {vm, events, timers} = questionnaire(t);
  vm.draft.explanation = 'Corrected';
  vm.edited();
  vm.submit();
  const {commandId} = events[0].payload.intent;
  vm.acknowledge(vm.generation, commandId, {outcome: 'committed', receipt: {
    commandId, committed: true, personId: 'example', collectionId: 'sample',
    responseRevision: 2, application: {status: 'pending'},
  }});
  vm.toggleDay('FRIDAY', true);
  vm.toggleDay('TUESDAY', true);
  assert.equal(timers.size, 1);
  const [timer] = timers.values();
  assert.equal(timer.delay, 180);
  timer.fn();
  vm.toggleDay('TUESDAY', false);
  vm.submit();
  assert.deepEqual(events.map(e => e.name), ['submit', 'reload_context']);
  const {readId, connectionEpoch} = events[1].payload;
  vm.contextResult(vm.generation, {...vm.view, response: {...vm.saved,
    application: {status: 'applied', afterDays: ['MONDAY']}}}, readId, connectionEpoch);
  assert.equal(vm.applicationText, 'Current applied');
  assert.equal(vm.receipt.application.status, 'pending');
  assert.deepEqual(vm.changes, ['+Fri']);
  vm.restore();
  assert.deepEqual(vm.draft.weekdays, ['MONDAY']);
  assert.equal(vm.dirty, false);
  vm.submit();
  assert.equal(events.length, 2);
});

test('invalid corrections and undo retain the saved receipt and pending backup', t => {
  const {vm, events} = questionnaire(t);
  vm.$nextTick = callback => callback();
  vm.$el = {querySelector: () => null};
  vm.draft.explanation = 'Corrected';
  vm.edited();
  vm.submit();
  const {commandId} = events[0].payload.intent;
  vm.acknowledge(vm.generation, commandId, {outcome: 'committed', receipt: {
    commandId, committed: true, personId: 'example', collectionId: 'sample',
    responseRevision: 2, backupStatus: 'pending',
  }});
  vm.reloadContext();
  const {readId, connectionEpoch} = events[1].payload;
  vm.contextResult(vm.generation, {...vm.view, response: vm.saved}, readId, connectionEpoch);
  vm.toggleDay('MONDAY', false);
  vm.submit();
  assert.equal(vm.state, 'invalid');
  assert.ok(vm.committedReceipt);
  vm.restore();
  assert.ok(vm.committedReceipt);
  assert.equal(vm.receipt.commandId, commandId);
  assert.equal(vm.receipt.backupStatus, 'pending');
  assert.deepEqual(events.map(e => e.name), ['submit', 'reload_context']);
});

test('a conflict keeps unsaved days and requires a fresh confirmation against the new reply', t => {
  const {vm, events} = questionnaire(t);
  vm.toggleDay('FRIDAY', true);
  vm.submit();
  const {commandId} = events[0].payload.intent;
  vm.acknowledge(vm.generation, commandId, {outcome: 'not_committed', code: 'conflict'});
  assert.equal(events[1].name, 'reload_context');
  const {readId, connectionEpoch} = events[1].payload;
  vm.contextResult(vm.generation, {...vm.view, response: {...vm.saved, revision: 2,
    weekdays: ['TUESDAY']}}, readId, connectionEpoch);
  assert.equal(vm.newerSaved, true);
  assert.deepEqual(vm.draft.weekdays, ['MONDAY', 'FRIDAY']);
  assert.equal(events.length, 2);
  vm.submit();
  assert.equal(events[2].payload.intent.expectedResponseRevision, 2);
  assert.notEqual(events[2].payload.intent.commandId, commandId);
});

test('a first reply crossing the end of term stays copyable until the student discards it', t => {
  const {vm, events} = questionnaire(t, false);
  Object.assign(vm.draft, {firstEver: true, answerKind: 'weekdays', weekdays: ['FRIDAY'], explanation: 'My notes'});
  vm.edited();
  vm.submit();
  const {commandId} = events[0].payload.intent;
  vm.acknowledge(vm.generation, commandId, {outcome: 'not_committed', code: 'conflict'});
  const {readId, connectionEpoch} = events[1].payload;
  vm.contextResult(vm.generation, {...vm.view, state: 'closed', appointmentEnded: true,
    currentCollectionId: 'next'}, readId, connectionEpoch);
  assert.equal(vm.canSubmit, false);
  assert.equal(vm.newerSaved, false);
  assert.equal(vm.dirty, true);
  assert.equal(vm.draft.explanation, 'My notes');
  let focused;
  vm.$nextTick = callback => callback();
  vm.$el = {querySelector: selector => ({focus() { focused = selector; }})};
  vm.restore();
  assert.equal(vm.dirty, false);
  assert.equal(vm.draft.explanation, '');
  assert.equal(focused, '[data-testid=form-current-year]');
  assert.equal(events.length, 2);
});
