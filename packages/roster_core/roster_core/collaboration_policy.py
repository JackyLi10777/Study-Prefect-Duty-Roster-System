"""Versionable collaboration policy, distinct from roster configuration.

None is an explicit activation gap, never a permissive default. Duration
values are configuration, not hidden constants inferred from UI examples.
"""
from dataclasses import asdict, dataclass, fields, replace
import json
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


MAX_ROSTER_NOTICE_TEXT = 240
MAX_DUTY_REMINDER_MINUTES = 7 * 24 * 60


@dataclass(frozen=True)
class CollaborationPolicy:
    general_review: str | None = None
    application_mode: str | None = None
    timezone: str | None = None
    reply_timeout_enabled: bool | None = None
    reply_timeout_seconds: int | None = None
    ordinary_cutoff_minutes: int | None = None
    final_cutoff_minutes: int | None = None
    pending_boundary: str | None = None
    exchange_scope: str | None = None
    return_consent: str | None = None
    return_scope: str | None = None
    interval_composition: str | None = None
    self_review: str | None = None
    waiver_review: str = "HEAD_REQUIRED"
    near_start: str = "EMERGENCY_HEAD_REVIEW"
    fulfilment: str = "AUTO_DEEMED_WITH_HEAD_EXCEPTION"
    # Appended for positional compatibility; absent historical documents stay v1.
    self_service_version: int = 1
    roster_notice_templates: tuple[tuple[str, str, str], ...] = ()
    roster_announcement_audience: str = 'team'
    roster_notify_non_assignment_revisions: bool = True
    duty_reminder_lead_minutes: int = 0

    def __post_init__(self):
        if (type(self.roster_announcement_audience) is not str
                or self.roster_announcement_audience not in ('team', 'assigned')
                or type(self.roster_notify_non_assignment_revisions) is not bool):
            raise ValueError('Choose a supported audience and revision-notice setting.')
        if (type(self.duty_reminder_lead_minutes) is not int
                or not 0 <= self.duty_reminder_lead_minutes <= MAX_DUTY_REMINDER_MINUTES):
            raise ValueError('Duty reminders require a whole number of minutes from zero to seven days.')
        if self.duty_reminder_lead_minutes and self.timezone is None:
            raise ValueError('Configure the school timezone before turning on duty reminders.')
        templates = self.roster_notice_templates
        if type(templates) is not tuple:
            raise ValueError("Roster notice templates require a bilingual sequence.")
        if templates:
            from .publication_notice import NOTICE_KINDS
            if any(type(item) is not tuple or len(item) != 3 or type(item[0]) is not str or item[0] not in NOTICE_KINDS
                   or any(type(text) is not str or not 1 <= len(text) <= MAX_ROSTER_NOTICE_TEXT
                          or text != text.strip() or not text.replace('\n', '').isprintable() for text in item[1:])
                   for item in templates):
                raise ValueError("A roster template requires valid Chinese and English text.")
            if len({item[0] for item in templates}) != len(templates):
                raise ValueError("Use one bilingual template per roster notice type.")
            object.__setattr__(self, 'roster_notice_templates', tuple(sorted(templates)))
        if type(self.self_service_version) is not int or self.self_service_version not in {1, 2}:
            raise ValueError("Unknown self-service policy version.")
        if self.self_service_version == 2:
            fixed = {"general_review": "NO_MANUAL_REVIEW", "application_mode": "IMMEDIATE",
                "near_start": "FOLLOW_GENERAL_REVIEW", "pending_boundary": "RECHECK_AND_ROUTE",
                "exchange_scope": "REGULAR_SAME_WEEK", "final_cutoff_minutes": 30}
            if any(getattr(self, key) != value for key, value in fixed.items()):
                raise ValueError("V10 self-service requires bilateral automatic application and the 30-minute cutoff.")
        modes = {
            "general_review": {None, "HEAD_REQUIRED", "NO_MANUAL_REVIEW"},
            "application_mode": {None, "IMMEDIATE", "AWAITING_PUBLICATION"},
            "pending_boundary": {None, "RECHECK_AND_ROUTE", "STOP_FOR_RECONFIRMATION"},
            "exchange_scope": {None, "REGULAR_SAME_WEEK"},
            "return_consent": {None, "AGREED_BOUNDS", "EXACT_CONFIRMATION", "BOUNDS_AND_EXACT"},
            "return_scope": {None, "EXPLICIT_PER_REQUEST"},
            # Structural/product choices not silently activated by this increment.
            "interval_composition": {None}, "self_review": {None},
            "waiver_review": {"HEAD_REQUIRED", "FOLLOW_GENERAL_REVIEW"},
            "near_start": {"EMERGENCY_HEAD_REVIEW", "FOLLOW_GENERAL_REVIEW"},
            "fulfilment": {"AUTO_DEEMED_WITH_HEAD_EXCEPTION"},
        }
        for name, choices in modes.items():
            value = getattr(self, name)
            if value is not None and type(value) is not str or value not in choices:
                raise ValueError(f"Invalid collaboration policy field: {name}")
        if self.reply_timeout_enabled is not None and type(self.reply_timeout_enabled) is not bool:
            raise ValueError("Reply timeout switch must be configured explicitly.")
        for name in ("reply_timeout_seconds", "ordinary_cutoff_minutes", "final_cutoff_minutes"):
            value = getattr(self, name)
            if value is not None and (type(value) is not int or not 0 <= value <= 2**31 - 1):
                raise ValueError(f"Invalid duration: {name}")
        if self.reply_timeout_enabled is True:
            if not self.reply_timeout_seconds:
                raise ValueError("An enabled reply timeout needs a positive duration.")
        elif self.reply_timeout_seconds is not None:
            raise ValueError("A disabled or unset reply timeout cannot contain a duration.")
        if (self.ordinary_cutoff_minutes is not None and self.final_cutoff_minutes is not None
                and self.ordinary_cutoff_minutes < self.final_cutoff_minutes):
            raise ValueError("Ordinary cutoff must not follow the final cutoff.")
        if self.timezone is not None:
            if type(self.timezone) is not str or not self.timezone or self.timezone != self.timezone.strip():
                raise ValueError("Use an explicit IANA business timezone.")
            try:
                ZoneInfo(self.timezone)
            except (ZoneInfoNotFoundError, ValueError) as error:
                raise ValueError("Unknown business timezone.") from error

    def missing_for(self, operation: str) -> tuple[str, ...]:
        exchange = ("general_review", "application_mode", "timezone", "reply_timeout_enabled",
            "ordinary_cutoff_minutes", "final_cutoff_minutes", "pending_boundary", "exchange_scope")
        required = {
            "availability_permanent": (), "availability_temporary": ("interval_composition",),
            "exchange": exchange, "one_way_cover": exchange, "reciprocal": (*exchange, "return_consent", "return_scope"),
            "automatic_fulfilment": ("timezone",),
            "waiver": ("reply_timeout_enabled",) + (("general_review",) if self.waiver_review == "FOLLOW_GENERAL_REVIEW" else ()),
        }
        if operation not in required:
            raise ValueError("Unknown collaboration operation.")
        missing = tuple(name for name in required[operation] if getattr(self, name) is None)
        if operation == "one_way_cover" and self.self_service_version != 2:
            missing += ("self_service_version_2",)
        return missing


