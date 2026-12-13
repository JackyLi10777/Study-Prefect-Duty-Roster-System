"""Resolve private, committed bilateral consent for exact publication duties.

Preview grants are not evidence. Readiness, restore, reads and writes all use
this resolver; later terminal request states do not erase historical consent.
"""
import hashlib
import json

from sqlalchemy import bindparam, text
from roster_core.weekday_consent import from_scopes
from .member_exchanges import encoded, receiving_scopes, consent_scopes_for_schedule


PROOF_QUERY = """SELECT r.id,r.schedule_id,r.applicant_id,r.recipient_id,r.document,
 e.version,e.action,e.actor_id,e.actor_basis,e.evidence,e.command_id,
 c.status,c.operation_type,c.result_json FROM member_exchanges r
 JOIN exchange_events e ON e.request_id=r.id
 LEFT JOIN operation_commands c ON c.command_id=e.command_id"""


def proofs_from_rows(rows):
    grouped = {}
    for row in rows:
        grouped.setdefault(row[0], []).append(row)
    proofs = {}
    for identity, events in grouped.items():
        _, schedule, applicant, recipient, raw = events[0][:5]
        proposal = json.loads(raw)
        draft_source = proposal.get("kind") == "DRAFT_RECIPROCAL_RETURN"
        scopes = proposal.get("oneOffRequested", [])
        if not scopes:
            continue
        digest = hashlib.sha256(encoded(proposal).encode()).hexdigest()
        if (type(scopes) is not list or len(scopes) > 2 or applicant == recipient
                or proposal["scheduleId"] != schedule):
            raise ValueError("One-off proof differs from its owning exchange.")
        # A scope must be the other party's exact original duty, now received
        # by the consenting person. No unrelated date/person/time can piggyback.
        _, allowed = receiving_scopes(proposal)
        if any(scope not in allowed for scope in scopes) or len({encoded(item) for item in scopes}) != len(scopes):
            raise ValueError("One-off proof is not the exact exchanged receiving duty.")
        consent_versions = {}
        applications = []
        for row in sorted(events, key=lambda item: item[5]):
            version, action, actor, basis, raw_evidence, command, status, operation, result = row[5:]
            if status != "committed":
                continue
            evidence, receipt = json.loads(raw_evidence), json.loads(result)
            if action in {"SUBMITTED", "ACCEPTED"}:
                party, expected_actor, expected_operation = (("applicant", applicant, "member_exchange_submitted")
                    if action == "SUBMITTED" else ("recipient", recipient, "member_exchange_action"))
                if (actor != expected_actor or basis != "member_consent" or operation != expected_operation
                        or evidence.get("proposalDigest") != digest
                        or evidence.get("oneOffConsent") != [item for item in scopes if item["party"] == party]
                        or receipt.get("id") != identity or receipt.get("version") != version
                        or receipt.get("proposalDigest") != digest or party in consent_versions):
                    raise ValueError("One-off duty requires each member's committed exact consent.")
                consent_versions[party] = version
            if evidence.get("application") == "APPLIED":
                if draft_source:
                    published = evidence.get("publicationVersion")
                    if (operation != "member_exchange_action" or action != "APPLIED" or basis != "operator_publication"
                            or evidence.get("proposalDigest") != digest or type(published) is not int or published < 1
                            or receipt.get("id") != identity or receipt.get("version") != version
                            or receipt.get("status") != "APPLIED" or receipt.get("proposalDigest") != digest
                            or len(receipt.get("publications", [])) != 1
                            or receipt["publications"][0].get("scheduleId") != "ROSTER-"+proposal["draftId"][6:]
                            or receipt["publications"][0].get("version") != published):
                        raise ValueError("Draft one-off duty lacks its exact initial publication receipt.")
                    applications.append((version, published))
                    continue
                if proposal.get("kind") == "REVERSAL":
                    published_rows = evidence.get("publicationVersions")
                    reviewed = {item["scheduleId"]: item["version"] for item in proposal["reviewedPublications"]}
                    if (operation != "member_exchange_action" or evidence.get("proposalDigest") != digest
                            or receipt.get("id") != identity or receipt.get("version") != version
                            or receipt.get("status") != "APPLIED" or receipt.get("proposalDigest") != digest
                            or type(published_rows) is not list or len(published_rows) != len(reviewed)
                            or {item["scheduleId"] for item in published_rows} != set(reviewed)
                            or published_rows != receipt.get("publications")
                            or any(type(item["version"]) is not int or item["version"] <= reviewed[item["scheduleId"]] for item in published_rows)):
                        raise ValueError("Restoration one-off duty lacks its exact multi-publication receipt.")
                    applications.append((version, published_rows))
                    continue
                published = evidence.get("publicationVersion")
                if (operation != "member_exchange_action" or evidence.get("proposalDigest") != digest
                        or type(published) is not int or published <= proposal["publicationVersion"]
                        or receipt.get("id") != identity or receipt.get("version") != version
                        or receipt.get("status") != "APPLIED" or receipt.get("proposalDigest") != digest
                        or len(receipt.get("publications", [])) != 1
                        or receipt["publications"][0].get("scheduleId") != schedule
                        or receipt["publications"][0].get("version") != published):
                    raise ValueError("One-off duty lacks its committed publication receipt.")
                applications.append((version, published))
        if not applications:
            continue
        if (len(applications) != 1 or set(consent_versions) != {"applicant", "recipient"}
                or not consent_versions["applicant"] < consent_versions["recipient"] <= applications[0][0]):
            raise ValueError("One-off application must follow both independently recorded consents.")
        if draft_source:
            proofs[identity] = from_scopes(scopes, schedule_id="ROSTER-"+proposal["draftId"][6:],
                source_version=proposal["draftVersion"], request_id=identity, proposal_digest=digest,
                source_kind="draft", source_digest=proposal["draftDigest"])
        elif proposal.get("kind") == "REVERSAL":
            proofs[identity] = tuple(grant for item in applications[0][1] for grant in from_scopes(
                consent_scopes_for_schedule(proposal, item["scheduleId"]), schedule_id=item["scheduleId"],
                source_version=item["version"]-1, request_id=identity, proposal_digest=digest))
        else:
            proofs[identity] = from_scopes(scopes, schedule_id=schedule, source_version=applications[0][1]-1,
                request_id=identity, proposal_digest=digest)
    return proofs


def validate_consent_proofs(publications, proofs):
    for publication in publications:
        for entry in getattr(publication.plan, "weekday_consents", ()):
            if entry not in proofs.get(entry.request_id, ()):
                raise ValueError("Publication weekday exception has no matching bilateral consent evidence.")


def validate_stored_weekday_consents(session, publications):
    identities = {item.request_id for value in publications for item in getattr(value.plan, "weekday_consents", ())}
    if not identities:
        return
    # Pending ORM event/parent receipt writes must be visible to this SQL read;
    # flush is not commit, and failure still rolls back the whole application.
    session.flush()
    query = text(PROOF_QUERY + " WHERE r.id IN :ids").bindparams(bindparam("ids", expanding=True))
    validate_consent_proofs(publications, proofs_from_rows(session.execute(query, {"ids": sorted(identities)})))
