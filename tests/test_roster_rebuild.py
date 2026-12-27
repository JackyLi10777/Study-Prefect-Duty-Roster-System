"""Rebuilds preserve the draft closures and apply missed duties to the right person and seat."""
from dataclasses import replace
from datetime import date, datetime, timedelta

import pytest

from nicegui_app.services.publication_types import ApprovalAttestation
from nicegui_app.services.workflow_types import PrefectInput, WorkflowError
from roster_policy import PrefectRole, SchoolDay
from roster_policy.configurable import ApprovedUnavailable, BusinessId, OrdinaryAllocation, ScheduleExceptions, row_for_seat
from tests.test_member_registration import admin, head_collection, setup

MONDAY = date(2026, 9, 7)


@pytest.fixture
def roster(head_collection, monkeypatch):
    workflow, head, _ = head_collection
    clock = [datetime(2026, 9, 1, 6)]
    monkeypatch.setattr(workflow, "_now", lambda: clock[0])
    op = admin(workflow)
    for index, suffix in enumerate("甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳"):
        role = PrefectRole.ASSISTANT_HEAD if index < 5 else PrefectRole.STUDY_PREFECT
        op.create_prefect(PrefectInput(name_zh="測試" + suffix, form="F.4", class_name="4A",
            role_code=role.value, available_days=tuple(day.name for day in SchoolDay)), command_id=f"person-{index}")
    rule = op.initialize_policy(2026, command_id="init").policy_revision
    return op, head, rule.policy, clock


def test_selected_notice_reuses_current_weeks_and_requires_the_history(roster, head_collection):
    from unittest.mock import patch

    from sqlalchemy import delete

    from nicegui_app.persistence.models import PublicationNoticeEventRecord
    from roster_core import publication

    workflow, head, _ = head_collection
    op, _, policy, _ = roster
    rule = replace(policy, businesses=tuple(
        replace(post, enabled=True, open_weekdays=(0,)) if post.business is BusinessId.STUDY_ROOM
        else replace(post, enabled=False) for post in policy.businesses))
    op.save_policy(2026, rule, expected_revision=1, command_id="weekly")
    for week in (0, 1):
        draft = op.create_dated_weekly_draft(2026, 2, MONDAY + timedelta(weeks=week),
                                             command_id=f"create-{week}").snapshot
        issued = op.publish_dated_draft(draft.schedule_id, expected_draft_version=1,
                                        command_id=f"publish-{week}").snapshot
    selected = issued.identity.value
    expected = head.home_snapshot(), head.publication_landing(selected)
    with patch.object(publication, "_decode_publication", wraps=publication._decode_publication) as decode:
        assert head.home_with_notice(selected) == expected
        assert len({call.args[0] for call in decode.call_args_list}) == decode.call_count == 2

    with workflow._session() as session:
        session.execute(delete(PublicationNoticeEventRecord))
        session.commit()
    home, notice = head.home_with_notice(selected)
    assert home == expected[0]
    assert notice == {"status": "failed"}


def test_reopened_seat_history_uses_the_rules_saved_at_the_time(roster):
    from roster_core.ordinary_allocation import OrdinaryAssignmentFact, OrdinaryHistory
    from roster_core.publication import (DraftSource, PublicationError, correct_publication,
                                         publication_candidate_review, validate_transition)
    from roster_policy.configurable import OrderedAllocation

    op, _, policy, _ = roster
    initial = op.create_dated_weekly_draft(2026, 1, MONDAY + timedelta(weeks=3), command_id="initial").snapshot
    people = initial.draft.people
    order = OrderedAllocation(tuple(p.id for p in people if p.role == PrefectRole.STUDY_PREFECT))
    rule = replace(policy, businesses=tuple(
        replace(post, enabled=True, open_weekdays=(0,), allocation_orders=((-1, order),))
        if post.business is BusinessId.STUDY_ROOM else replace(post, enabled=False)
        for post in policy.businesses))
    op.save_policy(2026, rule, expected_revision=1, command_id="rotation")
    draft = op.create_dated_weekly_draft(2026, 2, MONDAY, command_id="rotated").snapshot
    first = op.publish_dated_draft(draft.schedule_id, expected_draft_version=1, command_id="issue").snapshot
    friday = next(c.key for c in first.plan.cells if c.key.business is BusinessId.STUDY_ROOM
                  and c.key.duty_date.weekday() == 4)
    args = dict(people=first.plan.people, reason="Open", command_id="vacate", reopen=friday)
    second = correct_publication(first, {friday: None}, **args)

    # Older rotation rosters could retain a later limit without enforcing it.
    monday = next(c for c in first.plan.cells if c.state == "assigned")
    later = replace(monday.key, duty_date=MONDAY + timedelta(weeks=1))
    history = OrdinaryHistory((OrdinaryAssignmentFact("later", 1, monday.prefect_id, later, 1, (2, 1)),))
    original = replace(draft.draft, ordinary_history=history)
    source = DraftSource.capture(draft.schedule_id, 1, original)

    def historical(version):
        return replace(version, source=source, plan=replace(version.plan, ordinary_history=history))

    validate_transition(historical(first), historical(second), original)
    with pytest.raises(PublicationError, match="live eligibility"):
        correct_publication(historical(first), {friday: None}, ordinary_history=history, **args)
    review = publication_candidate_review(historical(first), friday, people=first.plan.people,
                                          reopen=True, ordinary_history=OrdinaryHistory(()))
    assert review.eligible