def encode_policy(value: CollaborationPolicy) -> str:
    if type(value) is not CollaborationPolicy:
        raise ValueError("A typed collaboration policy is required.")
    payload = asdict(value)
    if not value.roster_notice_templates:
        payload.pop("roster_notice_templates")
    if value.roster_announcement_audience == 'team':
        payload.pop('roster_announcement_audience')
    if value.roster_notify_non_assignment_revisions:
        payload.pop('roster_notify_non_assignment_revisions')
    if not value.duty_reminder_lead_minutes:
        payload.pop('duty_reminder_lead_minutes')
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def decode_policy(raw: str) -> CollaborationPolicy:
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate collaboration policy field.")
            result[key] = value
        return result
    value = json.loads(raw, object_pairs_hook=unique)
    if type(value) is not dict or set(value) - {field.name for field in fields(CollaborationPolicy)}:
        raise ValueError("Unknown collaboration policy fields.")
    if "roster_notice_templates" in value:
        templates = value["roster_notice_templates"]
        if type(templates) is not list or any(type(item) is not list for item in templates):
            raise ValueError("Invalid stored roster notice templates.")
        value["roster_notice_templates"] = tuple(tuple(item) for item in templates)
    return CollaborationPolicy(**value)


def v10_self_service(value: CollaborationPolicy) -> CollaborationPolicy:
    """Prospective explicit policy; never mutate a stored request or its revision."""
    if type(value) is not CollaborationPolicy:
        raise ValueError("A typed collaboration policy is required.")
    return replace(value, self_service_version=2, general_review="NO_MANUAL_REVIEW",
        application_mode="IMMEDIATE", near_start="FOLLOW_GENERAL_REVIEW",
        pending_boundary="RECHECK_AND_ROUTE", exchange_scope="REGULAR_SAME_WEEK",
        final_cutoff_minutes=30, ordinary_cutoff_minutes=max(30, value.ordinary_cutoff_minutes or 30))
