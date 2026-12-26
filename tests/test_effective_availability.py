from datetime import date
from dataclasses import replace

import pytest

from roster_core.effective_availability import AvailabilityChange, resolve_availability, available_on
from roster_core.models import Prefect
from roster_policy import PrefectRole, SchoolDay

WED = date(2026, 9, 16)
FRI = date(2026, 9, 18)
NEXT = date(2026, 9, 23)


def resolve(changes=(), **kwargs):
    return resolve_availability(team_id="study_prefects", rule_profile=kwargs.pop("rule_profile", "weekly"),
        baselines={"p": {2}}, dates=(WED, FRI, NEXT), changes=changes, **kwargs)


def test_committed_order_scope_expiry_and_replay():
    addition = AvailabilityChange("p", 4, True, 1, "friday", start=FRI, end=FRI)
    reduction = AvailabilityChange("p", 2, False, 2, "approved", "request", WED, WED)
    result = resolve((addition, reduction))
    assert [(item.duty_date, item.allowed) for item in result.decisions] == [(WED, False), (FRI, True), (NEXT, True)]
    assert result.decisions[0].request_id == "request"
    assert resolve((reduction, addition)) == result  # replay doesn't acquire a new position
    baseline = AvailabilityChange("p", 2, False, 3, "new-baseline")
    assert not resolve((addition, reduction, baseline)).decisions[-1].allowed


def test_late_approval_overrides_only_explicit_scope():
    addition = AvailabilityChange("p", 2, True, 1, "add", start=WED, end=NEXT)
    approval = AvailabilityChange("p", 2, False, 2, "late", "removal", WED, WED)
    assert [item.allowed for item in resolve((addition, approval)).decisions] == [False, False, True]


def test_cp_and_preview_are_explicit_and_immutable():
    assert all(item.allowed for item in resolve(rule_profile="cp").decisions)
    proposal = AvailabilityChange("p", 2, False, 1, "preview", start=WED, end=WED)
    result = resolve(preview_changes=(proposal,))
    assert result.decisions[0].preview and not result.decisions[0].allowed
    assert resolve().decisions[0].allowed


def test_projection_does_not_collapse_two_wednesdays_or_fall_back_outside_horizon():
    change = AvailabilityChange("p", 2, False, 1, "approve", start=WED, end=WED)
    result = resolve((change,))
    person = Prefect("p", "測試", "F.4", "4A", PrefectRole.STUDY_PREFECT, frozenset({SchoolDay.WEDNESDAY}), 0)
    person = replace(person, dated_availability=result.decisions, availability_fingerprint=result.fingerprint)
    assert not available_on(person, WED) and available_on(person, NEXT)
    assert not available_on(person, date(2026, 9, 30))


def test_invalid_order_and_bounds_are_rejected():
    with pytest.raises(ValueError):
        AvailabilityChange("p", 2, True, 1, "x", start=NEXT, end=WED)
    item = AvailabilityChange("p", 2, True, 1, "x")
    with pytest.raises(ValueError):
        resolve((item, item))


def test_whole_day_changes_do_not_revoke_approved_intervals():
    from roster_core.effective_availability import DutyRestriction, available_for_duty, matching_restrictions

    rule = DutyRestriction("r", start="15:30", end="16:00")
    blocked = AvailabilityChange("p", 2, False, 1, "approve", "r", WED, WED, restriction=rule)
    whole_day = AvailabilityChange("p", 2, True, 2, "whole-day", start=WED, end=WED)
    resume = replace(blocked, allowed=True, sequence=3, command_id="restore-interval")
    person = Prefect("p", "測試", "F.4", "4A", PrefectRole.STUDY_PREFECT, frozenset({SchoolDay.WEDNESDAY}), 0)

    def project(*events):
        result = resolve(events)
        return replace(person, dated_availability=result.decisions, availability_fingerprint=result.fingerprint)

    current = project(blocked, whole_day)
    assert available_on(current, WED)
    assert matching_restrictions(current, WED, "study_room", "15:40", "17:00") == (rule,)
    assert not matching_restrictions(current, WED, "study_room", "16:00", "17:00")
    assert available_for_duty(current, WED, "study_room", "14:30", "15:30")
    assert not available_for_duty(current, WED, "study_room", "15:40", "17:00")
    assert available_for_duty(current, WED, "study_room", "16:00", "17:00")
    assert available_for_duty(current, NEXT, "study_room", "15:40", "17:00")
    restored = project(blocked, whole_day, resume)
    assert available_for_duty(restored, WED, "study_room", "15:40", "17:00")