def test_closure_with_replacement_and_withdrawal_use_the_current_limit(roster):
    from nicegui_app.services.dated_editor import DatedEditor

    op, _, policy, _ = roster
    rule = replace(policy, businesses=tuple(
        replace(post, enabled=True, open_weekdays=(0, 4)) if post.business is BusinessId.STUDY_ROOM
        else replace(post, enabled=False) for post in policy.businesses))
    op.save_policy(2026, rule, expected_revision=1, command_id="week")
    early = op.create_dated_weekly_draft(2026, 2, MONDAY, command_id="early").snapshot
    seat = next(c for c in early.draft.cells if c.state == "assigned")
    friday = next(c.key for c in early.draft.cells if c.state == "assigned" and c.key.duty_date.weekday() == 4)
    limited = replace(rule, businesses=tuple(
        replace(post, open_weekdays=(0,)) if post.business is BusinessId.STUDY_ROOM else post
        for post in rule.businesses), allocation=OrdinaryAllocation(
            history_window="rolling_weeks", rolling_weeks=2, max_duties_per_period=1))
    op.save_policy(2026, limited, expected_revision=2, command_id="limit")
    later = op.create_dated_weekly_draft(2026, 3, MONDAY + timedelta(weeks=1), command_id="later").snapshot
    target = next(c for c in later.draft.cells if c.state == "assigned")
    if target.prefect_id != seat.prefect_id:
        later = op.edit_dated_draft(later.schedule_id, {target.key: seat.prefect_id}, expected_version=1,
                                    command_id="assign").snapshot
    issued = op.publish_dated_draft(later.schedule_id, expected_draft_version=later.version,
                                    command_id="issue").snapshot
    review = op.dated_draft_candidate_review(early.schedule_id, seat.key, expected_version=1)
    closure = ScheduleExceptions(closed_dates=(MONDAY + timedelta(days=2),))
    with pytest.raises(ValueError, match="period_limit"):
        op.revise_dated_exceptions(early.schedule_id, closure, expected_version=1, command_id="over-limit")
    changes = {seat.key: review.eligible[0].id, friday: None}
    saved = op.edit_dated_draft(early.schedule_id, changes, exceptions=closure, expected_version=1,
                                command_id="replace-and-close").snapshot
    assert saved.version == 2 and saved.draft.exceptions == closure
    op.withdraw_publication(issued.identity, expected_version=1, command_id="withdraw", reason="Rebuild")
    review = op.dated_draft_candidate_review(saved.schedule_id, seat.key, expected_version=2)
    person = next(p for p in review.eligible if p.id == seat.prefect_id)
    editor = DatedEditor(saved)
    editor.stage(seat.key, person.id, candidate=person)
    preview = op.dated_repair_preview(saved.schedule_id, expected_version=2, changes=editor.pending,
                                        locks=editor.locks, editable_keys=(friday,))
    assert preview.matches_editor(editor)
    proposal = preview.result.proposals[0]
    assert [c.key for c in proposal.changes] == [friday]
    editor.stage_changes({friday: proposal.changes[0].after.prefect_id})
    assert not preview.matches_editor(editor)
    restored = op.edit_dated_draft(saved.schedule_id, editor.pending, expected_version=2,
                                   command_id="restore").snapshot
    assert restored.version == 3 and seat in restored.draft.cells
    assert proposal.changes[0].after in restored.draft.cells


