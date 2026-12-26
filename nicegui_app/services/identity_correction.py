"""Explicit identity corrections without rewriting immutable business evidence.

Reviewed merges handle account-bearing people without combining credentials.
Assignment attribution appends validated versions; original actors and consent
are retained. The older unallocated actions remain compatible entrypoints.
"""
import json
from sqlalchemy import select, or_
from roster_policy import is_chinese_display_name
from nicegui_app.persistence.models import (
    PersonRecord, TeamMembershipRecord, PersonSourceMappingRecord, PersonCorrectionRecord, PersonMergeRecord,
    MemberAccountRecord, MemberEmailRecord, LoginIdentityRecord, GlobalGrantRecord, AvailabilityReductionRecord,
    MemberExchangeRecord, ReciprocalObligationRecord, PublicationRevisionRecord, DatedDraftRevisionRecord,
    FairnessLedgerRecord, LeaveDeclarationRecord, PersonNoticeRecord, ExchangeEventRecord,
    AvailabilityChangeRecord, LoginTransferRecord)
from nicegui_app.services.member_authorization import member_business_time, resolve_actor
from nicegui_app.services.member_security import current_study_class, digest
from nicegui_app.services.workflow_types import WorkflowConflictError


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def record_data(record):
    return {column.name: (value.isoformat() if hasattr(value, "isoformat") else value)
            for column in record.__table__.columns for value in (getattr(record, column.name),)}


def contains_id(value, identity):
    if isinstance(value, dict):
        return any(contains_id(item, identity) for item in value.values())
    if isinstance(value, list):
        return any(contains_id(item, identity) for item in value)
    return value == identity


def document_mentions(model, document, identity):
    raw = json.loads(document)
    # Publication stores the canonical draft as JSON text, not a nested object.
    # Read that exact contract; substring/name matching misses or misattributes it.
    if model is PublicationRevisionRecord:
        raw = {**raw, "plan": json.loads(raw["plan"])}
    return contains_id(raw, identity)


