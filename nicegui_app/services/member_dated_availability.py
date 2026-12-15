"""Member date-bounded changes on the existing consent/command/backup owner."""
from datetime import date, datetime, time, timedelta
import hashlib
import json
from uuid import uuid4

from roster_core.member_availability import ordered_weekdays
from sqlalchemy import select

from roster_core.effective_availability import AvailabilityChange, DutyRestriction
from roster_policy import SchoolDay
from nicegui_app.persistence.models import AvailabilityChangeRecord, AvailabilityReductionRecord, PrefectAvailabilityRecord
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


class TimeOffPeriodError(ValueError):
    pass


def _check_time_off_period(person, start, end, allowed):
    # Head review is scoped to one membership for the whole period.
    if not allowed and not person.starts_on <= start <= end < person.ends_before:
        raise TimeOffPeriodError("Request time off within one school year of your current membership.")


def _with_restriction(scope, allowed, restriction):
    if restriction is None:
        return scope
    if (allowed or type(restriction) is not dict or set(restriction) - {"post", "start", "end"}
            or any(type(value) is not str for value in restriction.values())):
        raise ValueError("Use the original request to restore an individual duty restriction.")
    DutyRestriction("preview", **restriction)
    return {**scope, "restriction": dict(restriction)}


def restriction_release_window(scope, clock):
    """Resolve the same remaining dates for history and the member's write."""
    today = clock.membership_date
    finish = scope["restriction"].get("end")
    if finish and clock.reference and clock.reference.strftime("%H:%M") >= finish:
        today += timedelta(days=1)
    start = max(date.fromisoformat(scope["start"]), today)
    offset = min((DAY_CODES.index(day) - start.weekday()) % 7 for day in scope["weekdays"])
    if offset > (date.fromisoformat(scope["end"]) - start).days:
        return "expired", None
    first = start + timedelta(days=offset)
    if finish and clock.reference is None:
        # UTC still determines membership dates. A local cutoff needs the
        # school clock unless it is ahead of every possible UTC offset.
        cutoff = datetime.combine(first, time.fromisoformat(finish))
        if cutoff < clock.utc_now + timedelta(days=1):
            return "timezone_needed", None
    return "active", first