def test_reopening_an_earlier_week_keeps_the_later_duty_limit(roster):
    op, _, policy, _ = roster
    rule = replace(policy, businesses=tuple(
        replace(post, enabled=True, open_weekdays=(0,)) if post.business is BusinessId.STUDY_ROOM
        else replace(post, enabled=False) for post in policy.businesses))
    limited = replace(rule, allocation=OrdinaryAllocation(
        history_window="rolling_weeks", rolling_weeks=2, max_duties_per_period=1))

    def issue(week, revision, settings):
        op.save_policy(2026, settings, expected_revision=revision - 1, command_id=f"rule-{revision}")
        draft = op.create_dated_weekly_draft(2026, revision, week, command_id=f"draft-{revision}").snapshot
        return op.publish_dated_draft(draft.schedule_id, expected_draft_version=1,
                                      command_id=f"issue-{revision}").snapshot

    later = issue(MONDAY + timedelta(weeks=1), 2, limited)
    busy = next(c.prefect_id for c in later.plan.cells if c.state == "assigned")
    earlier = issue(MONDAY, 3, replace(rule, allocation=None))
    seat = next(c.key for c in earlier.plan.cells if c.key.business is BusinessId.STUDY_ROOM
                and c.key.duty_date.weekday() == 4)
    opened = op.change_published_open_seat(earlier.identity, seat, None, reopen=True,
                                            expected_version=1, command_id="reopen").snapshot
    review = op.published_open_seat_review(earlier.identity, seat, expected_version=2, reopen=False)
    assert any(row.person.id == busy and "period_limit" in row.reasons for row in review.excluded)
    with pytest.raises(ValueError, match="live eligibility"):
        op.change_published_open_seat(earlier.identity, seat, busy, reopen=False,
                                      expected_version=2, command_id="over-limit")
    assert op.publication_snapshot(earlier.identity) == opened
    assigned = op.change_published_open_seat(earlier.identity, seat, review.eligible[0].id,
        reopen=False, expected_version=2, command_id="eligible").snapshot
    assert assigned.version == 3
    assert op.publication_snapshot(later.identity) == later


def test_rebuild_preserves_closure_and_requires_fresh_review(roster):
    op, _, _, _ = roster
    draft = op.create_dated_weekly_draft(2026, 1, MONDAY, command_id="draft").snapshot
    seat = next(cell.key for cell in draft.draft.cells if cell.state == "assigned")
    closure = ScheduleExceptions(unavailable=(ApprovedUnavailable(seat, "source-closure"),))
    closed = op.revise_dated_exceptions(draft.schedule_id, closure, expected_version=1, command_id="close").snapshot
    approval = (ApprovalAttestation(seat, "source-closure", "School activity", "Teacher"),)
    issued = op.publish_dated_draft(draft.schedule_id, expected_draft_version=closed.version,
        command_id="publish", approvals=approval).snapshot
    opened = op.change_published_open_seat(issued.identity, seat, None, reopen=True,
        expected_version=1, command_id="open-vacancy").snapshot
    assert opened.plan.exceptions.reopened == (seat,)
    op.withdraw_publication(issued.identity, expected_version=2, reason="Rebuild", command_id="withdraw")
    rebuilt = op.rebuild_withdrawn_publication(issued.identity, expected_version=3, expected_draft_version=closed.version,
        policy_revision=1, command_id="rebuild").snapshot
    assert rebuilt.draft.exceptions == closure
    with pytest.raises(WorkflowError, match="reopen"):
        op.revise_dated_exceptions(draft.schedule_id, opened.plan.exceptions,
            expected_version=rebuilt.version, command_id="copy-opening")
    assert next(c for c in rebuilt.draft.cells if c.key == seat).state == "unavailable"
    with pytest.raises(ValueError):
        op.republish_dated_draft(issued.identity, expected_version=3, expected_draft_version=rebuilt.version,
            command_id="missing-approval")

    def publish_again():
        return op.republish_dated_draft(issued.identity, expected_version=3, expected_draft_version=rebuilt.version,
            command_id="republish", approvals=approval)

    latest = publish_again().snapshot
    assert latest.version == 4 and latest.plan.exceptions == closure
    assert publish_again().replayed
    assert op.publication_snapshot(issued.identity) == latest
    assert op.publication_snapshot(issued.identity, version=2) == opened
    assert op.publication_snapshot(issued.identity, version=1) == issued