def impact(session, identity, *, verify_ownership=True):
    person = session.get(PersonRecord, identity)
    if person is None:
        raise WorkflowConflictError("Select an existing person by ID.")
    memberships = session.scalars(select(TeamMembershipRecord).where(TeamMembershipRecord.person_id == identity)
        .order_by(TeamMembershipRecord.membership_id)).all()
    account = session.scalar(select(MemberAccountRecord).where(MemberAccountRecord.prefect_id == identity))
    mappings = session.scalars(select(PersonSourceMappingRecord).where(PersonSourceMappingRecord.person_id == identity)
        .order_by(PersonSourceMappingRecord.namespace, PersonSourceMappingRecord.source_key)).all()
    documents = {}
    for model in (DatedDraftRevisionRecord, PublicationRevisionRecord):
        documents[model.__tablename__] = [
            {"scheduleId": row.schedule_id, "version": row.version, "digest": digest(row.document)}
            for row in session.scalars(select(model).order_by(model.schedule_id, model.version))
            if document_mentions(model, row.document, identity)]
    requests = session.scalars(select(MemberExchangeRecord).where(or_(MemberExchangeRecord.applicant_id == account.id,
        MemberExchangeRecord.recipient_id == account.id)).order_by(MemberExchangeRecord.id)).all() if account else []
    obligations = session.scalars(select(ReciprocalObligationRecord).where(or_(
        ReciprocalObligationRecord.id.in_([row.id for row in requests]),
        ReciprocalObligationRecord.obligor_person_id == identity,
        ReciprocalObligationRecord.entitled_person_id == identity)).order_by(ReciprocalObligationRecord.id)).all()
    from nicegui_app.services.obligation_ownership import parties
    return {"person": record_data(person), "memberships": [record_data(row) for row in memberships],
        "mappings": [record_data(row) for row in mappings],
        "account": record_data(account) if account else None,
        "mailbox": record_data(session.get(MemberEmailRecord, identity)) if session.get(MemberEmailRecord, identity) else None,
        "logins": [record_data(row) for row in session.scalars(select(LoginIdentityRecord).where(LoginIdentityRecord.account_id == account.id)
            .order_by(LoginIdentityRecord.id))] if account else [],
        "grants": [record_data(row) for row in session.scalars(select(GlobalGrantRecord).where(GlobalGrantRecord.account_id == account.id)
            .order_by(GlobalGrantRecord.grant))] if account else [],
        "requests": [{"id": row.id, "version": row.version, "status": row.status, "digest": digest(row.document),
            "applicantAccountId": row.applicant_id, "recipientAccountId": row.recipient_id, "proposal": json.loads(row.document),
            "events": [record_data(event) for event in session.scalars(select(ExchangeEventRecord)
                .where(ExchangeEventRecord.request_id == row.id).order_by(ExchangeEventRecord.version))]} for row in requests],
        "obligations": [{**record_data(row), "ownership": parties(session, session.get(MemberExchangeRecord, row.id), verify=verify_ownership)}
                        for row in obligations],
        "availabilityRequests": [record_data(row) for row in session.scalars(select(AvailabilityReductionRecord)
            .where(AvailabilityReductionRecord.prefect_id == identity).order_by(AvailabilityReductionRecord.id))],
        "fairness": [record_data(row) for row in session.scalars(select(FairnessLedgerRecord).where(FairnessLedgerRecord.prefect_id == identity).order_by(FairnessLedgerRecord.id))],
        "leaves": [record_data(row) for row in session.scalars(select(LeaveDeclarationRecord).where(LeaveDeclarationRecord.prefect_id == identity).order_by(LeaveDeclarationRecord.id))],
        "availabilityFacts": [record_data(row) for row in session.scalars(select(AvailabilityChangeRecord)
            .where(AvailabilityChangeRecord.person_id == identity).order_by(AvailabilityChangeRecord.sequence))],
        "bindingTransfers": [record_data(row) for row in session.scalars(select(LoginTransferRecord)
            .where(or_(LoginTransferRecord.source_account_id == account.id, LoginTransferRecord.target_account_id == account.id))
            .order_by(LoginTransferRecord.login_id))] if account else [],
        **documents}


