"""Member date-bounded changes on the existing consent/command/backup owner."""
from datetime import date, timedelta
import hashlib
import json
from uuid import uuid4

from roster_core.member_availability import ordered_weekdays
from roster_core.effective_availability import AvailabilityChange
from roster_policy import SchoolDay
from nicegui_app.persistence.models import AvailabilityReductionRecord
from nicegui_app.persistence.member_exchanges import mark_recheck_people
from nicegui_app.persistence.person_notices import record_team_notice
from nicegui_app.services.member_authorization import member_business_time
from nicegui_app.services.effective_availability import STUDY_TEAM, resolve, append_changes
from nicegui_app.services.workflow_types import WorkflowConflictError

DAY_CODES = ("MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY")


def period(start, end, weekdays, rule_profile):
    if type(start) is not date or type(end) is not date or start > end or (end - start).days > 365:
        raise ValueError("Choose an inclusive date range of at most 366 days.")
    if rule_profile not in {"weekly", "cp"}:
        raise ValueError("Select Regular or CP rules explicitly.")
    if (type(weekdays) not in (tuple, list) or len(set(weekdays)) != len(weekdays)
            or any(day not in DAY_CODES[:5 if rule_profile == "weekly" else 7] for day in weekdays)):
        raise ValueError("Choose applicable weekdays for the selected rule profile.")
    weekdays = tuple(day for day in DAY_CODES if day in weekdays)
    dates = tuple(start + timedelta(days=offset) for offset in range((end - start).days + 1)
                  if (start + timedelta(days=offset)).weekday() in {DAY_CODES.index(day) for day in weekdays})
    if not dates:
        raise ValueError("Select at least one applicable weekday within this period.")
    return {"teamId": STUDY_TEAM, "ruleProfile": rule_profile, "start": start.isoformat(), "end": end.isoformat(),
            "weekdays": list(weekdays)}, dates


class DatedAvailabilityMixin:
    def calendar(self, start, end, *, rule_profile="weekly"):
        self.portal._guard()
        if type(start) is not date or type(end) is not date or start > end or (end-start).days > 365:
            raise ValueError("Choose an inclusive date range of at most 366 days.")
        dates = tuple(start + timedelta(days=index) for index in range((end-start).days + 1))
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            _, person = self.portal._account(session)
            from nicegui_app.services.member_availability import effective_days
            baseline = effective_days(session, person.id)
            result = resolve(session, team_id=STUDY_TEAM, rule_profile=rule_profile,
                baselines={person.id: {int(SchoolDay[day]) for day in baseline}}, dates=dates)
            return {"personVersion": person.version, "baselineDays": list(baseline), "revision": result.revision,
                "fingerprint": result.fingerprint, "teamId": STUDY_TEAM, "ruleProfile": rule_profile,
                "decisions": [{"date": item.duty_date.isoformat(), "allowed": item.allowed,
                    "sequence": item.sequence, "commandId": item.command_id, "requestId": item.request_id}
                    for item in result.decisions]}

    def _dated_preview(self, session, person, scope, dates, *, allowed):
        from nicegui_app.services.member_availability import effective_days
        baseline = effective_days(session, person.id)
        baselines = {person.id: {int(SchoolDay[day]) for day in baseline}}
        before = resolve(session, team_id=scope["teamId"], rule_profile=scope["ruleProfile"], baselines=baselines, dates=dates)
        proposals = tuple(AvailabilityChange(person.id, DAY_CODES.index(day), allowed, before.revision + index + 1,
            "preview-only", start=date.fromisoformat(scope["start"]), end=date.fromisoformat(scope["end"]))
            for index, day in enumerate(scope["weekdays"]))
        after = resolve(session, team_id=scope["teamId"], rule_profile=scope["ruleProfile"], baselines=baselines,
            dates=dates, preview_changes=proposals)
        affected = self._affected(session, person.id, () if allowed else scope["weekdays"], scope=scope)
        evidence = {"personVersion": person.version, "scope": scope, "allowed": allowed,
            "current": list(baseline), "after": list(baseline), "baselineUnchanged": True,
            "availabilityFingerprint": before.fingerprint, "affected": affected,
            "calendar": [{"date": old.duty_date.isoformat(), "before": old.allowed, "after": new.allowed,
                "previousSequence": old.sequence} for old, new in zip(before.decisions, after.decisions, strict=True)]}
        return evidence

    def preview_dated(self, start, end, weekdays, *, allowed, expected_version, rule_profile="weekly"):
        if type(allowed) is not bool:
            raise ValueError("Choose an explicit addition or reduction.")
        scope, dates = period(start, end, weekdays, rule_profile)
        self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            _, person = self.portal._account(session)
            self._version(person.version, expected_version)
            result = self._dated_preview(session, person, scope, dates, allowed=allowed)
            return {**result, "fingerprint": hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()}

    def submit_dated(self, start, end, weekdays, *, allowed, expected_version, reason, command_id, rule_profile="weekly"):
        from nicegui_app.services.member_availability import _reason, _json
        if type(allowed) is not bool:
            raise ValueError("Choose an explicit addition or reduction.")
        reason = _reason(reason, required=not allowed)
        scope, dates = period(start, end, weekdays, rule_profile)
        def action(session):
            account, person = self.portal._account(session)
            self._version(person.version, expected_version)
            request_id, sequences = None, ()
            if allowed:
                sequences = append_changes(session, person.id, (DAY_CODES.index(day) for day in scope["weekdays"]),
                    True, now=self.workflow._now(), start=start, end=end, rule_profile=rule_profile)
                mark_recheck_people(session, (person.id,))
            else:
                request_id = str(uuid4())
                session.add(AvailabilityReductionRecord(id=request_id, prefect_id=person.id, applicant_id=account.id,
                    reviewed_person_version=person.version, intent=_json({"scope": scope, "added": [], "removals": scope["weekdays"]}),
                    reason=reason, status="pending", version=1, created_at=self.workflow._now(), command_id=command_id))
            person.version += 1
            person.updated_at = self.workflow._now()
            record_team_notice(session, membership_date=member_business_time(session).membership_date, command_id=command_id, person_ids=(person.id,), team_id=person.team_id,
                kind="dated_availability_changed" if allowed else "availability_reduction_pending", now=self.workflow._now(),
                head_kind="team_availability_changed" if allowed else "availability_review_required")
            return {"version": person.version, "scope": scope, "requestId": request_id, "sequences": list(sequences),
                "status": "saved" if allowed else "pending_head", "baselineUnchanged": True}
        return self.portal._observed_command("member_dated_availability_submitted", command_id,
            {"scope": scope, "allowed": allowed, "expectedVersion": expected_version, "reason": reason}, action)

    def _dated_decision_preview(self, session, person, record, scope):
        _, dates = period(date.fromisoformat(scope["start"]), date.fromisoformat(scope["end"]), scope["weekdays"], scope["ruleProfile"])
        evidence = {**self._dated_preview(session, person, scope, dates, allowed=False), "requestId": record.id,
            "requestVersion": record.version, "removals": scope["weekdays"]}
        from nicegui_app.services.member_availability import _json
        return {**evidence, "fingerprint": hashlib.sha256(_json(evidence).encode()).hexdigest()}

    def _apply_dated_reduction(self, session, person, record, scope):
        append_changes(session, person.id, (DAY_CODES.index(day) for day in scope["weekdays"]), False,
            now=self.workflow._now(), start=date.fromisoformat(scope["start"]), end=date.fromisoformat(scope["end"]),
            rule_profile=scope["ruleProfile"], request_id=record.id)
        mark_recheck_people(session, (person.id,))
