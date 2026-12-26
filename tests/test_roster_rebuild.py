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
