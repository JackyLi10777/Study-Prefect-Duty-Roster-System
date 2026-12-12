"""Committed global-authority proofs for exact frozen occupancy exceptions."""
import hashlib
import json
from sqlalchemy import text
from roster_core.publication import decode_publication
from roster_core.assignment_exception import AssignmentException

OPERATION = "system_occupancy_exception"
INITIAL_PUBLICATION_AUDIT_KEY = "initialPublicationException"


def initial_publication_fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def validate_proofs(values, query):
    checked = set()
    for value in values:
        for grant in value.plan.occupancy_exceptions + value.plan.assignment_exceptions:
            if grant in checked:
                continue
            checked.add(grant)
            row = query("SELECT operation_type,status,result_json,request_fingerprint FROM operation_commands WHERE command_id=:command",
                        {"command": grant.command_id}).fetchone()
            receipt = json.loads(row[2]) if row and row[1] == "committed" else {}
            if grant.source_version == 0:
                validate_initial_proof(grant, row, receipt, query)
                continue
            actor = receipt.get("actorEvidence", {})
            field = "assignmentExceptions" if isinstance(grant, AssignmentException) else "exceptions"
            if (not row or row[0] != OPERATION or grant.payload() not in receipt.get(field, [])
                    or type(actor.get("globalGrantVersion")) is not int or actor["globalGrantVersion"] < 1
                    or not actor.get("accountId") or receipt.get("confirmed") is not True
                    or receipt.get("counterpartConsent") is not False or type(receipt.get("reason")) is not str):
                raise ValueError("Occupancy exception lacks its exact committed System Administrator proof.")
            original = query("SELECT document,command_id FROM publication_revisions WHERE schedule_id=:identity AND version=:version",
                             {"identity": grant.anchor.schedule_id, "version": grant.source_version+1}).fetchone()
            if not original:
                raise ValueError("Occupancy exception originating revision is missing.")
            document = decode_publication(original[0])
            expected = {"commandId": original[1], "scheduleId": grant.anchor.schedule_id,
                "version": grant.source_version+1, "documentDigest": hashlib.sha256(original[0].encode()).hexdigest()}
            if grant not in document.plan.occupancy_exceptions + document.plan.assignment_exceptions or expected not in receipt.get("publications", []):
                raise ValueError("Occupancy exception is not bound to its exact originating revision.")


def validate_initial_proof(grant, command, receipt, query):
    from roster_core.command_identity import operation_fingerprint

    rows = query("SELECT actor_mode,actor_subject,metadata_json FROM audit_events "
                 "WHERE command_id=:command AND event_type='publication_published'",
                 {"command": grant.command_id}).fetchall()
    if not command or command[0] != "publication_published" or command[1] != "committed" or len(rows) != 1:
        raise ValueError("First-publication exception lacks a committed review.")
    mode, subject, raw = rows[0]
    audit = json.loads(raw)
    authority = audit.get("headAuthority", {})
    proof = audit.get(INITIAL_PUBLICATION_AUDIT_KEY, {})
    review = proof.get("review", {})
    version = query("SELECT document,command_id FROM publication_revisions "
                    "WHERE schedule_id=:identity AND version=1",
                    {"identity": grant.anchor.schedule_id}).fetchone()
    if not version or version[1] != grant.command_id:
        raise ValueError("First-publication exception lacks its originating revision.")
    value = decode_publication(version[0])
    expected = {"scheduleId": value.identity.value, "version": 1,
                "documentDigest": hashlib.sha256(version[0].encode()).hexdigest()}
    payload = {"draftId": value.source.identity, "expectedDraftVersion": value.source.version,
               "approvals": sorted([[item.seat.value, item.reference, item.reason, item.source] for item in value.approvals]),
               "administrativeException": {key: proof.get(key) for key in ("fingerprint", "confirmed", "reason")},
               "headActor": subject}
    if (mode != "member" or not subject or authority.get("role") != "system_administrator"
            or authority.get("teamId") != "study_prefects" or authority.get("yearStart") != value.plan.policy_ref.year_start
            or not authority.get("accountId") or not authority.get("identityId")
            or type(authority.get("globalGrantVersion")) is not int or authority["globalGrantVersion"] < 1
            or value.operation != "published" or value.version != 1 or value.command_id != grant.command_id
            or value.identity.value != grant.anchor.schedule_id or receipt != expected
            or review.get("authority") != authority or review.get("source") != [value.source.identity, value.source.version, value.source.digest]
            or proof.get("confirmed") is not True or proof.get("counterpartConsent") is not False
            or type(proof.get("reason")) is not str or review.get("blockers") != [] or not review.get("warnings")
            or proof.get("fingerprint") != initial_publication_fingerprint(review)
            or command[3] != operation_fingerprint("publication_published", payload)
            or proof.get("exceptions") != [item.payload() for item in value.plan.occupancy_exceptions]
            or proof.get("assignmentExceptions") != [item.payload() for item in value.plan.assignment_exceptions]
            or grant not in value.plan.occupancy_exceptions + value.plan.assignment_exceptions):
        raise ValueError("First-publication exception does not match its committed scope, source and review.")


def validate_stored(session, values):
    validate_proofs(values, lambda sql, params: session.execute(text(sql), params))