def test_missed_duty_follows_its_person_and_seat_through_comparison_and_rebuild(roster):
    op, head, policy, clock = roster
    policy = replace(policy, businesses=tuple(replace(post, enabled=post.business is BusinessId.STUDY_ROOM)
        for post in policy.businesses), allocation=OrdinaryAllocation(priorities=("duties", "workload"),
            history_window="rolling_weeks", rolling_weeks=1, max_duties_per_week=1))
    op.save_policy(2026, policy, expected_revision=1, command_id="rule")
    closures = ScheduleExceptions(closed_dates=tuple(MONDAY + timedelta(days=i) for i in (1, 2, 3)))
    draft = op.create_dated_weekly_draft(2026, 2, MONDAY, command_id="draft", exceptions=closures).snapshot
    monday, friday = (c for c in draft.draft.cells if c.state == "assigned" and c.key.business is BusinessId.STUDY_ROOM)
    locked = op.edit_dated_draft(draft.schedule_id, {}, locks=(monday.key,),
        expected_version=1, command_id="lock-monday").snapshot
    issued = op.publish_dated_draft(draft.schedule_id, expected_draft_version=locked.version, command_id="issue").snapshot
    clock[0] = datetime(2026, 9, 7, 12)
    head.nonservice_corrections().record(issued.identity.value, monday.key.value, monday.prefect_id,
        publication_version=1, expected_revision=0, not_served=True, reason="", command_id="missed")

    comparison = op.policy_scenario_preview(2026, policy, MONDAY, expected_revision=2)
    for summary in (comparison.baseline_summary, comparison.proposed_summary):
        assert summary.assigned == 2 and sum(person.added_duties for person in summary.people) == 1
        assert summary.total_minutes == 2 * row_for_seat(issued.plan.schedule, monday.key).service_minutes

    op.withdraw_publication(issued.identity, expected_version=1, command_id="withdraw", reason="Rebuild")
    rebuilt = op.rebuild_withdrawn_publication(issued.identity, expected_version=2,
        expected_draft_version=locked.version, policy_revision=2, command_id="rebuild").snapshot
    assert rebuilt.draft.ordinary_history.current_nonservice == ((monday.prefect_id, monday.key.value),)
    review = op.dated_draft_candidate_review(draft.schedule_id, friday.key,
        changes={monday.key: monday.prefect_id}, expected_version=rebuilt.version)
    assert dict(review.ranking_evidence)[monday.prefect_id] == (("duties", 0), ("workload", 0))
    assert op.publication_snapshot(issued.identity, version=1) == issued


def test_fixed_supervisor_can_reopen_vacant_then_fill(roster, head_collection, monkeypatch):
    import json

    from nicegui_app.persistence.models import PublicationNoticeEventRecord
    from roster_core.daily_assist import AssistChoice
    from roster_core.publication import effective_occupancy, ordinary_contributions
    from roster_policy.configurable import SeatKey

    op, _, _, _ = roster
    workflow, _, _ = head_collection

    def notified_version(command):
        with workflow._session() as session:
            event = session.get(PublicationNoticeEventRecord, command)
            return json.loads(event.document)["publicationVersion"]

    seat = SeatKey(MONDAY, BusinessId.ASSIST_IN_CHARGE, 1)
    person = op.cp_people_choices(only_assist=True)[0].person_id
    choice = AssistChoice(seat, "fixed", person)
    draft = op.create_dated_weekly_draft(2026, 1, MONDAY, command_id="draft", assist_choices=(choice,)).snapshot
    closure = ScheduleExceptions(unavailable=(ApprovedUnavailable(seat, "school"),))
    closed = op.revise_dated_exceptions(draft.schedule_id, closure, expected_version=1, command_id="close").snapshot
    assert closed.draft.assist_choices == (choice,)
    # Each decision reads the latest version once. A retry must use the receipt.
    reads = []
    load = workflow._current_publications

    def observe(session):
        current = load(session)
        reads.append(tuple(item.version for item in current))
        return current

    monkeypatch.setattr(workflow, "_current_publications", observe)
    original = op.publish_dated_draft(draft.schedule_id, expected_draft_version=closed.version, command_id="issue",
        approvals=(ApprovalAttestation(seat, "school", "Activity", "School"),)).snapshot
    assert reads == [()]

    def apply(who, version, reopen, command):
        return op.change_published_open_seat(original.identity, seat, who, reopen=reopen,
            expected_version=version, command_id=command)

    vacant = apply(None, 1, True, "open").snapshot
    assert apply(None, 1, True, "open").replayed
    assert reads == [(), (1,)]
    assert vacant.version == 2 and vacant.plan.assist_choices[0].status == "superseded"
    assert next(c for c in vacant.plan.cells if c.key == seat).state == "vacant"
    assert len(effective_occupancy((original,))) == len(effective_occupancy((vacant,)))
    assert notified_version("open") == 2

    review = op.published_open_seat_review(original.identity, seat, expected_version=2, reopen=False)
    assert reads[-1] == (2,)
    reads.clear()
    selected = review.eligible[0].id
    filled = apply(selected, 2, False, "fill").snapshot
    assert apply(selected, 2, False, "fill").replayed
    assert reads == [(2,)]
    assert filled.version == 3 and filled.approvals == vacant.approvals == original.approvals
    assert len(effective_occupancy((filled,))) == len(effective_occupancy((vacant,))) + 1
    assert sum(r.duty_count for r in ordinary_contributions((filled,))) == sum(
        r.duty_count for r in ordinary_contributions((original,))) + 1
    assert notified_version("fill") == 3
    for snapshot in (original, vacant, filled):
        assert op.publication_snapshot(original.identity, version=snapshot.version) == snapshot


