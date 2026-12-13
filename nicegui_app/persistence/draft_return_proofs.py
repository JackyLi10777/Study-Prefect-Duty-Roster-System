"""Committed source/consent/application proofs for initial draft transfers."""
import hashlib
import json

from sqlalchemy import bindparam, text
from roster_core.draft_returns import intended_assignment
from roster_core.publication import DraftSource, decode_publication, encode_publication
from roster_core.schedule_draft import decode_draft
from .member_exchanges import encoded, same_assignment
from .member_weekday_consent import PROOF_QUERY


DRAFT_QUERY = """SELECT r.id,r.draft_id,r.document,d.document,e.version,e.evidence,e.command_id,
 p.command_id,p.status,p.operation_type,p.result_json, v.document
 FROM member_exchanges r
 LEFT JOIN dated_draft_revisions d ON d.schedule_id=r.draft_id AND d.version=json_extract(r.document,'$.draftVersion')
 LEFT JOIN exchange_events e ON e.request_id=r.id AND e.action='APPLIED' AND e.actor_basis='operator_publication'
 LEFT JOIN operation_commands p ON p.command_id=json_extract(e.evidence,'$.parentPublicationCommand')
 LEFT JOIN publication_revisions v ON v.command_id=p.command_id"""


def _digest(document):
    return hashlib.sha256(encoded(document).encode()).hexdigest()


def _committed(row, *, identity, version, digest):
    result = json.loads(row[13]) if row[11] == "committed" else {}
    if (result.get("id") != identity or result.get("version") != version
            or result.get("proposalDigest") != digest or json.loads(row[9]).get("proposalDigest") != digest):
        raise ValueError("The draft transfer lacks its exact committed request receipt.")
    return result


def _bilateral(rows, document):
    identity, _, applicant, recipient = rows[0][:4]
    digest = _digest(document)
    selected = [row for row in rows if row[6] in {"SUBMITTED", "ACCEPTED"}]
    if len(selected) != 2 or [row[6] for row in selected] != ["SUBMITTED", "ACCEPTED"]:
        raise ValueError("Independent bilateral draft-return consent is missing.")
    for row, actor, operation, party in zip(selected, (applicant, recipient),
            ("member_exchange_submitted", "member_exchange_action"), ("applicant", "recipient")):
        if (row[7] != actor or row[8] != "member_consent" or row[12] != operation
                or json.loads(row[9]).get("oneOffConsent", []) != [s for s in document.get("oneOffRequested", []) if s["party"] == party]):
            raise ValueError("The receiving member did not consent to this exact draft duty.")
        _committed(row, identity=identity, version=row[5], digest=digest)