def test_a_new_whole_day_limit_needs_fresh_consent_only_on_that_date():
    from nicegui_app.services.member_exchange_validation import check_reviewed_exceptions, reviewed_exceptions
    from nicegui_app.services.workflow_types import WorkflowConflictError
    from roster_core.effective_availability import DutyRestriction

    person = Prefect("p", "測試", "F.4", "4A", PrefectRole.STUDY_PREFECT, frozenset({SchoolDay.WEDNESDAY}), 0)
    lesson = AvailabilityChange("p", 2, False, 1, "lesson", "r", WED, WED,
                                restriction=DutyRestriction("r", start="15:30", end="16:00"))

    def members(*changes):
        result = resolve((lesson, *changes))
        return [replace(person, dated_availability=result.decisions, availability_fingerprint=result.fingerprint)]

    scope = dict(personId="p", date=WED.isoformat(), post="study_room", serviceStart="15:40", serviceEnd="17:00")
    consent = reviewed_exceptions([scope], members())
    absence = AvailabilityChange("p", 2, False, 2, "absence", "day", WED, WED)
    check_reviewed_exceptions(consent, members(replace(absence, start=NEXT, end=NEXT)))
    with pytest.raises(WorkflowConflictError):
        check_reviewed_exceptions(consent, members(absence))
    current = members(absence)
    check_reviewed_exceptions(reviewed_exceptions([scope], current), current)

    # The legacy submission stored the lesson, but no hash for an existing day restriction.
    from datetime import datetime, timedelta
    from types import SimpleNamespace
    from nicegui_app.persistence.models import AvailabilityChangeRecord, MemberExchangeRecord

    then = datetime(2026, 9, 10, 13)
    day_change = SimpleNamespace(committed_at=then - timedelta(minutes=1))
    records = {(MemberExchangeRecord, "request"): SimpleNamespace(created_at=then),
               (AvailabilityChangeRecord, 2): day_change}
    session = SimpleNamespace(get=lambda model, key: records.get((model, key)))
    check_reviewed_exceptions(consent, current, session=session, request_id="request")
    for instant in (then, then + timedelta(minutes=1)):
        day_change.committed_at = instant
        with pytest.raises(WorkflowConflictError):
            check_reviewed_exceptions(consent, current, session=session, request_id="request")


def test_same_day_swap_checks_both_new_duties_even_when_neither_can_also_cover():
    from types import SimpleNamespace
    from nicegui_app.services.publication_transfer import registration_seat, registration_swap_choices
    from roster_core.candidate_review import CandidateReview, ExcludedCandidate
    from roster_core.effective_availability import AvailabilityDecision
    from roster_policy.configurable import ScheduleMode

    a = SimpleNamespace(key=registration_seat('2026-09-16:study_room:1'), prefect_id='a', state='assigned')
    b = SimpleNamespace(key=registration_seat('2026-09-16:homework_completion:1'), prefect_id='b', state='assigned')
    plan = SimpleNamespace(cells=(a, b), locks=(), schedule=SimpleNamespace(mode=ScheduleMode.CP))
    current = SimpleNamespace(plan=plan)

    def candidates(paused=None):
        people = []
        for member in ('a', 'b'):
            day = AvailabilityDecision(member, WED, member != paused,
                                       blocker='scheduling_paused' if member == paused else None)
            person = Prefect(member, member, 'F.4', '4A', PrefectRole.STUDY_PREFECT,
                             frozenset({SchoolDay.WEDNESDAY}), 0, dated_availability=(day,))
            people.append(ExcludedCandidate(person, ('same_day',)))
        return CandidateReview((), tuple(people))

    assert registration_swap_choices(current, a, candidates(), set()) == (b,)
    for person in ('a', 'b'):
        assert not registration_swap_choices(current, a, candidates(person), set())