def test_reopening_another_duty_preserves_the_name_used_on_this_roster(roster):
    from roster_core.publication import correct_publication, publication_candidate_review, validate_transition
    from roster_policy.configurable import SeatKey

    op, _, _, _ = roster
    seat = SeatKey(MONDAY, BusinessId.STUDY_ROOM, 1)
    draft = op.create_dated_weekly_draft(2026, 1, MONDAY, command_id="draft").snapshot
    closure = ScheduleExceptions(unavailable=(ApprovedUnavailable(seat, "school"),))
    closed = op.revise_dated_exceptions(draft.schedule_id, closure, expected_version=1, command_id="close").snapshot
    first = op.publish_dated_draft(draft.schedule_id, expected_draft_version=closed.version, command_id="issue",
        approvals=(ApprovalAttestation(seat, "school", "Activity", "School"),)).snapshot
    assigned = {c.prefect_id for c in first.plan.cells if c.state == "assigned"}
    review = publication_candidate_review(first, seat, people=first.plan.people, reopen=True)
    selected = next(p for p in review.eligible if p.id in assigned)
    directory = tuple(replace(p, name="新姓名", class_name="4C") if p.id == selected.id else p for p in first.plan.people)
    second = correct_publication(first, {seat: selected.id}, reason="Open", command_id="open",
                                 people=directory, reopen=seat)
    validate_transition(first, second, closed.draft)
    assert [c for c in second.plan.cells if c.key != seat] == [c for c in first.plan.cells if c.key != seat]
    assert next(c for c in second.plan.cells if c.key == seat).prefect_id == selected.id


def test_replacement_on_an_occupied_post_uses_the_reviewed_name_in_the_new_version(roster):
    from roster_core.publication import correct_publication, publication_candidate_review, validate_transition

    op, _, _, _ = roster
    draft = op.create_dated_weekly_draft(2026, 1, MONDAY, command_id="draft").snapshot
    first = op.publish_dated_draft(draft.schedule_id, expected_draft_version=1, command_id="issue").snapshot
    seat = next(c.key for c in first.plan.cells if c.key.business is BusinessId.STUDY_ROOM
                and c.key.duty_date == MONDAY and c.state == "assigned")
    assigned = {c.prefect_id for c in first.plan.cells if c.state == "assigned"}
    eligible = publication_candidate_review(first, seat, people=first.plan.people).eligible
    selected = next(p for p in eligible if p.id in assigned)
    directory = tuple(replace(p, name="新姓名", class_name="4C") if p.id == selected.id else p for p in first.plan.people)
    updated = correct_publication(first, {seat: selected.id}, reason="Replacement", command_id="replace",
                                  people=directory)
    validate_transition(first, updated, draft.draft)
    duties = [c for c in updated.plan.cells if c.prefect_id == selected.id]
    assert len(duties) >= 2 and all(c.prefect_name == "新姓名" for c in duties)
    assert all(c.prefect_name == selected.name for c in first.plan.cells if c.prefect_id == selected.id)


def test_later_roster_protects_its_own_rolling_limit_when_an_earlier_week_changes(roster):
    op, _, policy, _ = roster
    policy = replace(policy, businesses=tuple(replace(post, enabled=post.business is BusinessId.STUDY_ROOM)
        for post in policy.businesses), allocation=OrdinaryAllocation(
            history_window="rolling_weeks", rolling_weeks=2, max_duties_per_period=1))
    op.save_policy(2026, policy, expected_revision=1, command_id="limit")

    def issue(day, tag):
        draft = op.create_dated_weekly_draft(2026, 2, day, command_id=tag).snapshot
        return op.publish_dated_draft(draft.schedule_id, expected_draft_version=draft.version,
                                       command_id="issue-" + tag).snapshot

    first = issue(MONDAY, "earlier")
    later = issue(MONDAY + timedelta(weeks=1), "later")
    duty = next(c for c in first.plan.cells if c.state == "assigned")
    other = next(c for c in later.plan.cells if c.state == "assigned")
    review = op.publication_candidate_review(first.identity, duty.key, expected_version=1)
    blocked = next(item for item in review.excluded if item.person.id == other.prefect_id)
    assert "period_limit" in blocked.reasons
    assert op.publication_snapshot(first.identity) == first
    assert op.publication_snapshot(later.identity) == later


