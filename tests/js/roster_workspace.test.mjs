import test from "node:test";
import assert from "node:assert/strict";
import workspace from "../../nicegui_app/ui/roster_workspace.js";

test("date summaries retain pending, vacancy, unavailable and full-day closure semantics", () => {
  const state = {labels:{pending:"Unsaved",vacant:"Vacant",unavailable:"Unavailable",day_closed:"Closed all day"},
    model:{days:[{id:"a"},{id:"b"},{id:"c"}], cells:[
      {day:"a",state:"vacant",pending:true},{day:"a",state:"unavailable"},{day:"a",state:"business_closed"},
      {day:"b",state:"day_closed",pending:true},{day:"b",state:"day_closed"},{day:"c",state:"assigned"}]}};
  assert.deepEqual(workspace.computed.daySummaries.call(state), {
    a:"1 Unsaved · 1 Vacant · 1 Unavailable",b:"1 Unsaved · Closed all day",c:""});
});

test("published seat opens direct adjustment once and waits for its close", () => {
  let calls = 0;
  const state = {model:{editable:false}, disabled:false, interactive:()=>true,
    emitAction(action) {assert.equal(action,"adjust"); assert.equal(this.selected,"seat"); calls++; return 5;},
    $nextTick() {assert.fail("no intermediate inspector");},
    closePanel() {this.focusReturned = true;}};
  workspace.methods.select.call(state, {id:"seat",state:"assigned"});
  assert.equal(state.selected,null);
  assert.equal(state.activeAction,5);
  state.disabled = workspace.computed.disabled.call(state);
  workspace.methods.select.call(state, {id:"seat",state:"assigned"});
  assert.equal(calls,1);
  workspace.methods.settle.call(state,5,"");
  assert.equal(state.activeAction,null);
  assert.equal(state.focusReturned,true);
});

test("late candidate replies never replace another seat or generation", () => {
  const state = {candidateSequence: 4, model: {generation: 2}, selected: "seat-a", people: [], loading: true};
  for (const [seq, gen, key] of [[3,2,"seat-a"],[4,1,"seat-a"],[4,2,"seat-b"]]) {
    workspace.methods.receiveCandidates.call(state, seq, gen, key, [{id:"wrong"}], "", [{id:"wrong-exclusion"}]);
    assert.deepEqual(state.people, []);
    assert.equal(state.loading, true);
    assert.equal(state.excluded, undefined);
  }
  workspace.methods.receiveCandidates.call(state, 4, 2, "seat-a", [{id:"valid"}], "");
  assert.deepEqual(state.people, [{id:"valid"}]);
  assert.equal(state.loading, false);
});

test("candidate search also filters excluded names, with bounded visible batches", () => {
  const state = {query:"測甲", labels: {reasons: {role:"Not eligible for this duty", period_limit:"Duty limit reached"}},
    people:[{name:"測甲",detail:"F4"},{name:"測乙",detail:"F4"}],
    excluded:[{name:"測甲新",detail:"F5",reasons:["role"]}], candidateLimit:20, excludedLimit:20};
  assert.equal(workspace.computed.matchingPeople.call(state).length,1);
  assert.equal(workspace.computed.matchingExcluded.call(state)[0].name,"測甲新");
  state.excluded.push({name:"測甲乙",detail:"F6",id:"internal-code",reasons:["period_limit"]});
  state.query = "  LIMIT ";
  assert.deepEqual(workspace.computed.matchingPeople.call(state), []);
  assert.deepEqual(workspace.computed.matchingExcluded.call(state).map(p => p.name), ["測甲乙"]);
  state.query = "internal-code";
  assert.deepEqual(workspace.computed.matchingExcluded.call(state), []);
  state.matchingPeople = Array.from({length:55}, (_,id)=>({id}));
  state.matchingExcluded = Array.from({length:40}, (_,id)=>({id}));
  assert.equal(workspace.computed.shownPeople.call(state).length,20);
  assert.equal(workspace.computed.shownExcluded.call(state).length,20);
  state.candidateLimit=60;
  workspace.watch.query.call(state);
  assert.equal(state.candidateLimit,20);
});

test("a move keeps no hidden selected panel so rejection is visible on the board", () => {
  const state = {moving: "source", selected: null, disabled: false, interactive: () => true,
    model: {editable:true}, moveSource:{id:"source",person:"one",state:"assigned"}, labels:{busy:"Checking"},
    emitAction(action, packet) {
      assert.equal(action, "transfer");
      assert.deepEqual(packet, {key:"source",target:"target"});
      return 8;
    }};
  state.moveTarget = workspace.methods.moveTarget.bind(state);
  workspace.methods.select.call(state, {id:"target",person:"two",state:"assigned"});
  assert.equal(state.selected, null);
  workspace.methods.settle.call(state, 8, "Invalid move");
  assert.equal(state.error, "Invalid move");
  assert.equal(state.activeAction, null);
});

test("a stale action acknowledgement cannot finish a newer action", () => {
  const state = {activeAction: 9, error:"", closePanel() {assert.fail("must remain open");}};
  workspace.methods.settle.call(state, 8, "");
  assert.equal(state.activeAction, 9);
});

test("changed CP dates select a real day; unchanged selection remains stable", () => {
  const state = {day:"2026-09-14",hiddenDates:[],model:{days:[]}};
  Object.defineProperty(state,"visibleDays",{get:()=>workspace.computed.visibleDays.call(state)});
  state.keepVisibleDay = workspace.methods.keepVisibleDay.bind(state);
  state.model.days = [{id:"2026-10-01"},{id:"2026-10-02"}];
  workspace.watch["model.days"].call(state, state.model.days);
  assert.equal(state.day, "2026-10-01");
  state.model.days = [{id:"2026-09-30"},{id:"2026-10-01"}];
  workspace.watch["model.days"].call(state, state.model.days);
  assert.equal(state.day, "2026-10-01");
});

test("locking emits intent without pretending the model was saved", () => {
  const state = {disabled:false,activeCell:{locked:false},emitAction(action, packet) {
    assert.equal(action,"lock"); assert.deepEqual(packet,{locked:true}); return 12;
  }};
  workspace.methods.toggleLock.call(state);
  assert.equal(state.activeAction,12);
  assert.equal(state.activeCell.locked,false);
  state.disabled = true;
  state.emitAction = () => assert.fail("no duplicate while awaiting acknowledgement");
  workspace.methods.toggleLock.call(state);
});