def validate_draft_return_proofs(publications, draft_rows, event_rows):
    grouped, sources = {}, {}
    for row in event_rows:
        grouped.setdefault(row[0], []).append(row)
    for rows in grouped.values():
        rows.sort(key=lambda row: row[5])
    for row in draft_rows:
        if row[0] in sources:
            raise ValueError("A draft request cannot have multiple operator applications.")
        sources[row[0]] = row
    for value in publications:
        for transfer in value.draft_returns:
            row, events = sources.get(transfer.request_id), grouped.get(transfer.request_id, [])
            if row is None or not events:
                raise ValueError("Draft transfer source or request history is missing.")
            document = json.loads(row[2])
            source = decode_draft(row[3])
            before = intended_assignment(source, transfer.seat)
            expected_after = {**before, "personId": transfer.to_person}
            if (row[1] != value.source.identity or document.get("kind") != "DRAFT_RECIPROCAL_RETURN"
                    or document.get("draftId") != row[1] or document.get("scheduleId") is not None
                    or document.get("obligationId") != transfer.obligation_id or _digest(document) != transfer.proposal_digest
                    or DraftSource.capture(row[1], document["draftVersion"], source) != transfer.reviewed_source
                    or document.get("draftDigest") != transfer.reviewed_source.digest
                    or len(document.get("before", [])) != 1 or len(document.get("after", [])) != 1
                    or before["personId"] != transfer.from_person or not same_assignment(document["before"][0], before)
                    or not same_assignment(document["after"][0], expected_after)
                    or bool(document.get("oneOffRequested")) != transfer.one_off):
                raise ValueError("The publication transfer differs from its exact consented draft source.")
            if document.get("usesBoundConsent"):
                origin_rows = grouped.get(transfer.obligation_id, [])
                if not origin_rows:
                    raise ValueError("Original bounded-consent evidence is missing.")
                origin = json.loads(origin_rows[0][4])
                from roster_core.reciprocal import parse_terms
                terms = document["returnTerms"]
                if (origin["returnTerms"] != terms or _digest(origin) != document.get("originDigest")
                        or terms["consentMode"] != "AGREED_BOUNDS" or document.get("oneOffRequested")
                        or document.get("supersedesReturn")
                        or not parse_terms({k: v for k, v in terms.items() if k != "consentMode"},
                            consent_mode=terms["consentMode"]).permits(document["after"][0])):
                    raise ValueError("Original bounded consent does not cover this draft return.")
                _bilateral(origin_rows, origin)
                bounds = [item for item in events if item[6] == "ACCEPTED_BY_BOUNDS"]
                submitted = [item for item in events if item[6] == "SUBMITTED"]
                if (len(bounds) != 1 or len(submitted) != 1 or bounds[0][7] is not None
                        or bounds[0][8] != "prior_bilateral_bounds" or bounds[0][12] != "member_exchange_submitted"
                        or submitted[0][10] != bounds[0][10] or submitted[0][7] != events[0][2]
                        or submitted[0][8] != "member_consent"):
                    raise ValueError("Draft bounds acceptance is not the original committed member action.")
                _committed(bounds[0], identity=transfer.request_id, version=bounds[0][5], digest=transfer.proposal_digest)
            else:
                _bilateral(events, document)
            review = next((item for item in events if item[5] == transfer.request_version), None)
            applied = next((item for item in events if item[5] == transfer.request_version+1), None)
            if review is None or applied is None:
                raise ValueError("The exact reviewed and applied request versions are missing.")
            reviewed = _committed(review, identity=transfer.request_id, version=transfer.request_version, digest=transfer.proposal_digest)
            receipt = _committed(applied, identity=transfer.request_id, version=transfer.request_version+1, digest=transfer.proposal_digest)
            published = value if value.command_id == row[7] else decode_publication(row[11])
            reference = {"scheduleId": published.identity.value, "version": published.version}
            parent = json.loads(row[10]) if row[8] == "committed" else {}
            publication_receipt = {**reference, "commandId": published.command_id,
                "documentDigest": hashlib.sha256(encode_publication(published).encode()).hexdigest()}
            if (reviewed.get("status") != "AWAITING_PUBLICATION" or tuple(applied[6:9]) != ("APPLIED", None, "operator_publication")
                    or applied[12] != "member_exchange_action" or row[4] != applied[5] or row[6] != applied[10]
                    or receipt.get("status") != "APPLIED" or receipt.get("publications") != [publication_receipt]
                    or receipt.get("parentPublicationCommand") != row[7] or receipt.get("obligationId") != transfer.obligation_id
                    or row[9] != "publication_"+published.operation or published.operation not in {"published", "republished"}
                    or published.identity != value.identity or published.source != value.source
                    or transfer not in published.draft_returns or row[7] != published.command_id
                    or parent != {**reference, "documentDigest": hashlib.sha256(encode_publication(published).encode()).hexdigest()}):
                raise ValueError("The draft transfer lacks its atomic operator publication receipt.")


def validate_stored_draft_returns(session, publications):
    identities = {item.request_id for value in publications for item in value.draft_returns}
    if not identities:
        return
    origins = {item.obligation_id for value in publications for item in value.draft_returns}
    session.flush()
    drafts = session.execute(text(DRAFT_QUERY+" WHERE r.id IN :ids").bindparams(bindparam("ids", expanding=True)), {"ids": sorted(identities)}).all()
    events = session.execute(text(PROOF_QUERY+" WHERE r.id IN :ids").bindparams(bindparam("ids", expanding=True)), {"ids": sorted(identities|origins)}).all()
    validate_draft_return_proofs(publications, drafts, events)