def test_same_week_experience_tracks_only_published_uncorrected_earlier_duties(roster):
    from roster_core.candidate_review import review_candidates

    op, head, policy, clock = roster
    policy = replace(policy, businesses=tuple(replace(post, enabled=post.business is BusinessId.STUDY_ROOM)
        for post in policy.businesses), allocation=OrdinaryAllocation(
            priorities=("same_service_experience", "duties"), history_window="rolling_weeks", rolling_weeks=1))
    op.save_policy(2026, policy, expected_revision=1, command_id="experience")
    draft = op.create_dated_weekly_draft(2026, 2, MONDAY, command_id="draft").snapshot
    earlier, *_, later = [cell for cell in draft.draft.cells if cell.state == "assigned"]

    def evidence(review):
        return dict(dict(review.ranking_evidence)[earlier.prefect_id])

    assert evidence(review_candidates(draft.draft, later.key)) == {"same_service_experience": 0, "duties": 1}
    issued = op.publish_dated_draft(draft.schedule_id, expected_draft_version=draft.version,
                                    command_id="publish").snapshot
    clock[0] = datetime(2026, 9, 7, 12)

    def review():
        return evidence(op.publication_candidate_review(issued.identity, later.key, expected_version=1))

    assert review() == {"same_service_experience": 1, "duties": 1}
    for revision, missed in enumerate((True, False)):
        head.nonservice_corrections().record(issued.identity.value, earlier.key.value, earlier.prefect_id,
            publication_version=1, expected_revision=revision, not_served=missed, reason="",
            command_id=f"correction-{revision}")
        assert review() == {"same_service_experience": revision, "duties": revision}
    assert op.publication_snapshot(issued.identity) == issued


@pytest.mark.parametrize('receipt_ready', [True, False])
@pytest.mark.parametrize('marker', [True, False])
def test_reopened_seat_recovers_receipt_without_republishing(roster, head_collection, monkeypatch, receipt_ready, marker):
    import asyncio
    from unittest.mock import MagicMock
    from nicegui_app.ui import publication_dialog_attempt as dialog, roster_ui_common as common

    workflow, head, _ = head_collection
    workspace = head.roster_workspace()
    draft = workspace.create_dated_weekly_draft(2026, 1, MONDAY, command_id="draft").snapshot
    original = workspace.publish_dated_draft(draft.schedule_id, expected_draft_version=1, command_id="v1").snapshot
    seat = next(cell.key for cell in original.plan.cells if cell.state == "business_closed")
    writes, reads, displayed = [], [], []
    command = "open-once"

    def lose_response(command_id, *args, **kwargs):
        assert command_id == command
        writes.append(command_id)
        raise OSError("response lost after commit")

    def lookup(*, command_id):
        reads.append(command_id)
        if receipt_ready or len(reads) > 1:
            return workspace.publication_command_result(command_id=command_id)
        return None

    async def run(write, *, on_settled):
        on_settled(write())

    async def read(fn, **kwargs):
        return fn(**kwargs)

    def send(*args, **kwargs):
        result = workspace.change_published_open_seat(*args, **kwargs)
        if not marker:
            writes.append(kwargs["command_id"])
            raise TimeoutError("Lost response")
        return result

    if marker:
        monkeypatch.setattr(workflow, "_settle_command_backup", lose_response)
    monkeypatch.setattr(common.run, "io_bound", read)
    monkeypatch.setattr(dialog, "ui", MagicMock())
    monkeypatch.setattr(dialog, "show_command_reference", lambda *_: None)
    for module in (dialog, common):
        monkeypatch.setattr(module, "L", lambda zh, en: en)
    tools = MagicMock(is_deleted=False)
    receipt = MagicMock(is_deleted=False, _sy_publication_dialog_attempt=None, _sy_published_tools=tools)
    controls = [MagicMock(is_deleted=False), MagicMock(is_deleted=False)]
    dialog.ui.button.side_effect = [MagicMock(**{"props.return_value": control}) for control in controls]
    attempt = dialog.PublicationDialogAttempt(receipt, original, command=command, operation="corrected",
        writer=send, args=(original.identity, seat, None), changes={seat: None},
        kwargs=dict(expected_version=1, confirmed=True, reopen=True, reason="Reopen duty post", command_id=command),
        reader=lookup, runner=run, show_receipt=lambda *_: None, after=displayed.append, close=lambda: None)
    asyncio.run(attempt.dispatch())
    assert reads == [command]
    attempt.retry.set_visibility.assert_called_with(not marker and not receipt_ready)
    if not receipt_ready:
        assert not displayed
        tools.set_visibility.assert_called_with(False)
        attempt.lookup.set_visibility.assert_called_with(True)
        if marker:
            asyncio.run(attempt.retry_original())
        assert writes == [command]
        asyncio.run(attempt.check_original())
        assert reads == [command, command]
    assert writes == [command]
    assert displayed == [workspace.publication_command_result(command_id=command)]
    assert displayed[0].snapshot.version == 2
    attempt.lookup.set_visibility.assert_called_with(False)