class DatedAvailabilityMixin:
    def _post_titles(self, session, person, profile):
        from roster_core.policy_settings import PolicySettings, PolicyNotFound
        from roster_policy.configurable import BusinessId, default_weekly_policy
        from nicegui_app.services.transaction_policy_repository import TransactionPolicyRepository
        from nicegui_app.services.roster_presentation import display_business_name, standard_weekly_label
        if profile == "cp":
            # CP groups are fixed, but rooms are chosen independently per activity.
            return {post.value: {"postLabel": display_business_name(post), "postLabelZh": None}
                    for post in (BusinessId.CP_FORM_1, BusinessId.CP_FORM_2, BusinessId.CP_FORM_3)}
        elif profile == "weekly":
            try:
                policy = PolicySettings(TransactionPolicyRepository(session, self.workflow)).current(person.year_start).policy
            except PolicyNotFound:
                policy = default_weekly_policy()
        else:
            raise ValueError("Choose a supported service profile.")
        titles = {}
        for post in policy.businesses:
            if not post.archived and post.public_visible:
                title = display_business_name(post.business, post.display_name, custom_display=bool(post.display_name))
                if profile == "weekly":
                    title = standard_weekly_label(post.business, title, custom_display=bool(post.display_name))
                titles[post.business.value] = {"postLabel": title, "postLabelZh": post.display_name_zh}
        return titles

    def post_options(self):
        self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            _, person = self.portal._account(session)
            return {profile: self._post_titles(session, person, profile) for profile in ("weekly", "cp")}

    def _requested_post(self, session, person, scope):
        post = scope.get("restriction", {}).get("post")
        if post is None:
            return {}
        title = self._post_titles(session, person, scope["ruleProfile"]).get(post)
        if title is None:
            raise ValueError("Choose a current service from this roster.")
        return title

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
                    "sequence": item.sequence, "commandId": item.command_id, "requestId": item.request_id,
                    **({"restrictions": [{"requestId": rule.request_id, "post": rule.post,
                        "start": rule.start, "end": rule.end} for rule in item.restrictions]} if item.restrictions else {})}
                    for item in result.decisions]}

    def _dated_preview(self, session, person, scope, dates, *, allowed):
        return self._dated_previews(session, (person,), scope, dates, allowed=allowed)[person.id]

    def _dated_previews(self, session, people, scope, dates, *, allowed):
        # One before/after snapshot covers everyone in this single review.
        days = {person.membership_id: [] for person in people}
        for key, day in session.execute(select(PrefectAvailabilityRecord.membership_id,
                PrefectAvailabilityRecord.day).where(PrefectAvailabilityRecord.membership_id.in_(tuple(days)))):
            days[key].append(day)
        recurring = {p.id: list(ordered_weekdays(days[p.membership_id])) for p in people}
        baselines = {key: {int(SchoolDay[d]) for d in values} for key, values in recurring.items()}
        before = resolve(session, team_id=scope["teamId"], rule_profile=scope["ruleProfile"], baselines=baselines, dates=dates)
        if "activity" in scope:
            restriction = DutyRestriction.school_activity(scope["activity"])
        elif "restriction" in scope:
            restriction = DutyRestriction("preview", **scope["restriction"])
        else:
            restriction = None
        start, end = date.fromisoformat(scope["start"]), date.fromisoformat(scope["end"])
        proposals = tuple(AvailabilityChange(identity, DAY_CODES.index(day), allowed, before.revision + index + 1,
            "preview-only", request_id=restriction.request_id if restriction else None,
            start=start, end=end, restriction=restriction)
            for identity in baselines for index, day in enumerate(scope["weekdays"]))
        after = resolve(session, team_id=scope["teamId"], rule_profile=scope["ruleProfile"], baselines=baselines,
            dates=dates, preview_changes=proposals)

        def calendar_day(old, new):
            day = {"date": old.duty_date.isoformat(), "before": old.allowed, "after": new.allowed,
                   "previousSequence": old.sequence}
            if "activity" in scope:
                day["activityChanged"] = old.restrictions != new.restrictions
            if new.restrictions:
                day["restrictionCount"] = len(new.restrictions)
                windows = [f"{item.start}–{item.end}" for item in new.restrictions if item.is_school_activity]
                if windows:
                    day["schoolActivities"] = windows
            return day

        calendars = {key: [] for key in baselines}
        for old, new in zip(before.decisions, after.decisions, strict=True):
            calendars[old.person_id].append(calendar_day(old, new))
        impacts = self._affected_by_person(session, tuple(baselines), () if allowed else scope["weekdays"], scope=scope)
        return {p.id: {"personVersion": p.version, "scope": scope, "allowed": allowed,
            "current": recurring[p.id], "after": recurring[p.id].copy(), "baselineUnchanged": True,
            "availabilityFingerprint": before.fingerprint, "calendar": calendars[p.id],
            "affected": impacts[p.id]}
            for p in people}

    def preview_dated(self, start, end, weekdays, *, allowed, expected_version, rule_profile="weekly", restriction=None):
        if type(allowed) is not bool:
            raise ValueError("Choose an explicit addition or reduction.")
        scope, dates = period(start, end, weekdays, rule_profile)
        scope = _with_restriction(scope, allowed, restriction)
        self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            _, person = self.portal._account(session)
            self._version(person.version, expected_version)
            _check_time_off_period(person, start, end, allowed)
            title = self._requested_post(session, person, scope)
            result = self._dated_preview(session, person, scope, dates, allowed=allowed)
            result.update(title)
            return {**result, "fingerprint": hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()}

    def submit_dated(self, start, end, weekdays, *, allowed, expected_version, reason, command_id, rule_profile="weekly", restriction=None):
        from nicegui_app.services.member_availability import _reason, _json
        if type(allowed) is not bool:
            raise ValueError("Choose an explicit addition or reduction.")
        reason = _reason(reason, required=not allowed)
        scope, dates = period(start, end, weekdays, rule_profile)
        scope = _with_restriction(scope, allowed, restriction)
        def action(session):
            account, person = self.portal._account(session)
            self._version(person.version, expected_version)
            _check_time_off_period(person, start, end, allowed)
            request_id, sequences = None, ()
            if allowed:
                sequences = append_changes(session, person.id, (DAY_CODES.index(day) for day in scope["weekdays"]),
                    True, now=self.workflow._now(), start=start, end=end, rule_profile=rule_profile)
                mark_recheck_people(session, (person.id,))
            else:
                request_id = str(uuid4())
                session.add(AvailabilityReductionRecord(id=request_id, prefect_id=person.id, applicant_id=account.id,
                    reviewed_person_version=person.version, intent=_json({"scope": scope, "added": [],
                    "removals": scope["weekdays"], **self._requested_post(session, person, scope)}),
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

    def release_restriction(self, request_id, *, expected_version, command_id):
        """Restore only this member's exact approved interval and post."""
        from roster_core.command_identity import normalize_command_id
        self.portal._guard()
        command_id = normalize_command_id(command_id)

        def action(session):
            _, person = self.portal._account(session)
            record = session.get(AvailabilityReductionRecord, request_id)
            if record is None or record.prefect_id != person.id:
                raise PermissionError("Only the member concerned can release a personal restriction.")
            self._version(record.version, expected_version)
            scope = json.loads(record.intent).get("scope") or {}
            if record.status != "approved" or not scope.get("restriction") or scope["teamId"] != person.team_id:
                raise WorkflowConflictError("This request has no approved duty restriction.")
            if session.scalar(select(AvailabilityChangeRecord.sequence).where(
                    AvailabilityChangeRecord.request_id == record.id, AvailabilityChangeRecord.allowed.is_(True))):
                raise WorkflowConflictError("This duty restriction was already released.")
            state, effective = restriction_release_window(scope, member_business_time(session))
            if state == "timezone_needed":
                raise WorkflowConflictError("Set the school timezone to check this restriction's end time.")
            if effective is None:
                raise WorkflowConflictError("This personal restriction has ended.")
            now = self.workflow._now()
            append_changes(session, person.id, (DAY_CODES.index(day) for day in scope["weekdays"]), True,
                now=now, start=effective, end=date.fromisoformat(scope["end"]),
                rule_profile=scope["ruleProfile"], request_id=record.id)
            person.version += 1
            person.updated_at = now
            mark_recheck_people(session, (person.id,))
            record_team_notice(session, membership_date=member_business_time(session).membership_date, command_id=command_id,
                person_ids=(person.id,), team_id=person.team_id, kind="dated_availability_changed",
                head_kind="team_availability_changed", now=now)
            return {"requestId": record.id, "requestVersion": record.version, "status": "restriction_released",
                    "version": person.version, "scope": scope, "effectiveFrom": effective.isoformat(), "baselineUnchanged": True}

        return self.portal._observed_command("member_duty_restriction_released", command_id,
            {"requestId": request_id, "expectedVersion": expected_version}, action)
