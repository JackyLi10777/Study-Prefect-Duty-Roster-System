"""Bind Study administrative exceptions to their actual dated sources."""
from datetime import date
import json

from sqlalchemy import and_, func, or_, select

from nicegui_app.persistence.models import (
    DatedDraftCurrentRecord, DatedDraftRevisionRecord, MemberExchangeRecord,
    OperationCommandRecord, PublicationCurrentRecord, PublicationRevisionRecord, ReciprocalObligationRecord,
)
from roster_core.publication import PublicationId
from nicegui_app.services.member_authorization import resolve_actor


def administrative_scope(portal, session, principal, *, command=None):
    actor = resolve_actor(session, principal, system_admin=True, require_team=False)
    selected = portal._selected_study_year(session, actor)
    if portal._study_scope.selection is not None and selected is None:
        raise PermissionError("Reopen the current Study workspace.")
    year = selected if selected is not None else portal._study_year(session)
    scope = {"teamId": "study_prefects", "yearStart": year}
    if command:
        stored = session.get(OperationCommandRecord, command)
        if stored and stored.status == "committed":
            receipt = json.loads(stored.result_json)
            previous = receipt.get("actorEvidence", {})
            current = actor.evidence()
            if (any(previous.get(key) != current[key] for key in
                    ("accountId", "personId", "identityId", "identityVersion", "globalGrantVersion"))
                    or receipt.get("scope", scope) != scope):
                raise PermissionError("This exception receipt belongs to a different actor or workspace.")
    return actor, scope


def plan_in_year(plan, year):
    return plan.policy_ref.year_start == year and all(
        date(year, 9, 1) <= day < date(year + 1, 9, 1) for day in plan.schedule.dates)


def draft_revision_in_year(year):
    """The stored year and both ends of the actual dated revision must agree."""
    draft = DatedDraftRevisionRecord
    return (draft.year_start == year,
            func.json_extract(draft.document, "$.dates[0]") >= date(year, 9, 1).isoformat(),
            func.json_extract(draft.document, "$.dates[#-1]") < date(year + 1, 9, 1).isoformat())


def duty_sources_in_year(year):
    """Select the current draft and publication IDs by the exact dated source revision."""
    draft, current = DatedDraftRevisionRecord, DatedDraftCurrentRecord
    publication, pointer = PublicationRevisionRecord, PublicationCurrentRecord
    in_year = draft_revision_in_year(year)
    drafts = select(current.schedule_id).join(draft, and_(current.schedule_id == draft.schedule_id,
        current.version == draft.version)).where(*in_year)
    published = select(publication.schedule_id).join(pointer, and_(pointer.schedule_id == publication.schedule_id,
        pointer.version == publication.version)).join(draft, and_(publication.source_draft_id == draft.schedule_id,
        publication.source_draft_version == draft.version)).where(*in_year)
    return drafts, published


def request_in_year(year):
    drafts, published = duty_sources_in_year(year)
    return or_(MemberExchangeRecord.draft_id.in_(drafts), MemberExchangeRecord.schedule_id.in_(published))


def require_request_scope(portal, session, identity):
    year = portal._study_year(session)
    request = session.scalar(select(MemberExchangeRecord).where(MemberExchangeRecord.id == identity, request_in_year(year)))
    if request is None:
        raise PermissionError("Choose a request in the current Study school year.")
    document = json.loads(request.document)
    related = set(document.get("restorationScheduleIds", ()))
    previous_return = document.get("supersedesReturn")
    if previous_return:
        related.add(previous_return["scheduleId"])
    obligation_id = document.get("obligationId") or document.get("originalRequestId") or identity
    obligation = session.get(ReciprocalObligationRecord, obligation_id)
    if obligation:
        first = session.get(MemberExchangeRecord, obligation.id)
        related.add(first.schedule_id)
        if obligation.return_document:
            related.add(json.loads(obligation.return_document)["scheduleId"])
    for schedule_id in related:
        value = portal._workflow._read_publication(session, PublicationId(schedule_id))
        if not plan_in_year(value.plan, year):
            raise PermissionError("A linked duty belongs to another Study school year.")


def require_request_command(portal, session, principal, identity, command):
    administrative_scope(portal, session, principal, command=command)
    require_request_scope(portal, session, identity)