@pytest.mark.parametrize("kind", ["weekly", "cp", "custom"])
def test_head_can_cover_two_posts_one_at_a_time_after_one_activity(roster, kind):
    from nicegui_app.services.member_dated_availability import DAY_CODES
    from roster_core.collaboration_policy import CollaborationPolicy
    from roster_core.cp_draft import CpPolicyRevision
    from roster_policy.configurable import default_cp_policy
    from roster_policy.custom import CustomSchedule

    op, head, _, _ = roster
    head.save_head_policy(CollaborationPolicy(timezone="Asia/Hong_Kong", ordinary_cutoff_minutes=30),
                          expected_revision=0, command_id="time")
    day = MONDAY + timedelta(days=2 if kind == "weekly" else 5)
    if kind == "weekly":
        draft = op.create_dated_weekly_draft(2026, 1, MONDAY, command_id="draft").snapshot
    else:
        policy = CpPolicyRevision(2026, 1, default_cp_policy(f1_room="501", f2_room="502", f3_room="503"))
        if kind == "cp":
            draft = op.create_cp_draft(policy, day, day, (day,), rooms_confirmed=True, command_id="cp").snapshot
        else:
            spec = CustomSchedule("Revision", day, day, (day,))
            draft = op.create_custom_draft(policy, spec, command_id="custom").snapshot
    original = op.publish_dated_draft(draft.schedule_id, expected_draft_version=1, command_id="publish").snapshot
    identity = original.identity.value
    option, = head.head_published_rosters(identity=identity)["items"]
    assert option["kind"] == kind
    chosen = [c for c in original.plan.cells if c.key.duty_date == day and c.state == "assigned"][:2]
    assert len(chosen) == 2
    people = [c.prefect_id for c in chosen]
    scope = (people, day, day, [DAY_CODES[day.weekday()]])
    profile = dict(activity={"start": "09:00", "end": "16:00"}, rule_profile=original.plan.schedule.mode.value)
    check = head.preview_head_dated_batch(*scope, **profile)
    assert all(row["affected"] for row in check["people"])
    head.save_head_dated_batch(*scope, **profile, reason="", preview_fingerprint=check["fingerprint"],
                               command_id="activity")
    current = original
    for index, cell in enumerate(chosen):
        pool = head.head_registration_candidates(identity, cell.key, expected_version=current.version)
        assert pool.eligible and not set(people).intersection(person.id for person in pool.eligible)
        preview = head.head_registration_preview(identity, expected_version=current.version, kind="coverage",
                                                 source=cell.key, replacement=pool.eligible[0].id)
        command = f"cover-{index}"
        updated = head.head_register_agreement(preview, command_id=command).snapshot
        assert updated.version == current.version + 1
        assert head.head_register_agreement(preview, command_id=command).replayed
        assert [r.seat for r in updated.plan.retained_weekdays] == [r.key for r in chosen[index+1:]]
        assert [c for c in updated.plan.cells if c.key != cell.key] == [c for c in current.plan.cells if c.key != cell.key]
        current = updated
    assert op.publication_snapshot(original.identity, version=1) == original