class IdentityCorrection:
    def __init__(self, portal):
        self.portal, self.workflow = portal, portal._workflow

    def _people_rows(self, statement):
        principal = self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            resolve_actor(session, principal, system_admin=True, require_team=False)
            current = current_study_class(member_business_time(session).membership_date)
            # Look outside this page too, including after a rename.
            from sqlalchemy.orm import aliased
            peer = aliased(PersonRecord)
            namesake = select(peer.id).where(peer.name_zh == PersonRecord.name_zh, peer.id != PersonRecord.id).exists()
            rows = session.execute(statement.add_columns(current, namesake))
            return [{"id": row.id, "name": row.name_zh, "nameEn": row.name_en, "version": row.version,
                     "className": (class_name or "").strip(), "namesake": has_peer} for row, class_name, has_peer in rows]

    def people(self, *, query="", page=1, with_page=False):
        if type(query) is not str or len(query) > 120 or type(page) is not int or page < 1:
            raise ValueError("Invalid identity search.")
        statement = select(PersonRecord).where(
            PersonRecord.name_zh.contains(query.strip(), autoescape=True)).order_by(PersonRecord.name_zh, PersonRecord.id)
        rows = self._people_rows(statement.offset((page-1)*20).limit(21 if with_page else 20))
        return {"items": rows[:20], "hasNext": len(rows) > 20} if with_page else rows

    def corrected_people(self, person_id, target_id):
        # A rename can move a person outside the current search or page.
        ids = [person_id, target_id] if target_id else [person_id]
        rows = self._people_rows(select(PersonRecord).where(PersonRecord.id.in_(ids)))
        return {row["id"]: row for row in rows}

    def attribution_inventory(self, person_id, action, *, expected_version, target_id=None):
        """First review stage: discover facts, never infer their disposition."""
        return self.preview(person_id, action, expected_version=expected_version,
                            values={"targetId": target_id, "dispositions": {}})

    def scheduling_inventory(self, person_id, target_id):
        principal = self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            resolve_actor(session, principal, system_admin=True, require_team=False)
            if person_id == target_id:
                raise ValueError("Choose two distinct people.")
            from nicegui_app.services.identity_scheduling import inventory, assignment_inventory
            before, target = impact(session, person_id), impact(session, target_id)
            return {"sourceVersion": before["person"]["version"], "memberships": inventory(session, (before,target)),
                "assignments":assignment_inventory(self.workflow,session,{person_id,target_id})}

    def _preview(self, session, principal, person_id, action, *, expected_version, values):
        actor = resolve_actor(session, principal, system_admin=True, require_team=False)
        before = impact(session, person_id)
        if type(expected_version) is not int or before["person"]["version"] != expected_version or type(values) is not dict:
            raise WorkflowConflictError("The identity changed. Review current evidence.")
        if action not in {"correct_name", "move_source_mapping", "merge_unallocated", "separate_unallocated", "merge_reviewed", "separate_reviewed", "attribute_manual_fairness", "correct_scheduling_inputs"}:
            raise ValueError("Select an explicit identity correction.")
        blockers, target = [], None
        merge = session.get(PersonMergeRecord, person_id)
        attribution = {}
        if action in {"merge_reviewed", "separate_reviewed"}:
            from nicegui_app.services import identity_attribution as attribution_service
            if set(values) != {"targetId", "dispositions"}:
                raise ValueError("Choose a target and explicit attribution dispositions.")
            separating = action == "separate_reviewed"
            target_id = merge.target_id if separating and merge and merge.active else values["targetId"]
            if separating and (merge is None or not merge.active or values["targetId"] not in {None, target_id}):
                raise WorkflowConflictError("Select the active recorded merge to correct.")
            if not target_id or target_id == person_id:
                raise ValueError("Select two distinct identities.")
            target = impact(session, target_id)
            from nicegui_app.services import identity_links
            group, links = identity_links.connected(session,person_id,target_id)
            related = [impact(session,identity) for identity in group if identity not in {person_id,target_id}]
            items = attribution_service.inventory(self.workflow, session, before, target, separating=separating, related=related)
            identity_links.add_resources(items,links,group,primary=person_id)
            items.sort(key=lambda item:item["key"])
            unresolved = attribution_service.validate_choices(items, values["dispositions"])
            if unresolved:
                blockers.append("choose_attribution")
            attribution = {"resources": items, "relatedPeople":related, "unresolved": unresolved, "preparedDocuments": [],
                "accountPolicy": "Separate bindings; no credential, privilege or consent union",
                "historicalResponsibilityPolicy": "Original actors retained; current obligation owners require separate explicit choices"}
            if not unresolved:
                choices = values["dispositions"]
                attribution["mergeLinks"] = identity_links.preview(links,items,choices,source=person_id,target=target_id,separating=separating)
                blockers.extend(attribution["mergeLinks"]["blockers"])
                from nicegui_app.services.member_directory_guard import preserve_last_head
                suspended = {item["reference"] for item in items
                             if item["kind"] == "account" and choices[item["key"]] == "SUSPEND_BOUND"}
                if actor.account.id in suspended:
                    blockers.append("use_independent_administrator")
                activity = attribution_service.membership_activity(items, choices)
                preserve_last_head(session, activity=activity, suspended=suspended)
                attribution["leaveConflicts"] = attribution_service.leave_conflicts(session, items, choices)
                if attribution["leaveConflicts"]:
                    blockers.append("leave_attribution_conflict")
                attribution["ownershipConflicts"] = attribution_service.ownership_conflicts(self.workflow, session, items, choices)
                if attribution["ownershipConflicts"]:
                    blockers.append("obligation_ownership_review_required")
                conflicts = attribution_service.membership_conflicts(session, activity)
                if conflicts:
                    blockers.append("assist_weekday_already_owned")
                    attribution["membershipConflicts"] = conflicts
                try:
                    _, _, proofs = attribution_service.prepare(self.workflow, session, items, choices,
                        parent_command="identity-review", activity=activity)
                    attribution["preparedDocuments"] = proofs
                except ValueError as error:
                    blockers.append("assignment_constraints")
                    attribution["constraintDetail"] = str(error)
                if not separating and not any(row["active"] for row in target["memberships"]):
                    blockers.append("target_membership_required")
        elif action == "correct_scheduling_inputs":
            if not values.get("targetId") or values["targetId"] == person_id:
                raise ValueError("Review two distinct person IDs for scheduling-input attribution.")
            from nicegui_app.services.identity_scheduling import preview as scheduling_preview
            target = impact(session, values["targetId"])
            attribution["schedulingInputs"] = scheduling_preview(self.workflow, session, before, target, values)
            blockers.extend(attribution["schedulingInputs"]["blockers"])
        elif action == "attribute_manual_fairness":
            if not values.get("targetId") or values["targetId"] == person_id:
                raise ValueError("Choose distinct source and target person IDs.")
            from nicegui_app.services.identity_fairness import preview as fairness_preview
            target = impact(session, values["targetId"])
            attribution["manualFairness"] = fairness_preview(before, target, values)
            blockers.extend(attribution["manualFairness"]["blockers"])
        elif action == "correct_name":
            if set(values) != {"nameZh", "nameEn"} or type(values["nameZh"]) is not str or not is_chinese_display_name(values["nameZh"]) or len(values["nameZh"]) > 120:
                raise ValueError("Supply the confirmed Chinese display name and optional English name.")
            if values["nameEn"] is not None and (type(values["nameEn"]) is not str or len(values["nameEn"]) > 120):
                raise ValueError("Invalid English display name.")
        elif action in {"move_source_mapping", "merge_unallocated"}:
            required = {"targetId", "namespace", "sourceKey"} if action == "move_source_mapping" else {"targetId", "membershipDisposition"}
            if set(values) != required or values["targetId"] == person_id:
                raise ValueError("Select distinct source and target identities and explicit dispositions.")
            target = impact(session, values["targetId"])
            if action == "move_source_mapping":
                mapping = session.get(PersonSourceMappingRecord, (values["namespace"], values["sourceKey"]))
                if mapping is None or mapping.person_id != person_id:
                    raise WorkflowConflictError("The selected source mapping changed.")
            else:
                if values["membershipDisposition"] != "KEEP_TARGET_PROFILE":
                    blockers.append("choose_membership_disposition")
                if before["account"] or before["mailbox"]:
                    blockers.append("account_disposition_executor_not_implemented")
                if any(before[key] for key in ("dated_draft_revisions", "publication_revisions", "requests", "obligations", "availabilityRequests", "fairness", "leaves")):
                    blockers.append("business_attribution_executor_not_implemented")
                if any(row["history_weight"] or row["history_duties"] or row["history_weight_anchor"] or row["history_duties_anchor"] for row in before["memberships"]):
                    blockers.append("fairness_attribution_executor_not_implemented")
                if not any(row["active"] and row["is_current"] for row in target["memberships"]):
                    blockers.append("target_membership_required")
                linked = session.scalar(select(PersonMergeRecord.source_id).where(PersonMergeRecord.active.is_(True),
                    or_(PersonMergeRecord.target_id.in_((person_id, values["targetId"])), PersonMergeRecord.source_id.in_((person_id, values["targetId"])))))
                if linked:
                    blockers.append("merge_chain_disposition_not_implemented")
        else:
            if values or merge is None or not merge.active:
                raise WorkflowConflictError("Select an active recorded merge for correction.")
            target = impact(session, merge.target_id)
            if "memberships" not in json.loads(merge.restoration) or digest([before, target]) != merge.after_fingerprint:
                blockers.append("post_merge_attribution_required")
        if merge is not None and merge.active and action not in {"separate_unallocated", "separate_reviewed", "attribute_manual_fairness", "correct_scheduling_inputs"}:
            blockers.append("source_already_merged")
        if target:
            target_merge = session.get(PersonMergeRecord, target["person"]["id"])
            if target_merge is not None and target_merge.active and action not in {"attribute_manual_fairness", "merge_reviewed", "separate_reviewed", "correct_scheduling_inputs"}:
                blockers.append("target_already_merged")
        proof = {"personId": person_id, "action": action, "values": values, "before": before, "target": target,
            "mergeVersion": merge.version if merge else None, "blockers": blockers,
            "actorEvidence": actor.evidence(), "historicalDocumentsUnchanged": True,
            "credentialsAndConsentNotTransferred": True, **attribution}
        return {**proof, "fingerprint": digest(proof), "nextActor": "system_administrator",
                "actions": [] if blockers else ["confirm_correction"]}, actor

    def preview(self, person_id, action, **kwargs):
        principal = self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            return self._preview(session, principal, person_id, action, **kwargs)[0]

    def apply(self, person_id, action, *, expected_version, values, fingerprint, confirmed, command_id, reason=""):
        from roster_core.command_identity import normalize_command_id
        command_id = normalize_command_id(command_id)
        if confirmed is not True or type(reason) is not str or len(reason) > 2000:
            raise ValueError("Explicitly confirm the identity impact.")
        principal = self.portal._guard()
        def perform(session):
            review, actor = self._preview(session, principal, person_id, action, expected_version=expected_version, values=values)
            if review["fingerprint"] != fingerprint or review["blockers"]:
                raise WorkflowConflictError("Identity impact changed or requires unresolved attribution. No changes were saved.")
            person = session.get(PersonRecord, person_id)
            target_id = review["target"]["person"]["id"] if review["target"] else None
            publications, drafts, ownership = [], [], []
            if action in {"merge_reviewed", "separate_reviewed"}:
                from nicegui_app.services import identity_attribution as attribution_service
                from nicegui_app.services import member_availability_coordination as coordinated
                items, choices = review["resources"], values["dispositions"]
                attribution_service.store_resources(self.workflow, session, items, choices, command_id=command_id)
                prepared, prepared_drafts, _ = attribution_service.prepare(self.workflow, session, items, choices,
                    parent_command=command_id, activity=None)
                coordinated.store(self.workflow, session, prepared, parent_command=command_id)
                publications = coordinated.publication_receipts(prepared)
                drafts = attribution_service.store_drafts(self.workflow, session, prepared_drafts, parent_command=command_id)
                ownership = attribution_service.store_ownership(self.workflow, session, items, choices,
                    actor=actor, command_id=command_id)
                previous = session.get(PersonMergeRecord, person_id)
                if previous is None:
                    previous = PersonMergeRecord(source_id=person_id, target_id=target_id, version=0)
                    session.add(previous)
                previous.target_id, previous.active, previous.command_id = target_id, action == "merge_reviewed", command_id
                previous.version += 1
                previous.restoration = encoded({"source": review["before"], "target": review["target"],
                                                "resources": items, "dispositions": choices})
                previous.after_fingerprint = "0"*64
            elif action == "correct_scheduling_inputs":
                from nicegui_app.services.identity_scheduling import store as store_scheduling, prepare as prepare_scheduling
                from nicegui_app.services import member_availability_coordination as coordinated
                store_scheduling(self.workflow, session, review["schedulingInputs"], command_id=command_id)
                prepared = prepare_scheduling(self.workflow,session,review["schedulingInputs"],parent_command=command_id,preview_only=False)
                coordinated.store(self.workflow,session,prepared,parent_command=command_id)
                publications = coordinated.publication_receipts(prepared)
            elif action == "attribute_manual_fairness":
                from nicegui_app.services.identity_fairness import store as store_fairness
                store_fairness(self.workflow, session, review["manualFairness"])
            elif action == "correct_name":
                person.name_zh, person.name_en = values["nameZh"].strip(), (values["nameEn"] or "").strip() or None
            elif action == "move_source_mapping":
                mapping = session.get(PersonSourceMappingRecord, (values["namespace"], values["sourceKey"]))
                mapping.person_id, mapping.command_id = target_id, command_id
                mapping.version += 1
            elif action == "merge_unallocated":
                for row in session.scalars(select(TeamMembershipRecord).where(TeamMembershipRecord.person_id == person_id)):
                    row.active = False
                    row.membership_version += 1
                for mapping in session.scalars(select(PersonSourceMappingRecord).where(PersonSourceMappingRecord.person_id == person_id)):
                    mapping.person_id, mapping.command_id = target_id, command_id
                    mapping.version += 1
                previous = session.get(PersonMergeRecord, person_id)
                if previous is None:
                    previous = PersonMergeRecord(source_id=person_id, target_id=target_id, version=0)
                    session.add(previous)
                previous.target_id, previous.active, previous.command_id = target_id, True, command_id
                previous.version += 1
                previous.restoration, previous.after_fingerprint = encoded(review["before"]), "0"*64
            else:
                previous = session.get(PersonMergeRecord, person_id)
                original = json.loads(previous.restoration)
                for item in original["memberships"]:
                    row = session.get(TeamMembershipRecord, item["membership_id"])
                    row.active = item["active"]
                    row.membership_version += 1
                for item in original["mappings"]:
                    mapping = session.get(PersonSourceMappingRecord, (item["namespace"], item["source_key"]))
                    mapping.person_id, mapping.command_id = person_id, command_id
                    mapping.version += 1
                previous.active, previous.command_id = False, command_id
                previous.version += 1
            person.version += 1
            person.updated_at = self.workflow._now()
            if target_id:
                target = session.get(PersonRecord, target_id)
                target.version += 1
                target.updated_at = self.workflow._now()
            related_ids = [side["person"]["id"] for side in review.get("relatedPeople",[])]
            for identity in related_ids:
                related_person = session.get(PersonRecord,identity)
                related_person.version += 1
                related_person.updated_at = self.workflow._now()
            session.flush()
            after = [impact(session, person_id, verify_ownership=False),
                     impact(session, target_id, verify_ownership=False) if target_id else None]
            related_after = [impact(session,identity,verify_ownership=False) for identity in related_ids]
            if action in {"merge_unallocated", "merge_reviewed", "separate_reviewed"}:
                previous.after_fingerprint = digest(after)
            session.add(PersonCorrectionRecord(command_id=command_id, person_id=person_id, actor_account_id=actor.account.id,
                action=action, evidence=encoded({"review": review, "after": after, "relatedAfter":related_after, "reason": reason}), created_at=self.workflow._now()))
            from nicegui_app.persistence.person_notices import record_team_notice
            replacement_ids = {item["personId"] for item in review.get("schedulingInputs",{}).get("adjustments",[])}
            record_team_notice(session, membership_date=member_business_time(session).membership_date, command_id=command_id, person_ids={person_id, target_id, *related_ids, *replacement_ids} - {None},
                team_id="study_prefects", kind="identity_correction", head_kind="identity_correction", now=self.workflow._now())
            return {"personId": person_id, "version": person.version, "action": action, "targetId": target_id,
                    "notificationRecorded": True, "historicalDocumentsUnchanged": True,
                    "publications": publications, "drafts": drafts, "ownership": ownership,
                    **({"schedulingInputs": review["schedulingInputs"]} if action == "correct_scheduling_inputs" else {}),
                    **({"manualFairness": review["manualFairness"]} if action == "attribute_manual_fairness" else {})}
        from nicegui_app.services.identity_attribution import backup_children
        return self.portal._command("person_identity_corrected", command_id,
            {"personId": person_id, "action": action, "version": expected_version, "values": values,
             "fingerprint": fingerprint, "reason": reason}, perform, system_admin=True,
            recovery_children=lambda session, receipt: backup_children(self.workflow, session, receipt, command_id))
