"""Fixed report tickets for a current Head; no generic Member export grant."""
from dataclasses import dataclass, replace
from datetime import date
from hashlib import sha256
import json
import re

from nicegui_app.access_context import AccessMode
from nicegui_app.application_mode import current_application_mode
from nicegui_app.services.guest_downloads import guest_download_registry
from nicegui_app.services.period_report import PeriodSummaryReport
from nicegui_app.services.period_report_export import (
    build_period_report_json, build_period_report_pdf, period_report_payload,
)
from nicegui_app.services.service_report_export import (
    build_service_report_json, build_service_report_pdf, service_report_payload,
)
from nicegui_app.services.workflow_types import WorkflowConflictError
from roster_core.service_minutes import ServiceMinutesReport
from roster_policy.configurable import parse_business_id


@dataclass(frozen=True)
class HeadReportDownloadAuthority:
    subject: str
    school_year: int
    report_kind: str
    start: date | None
    end: date | None
    source: str
    digest: str
    person_id: str | None = None
    format: str = "json"
    demo: bool = False
    scope_token: str | None = None
    service: str | None = None

    def __post_init__(self):
        if (type(self.subject) is not str or not 1 <= len(self.subject) <= 256
                or type(self.school_year) is not int or not 1 <= self.school_year <= 9998
                or self.report_kind not in {"period", "hours"}
                or any(value is not None and type(value) is not date for value in (self.start, self.end))
                or self.source not in ({"dated", "legacy"} if self.report_kind == "period" else {"all", "weekly", "cp"})
                or self.format not in {"zh", "en", "json"} or type(self.demo) is not bool
                or (self.person_id is not None and (type(self.person_id) is not str or not self.person_id))
                or (self.person_id is not None and self.format == "json")
                or type(self.digest) is not str or re.fullmatch("[0-9a-f]{64}", self.digest) is None):
            raise ValueError("Use one exact Head report source authority.")
        if self.service is not None:
            if self.report_kind != "hours":
                raise ValueError("A service filter belongs to scheduled hours.")
            parse_business_id(self.service)


def _year(portal):
    principal = portal._guard()
    if principal.mode is not AccessMode.MEMBER:
        raise PermissionError("A current Member-mode Head is required.")
    with portal._workflow._session() as session:
        portal._workflow._begin_consistent_read(session)
        return portal._study_head(session)[1]


def _digest(report):
    if type(report) is PeriodSummaryReport:
        payload = period_report_payload(report)
        payload["report"].pop("generated_at")
    elif type(report) is ServiceMinutesReport:
        payload = service_report_payload(report, demo=False)
    else:
        raise ValueError("Use a captured report from the Head report reader.")
    return sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _capture(portal, authority):
    if portal.study_scope_token != authority.scope_token or _year(portal) != authority.school_year:
        raise PermissionError("The Head report belongs to another school year.")
    if authority.demo != current_application_mode().is_practice:
        raise WorkflowConflictError("The report's application profile changed; review it again.")
    workspace = portal.roster_workspace()
    report = (workspace.build_period_report(period_start=authority.start, period_end=authority.end,
        source_domain=authority.source) if authority.report_kind == "period" else
        workspace.scheduled_service_report(start=authority.start, end=authority.end, mode=authority.source))
    if authority.service is not None:
        report = report.for_service(authority.service)
    if _year(portal) != authority.school_year or _digest(report) != authority.digest:
        raise WorkflowConflictError("The report source changed; review it again before exporting.")
    if authority.person_id is not None:
        identities = ({person.person_id for person in report.contributions} if authority.report_kind == "period"
                      else {person.person_id for person in report.people})
        if authority.person_id not in identities:
            raise WorkflowConflictError("The selected person is no longer part of the reviewed report.")
    return report


def issue_period(portal, report, *, kind, person_id=None):
    if type(report) is not PeriodSummaryReport or kind not in {"zh", "en", "json"}:
        raise ValueError("Use a reviewed period summary and a fixed export format.")
    if person_id is not None and (type(person_id) is not str or not person_id or kind == "json"
            or person_id not in {person.person_id for person in report.contributions}):
        raise ValueError("Select a report person and a Chinese or English PDF statement.")
    principal = portal._guard()
    demo = current_application_mode().is_practice
    authority = HeadReportDownloadAuthority(principal.subject, _year(portal), "period",
        report.requested_start, report.requested_end, report.source_domain, _digest(report),
        person_id=person_id, format=kind, demo=demo, scope_token=portal.study_scope_token)
    _capture(portal, authority)
    download = (build_period_report_json(report, demo=demo) if kind == "json" else
                build_period_report_pdf(report, language=kind, person_id=person_id, demo=demo))
    return _issue(portal, authority, download)


def issue_hours(portal, report, *, kind, person_id=None, appearance=None):
    if type(report) is not ServiceMinutesReport or kind not in {"zh", "en", "json"}:
        raise ValueError("Use a reviewed service-hours report and a fixed export format.")
    if person_id is not None and (type(person_id) is not str or not person_id or kind == "json"
                                  or person_id not in {person.person_id for person in report.people}):
        raise ValueError("Select a person from this report and a Chinese or English PDF.")
    principal = portal._guard()
    demo = current_application_mode().is_practice
    authority = HeadReportDownloadAuthority(principal.subject, _year(portal), "hours",
        report.start, report.end, report.mode, _digest(report), person_id=person_id, format=kind,
        demo=demo, scope_token=portal.study_scope_token, service=report.service)
    _capture(portal, authority)
    download = (build_service_report_json(report, demo=demo) if kind == "json" else
        build_service_report_pdf(report, demo=demo, language=kind, person_id=person_id, appearance=appearance))
    return _issue(portal, authority, download)


def _issue(portal, authority, download):
    principal = portal._guard()
    if (principal.subject != authority.subject or portal.study_scope_token != authority.scope_token
            or _year(portal) != authority.school_year):
        raise PermissionError("The current Head report authority changed.")
    ticket = guest_download_registry().issue(access_mode=AccessMode.MEMBER, session_id=principal.session_id,
        filename=download.filename, content=download.content, media_type=download.media_type, head_report=authority)
    return ticket, download.filename, download.media_type


def authorize(portal, authority):
    if type(authority) is not HeadReportDownloadAuthority or portal._guard().subject != authority.subject:
        raise PermissionError("This is not your Head report download.")
    _capture(portal, authority)
    return True