def test_publication_reuses_only_an_identical_verified_source(roster):
    import json
    from roster_core.publication import (
        PublicationError, correct_publication, decode_publication, decode_publication_and_source,
        encode_publication, validate_transition,
    )
    from roster_core.schedule_draft import encode_draft

    op, _, _, _ = roster
    draft = op.create_dated_weekly_draft(2026, 1, MONDAY, command_id="draft").snapshot
    issued = op.publish_dated_draft(draft.schedule_id, expected_draft_version=1, command_id="issue").snapshot
    document = encode_publication(issued)
    nested = encode_draft(issued.plan)
    first, canonical, identical = decode_publication_and_source(document, nested)
    assert first == issued and canonical == document and identical is first.plan

    # Publication may refresh eligibility and names. Only the reviewed draft proves the source.
    source = encode_draft(draft.draft)
    _, _, saved = decode_publication_and_source(document, source)
    assert saved == draft.draft
    validate_transition(None, first, saved)

    seat = next(c.key for c in first.plan.cells if c.state == "assigned")
    changed = correct_publication(first, {seat: None}, reason="Absence", command_id="vacate",
                                  people=first.plan.people)
    second, _, saved = decode_publication_and_source(encode_publication(changed), source)
    assert saved == draft.draft and saved != second.plan
    validate_transition(first, second, saved)
    with pytest.raises(ValueError):
        decode_publication_and_source(document, source[:-1])
    with pytest.raises(PublicationError, match="source does not match"):
        _, _, other = decode_publication_and_source(document, encode_draft(changed.plan))
        validate_transition(None, first, other)

    from roster_core.publication import PublicationRead
    reader = PublicationRead(landing=issued.identity.value)

    def checked(current, draft_text, earlier):
        pair = reader.publication(current, draft_text)
        pair.validate_transition(reader.previous(earlier) if earlier is not None else None)
        return pair.value, pair.canonical, pair.source

    assert checked(document, source, None) == (issued, document, draft.draft)
    revised = encode_publication(changed)
    assert checked(revised, source, document) == (changed, revised, draft.draft)
    assert checked(revised, " " + source, document) == (changed, revised, draft.draft)
    with pytest.raises(PublicationError, match="source does not match"):
        checked(revised, encode_draft(changed.plan), document)
    with pytest.raises(PublicationError):
        checked(revised, source, revised)
    with pytest.raises(PublicationError):
        checked(revised, source, None)
    with pytest.raises(ValueError):
        checked(document, source[:-1], None)

    raw = json.loads(document)
    for invalid in (" " + nested, '{"mode":"weekly",' + nested[1:], nested[:-1] + ',"extra":NaN}'):
        with pytest.raises(PublicationError):
            decode_publication(json.dumps({**raw, "plan": invalid}, ensure_ascii=False))


def test_weekly_print_keeps_the_title_separate_from_the_sheet_font(roster):
    from io import BytesIO

    from openpyxl import load_workbook

    from nicegui_app.services.dated_document import dated_document
    from nicegui_app.services.roster_export_profile import built_in_profile
    from nicegui_app.services.weekly_output import render_weekly_xlsx

    op, _, _, _ = roster
    draft = op.create_dated_weekly_draft(2026, 1, MONDAY, command_id="week").snapshot
    issued = op.publish_dated_draft(draft.schedule_id, expected_draft_version=draft.version,
                                    command_id="publish").snapshot
    document = dated_document(issued)
    profile = built_in_profile()

    def sheet_for(settings):
        _, _, workbook = render_weekly_xlsx(document, profile=settings)
        return load_workbook(BytesIO(workbook)).active

    fitted = sheet_for(profile)
    assert fitted["A1"].font.bold and fitted["A1"].font.sz > 11
    assert fitted["A3"].font.sz == 11 and not fitted["A3"].font.bold
    assert fitted.sheet_view.zoomScale == fitted.sheet_view.zoomScaleNormal == 100
    assert fitted.print_options.horizontalCentered
    assert fitted.print_title_rows == "$1:$4" and fitted.print_title_cols is None

    split = sheet_for(replace(profile, fit_width=False, dates_per_page=3))
    assert split.print_title_cols == "$A:$A" and split.print_title_rows == "$1:$4"
    assert split.col_breaks.count == 1
    assert list(split.values) == list(fitted.values)


def test_head_rechecks_version_contents_and_year_on_each_target_read(roster, head_collection):
    from sqlalchemy.orm.attributes import set_committed_value
    from nicegui_app.persistence.models import DatedDraftRevisionRecord
    from roster_core.dated_draft import DraftError

    workflow, head, _ = head_collection
    workspace = head.roster_workspace()
    draft = workspace.create_dated_weekly_draft(2026, 1, MONDAY, command_id="read-target").snapshot
    check = workspace._target(draft=draft.schedule_id)
    with workflow._session() as session:
        workflow._begin_consistent_read(session)
        row = session.get(DatedDraftRevisionRecord, (draft.schedule_id, draft.version))
        check(session, 2026)
        with pytest.raises(PermissionError):
            check(session, 2027)
        # Simulate fresh reads without writing corrupt records to the database.
        set_committed_value(row, "week_start", MONDAY + timedelta(days=7))
        with pytest.raises(WorkflowError, match="policy reference"):
            check(session, 2026)
        set_committed_value(row, "week_start", MONDAY)
        set_committed_value(row, "document", "{}")
        with pytest.raises(DraftError):
            check(session, 2026)
