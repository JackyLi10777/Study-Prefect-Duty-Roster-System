"""Reviewed synthetic Phase B intake and ID-only projections. No network adapter."""
from dataclasses import replace
from datetime import datetime, timezone
import json
from sqlalchemy import func, select
from roster_core.coordination import SourceBatch, SourceState, apply_batch, project
from roster_core.external_duties import ExternalDuties, conflicts as external_conflicts, interval_payload
from roster_core.occupancy import minute_of_day
from roster_core.occupancy_exception import fact_for
from roster_policy.configurable import row_for_seat
from nicegui_app.persistence.coordination_models import CoordinationSourceRecord, CoordinationEventRecord
from nicegui_app.persistence.models import (TeamRecord, PersonSourceMappingRecord, PersonRecord, PersonMergeRecord,
    OperationCommandRecord, PersonNoticeRecord, TeamMembershipRecord)
from nicegui_app.services.member_authorization import member_business_time, resolve_actor
from nicegui_app.services.member_security import digest
from nicegui_app.services.workflow_types import WorkflowConflictError

OPERATION = "phase_b_synthetic_received"


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def read_state(session, row):
    state = SourceState.decode(json.loads(row.document))
    command = session.get(OperationCommandRecord, row.command_id)
    receipt = json.loads(command.result_json) if command and command.status == "committed" else {}
    if (encoded(state.payload()) != row.document or (state.namespace, state.team_id, state.revision) != (row.namespace, row.team_id, row.revision)
            or row.adapter != "synthetic" or not command or command.operation_type != OPERATION
            or receipt.get("stateDigest") != digest(state.payload()) or receipt.get("namespace") != row.namespace
            or not receipt.get("actorEvidence", {}).get("globalGrantVersion") or receipt.get("adapter") != "synthetic"):
        raise ValueError("Phase B state lacks its exact committed synthetic-source proof.")
    return state


def mappings_for(session, namespaces):
    return session.scalars(select(PersonSourceMappingRecord).where(PersonSourceMappingRecord.namespace.in_(namespaces))
        .order_by(PersonSourceMappingRecord.namespace, PersonSourceMappingRecord.source_key)).all()


def source_fingerprint(states, mappings, revision, timezone_name):
    return digest([[state.payload() for state in states],
                   [[row.namespace, row.source_key, row.person_id, row.version] for row in mappings],
                   revision, timezone_name])


def review_overlap(plan, cell, person, anchor):
    from nicegui_app.services.dated_document import service_display_fields
    hard = external_conflicts(person, cell.key, plan.schedule)
    soft = external_conflicts(person, cell.key, plan.schedule, soft=True)
    if not hard and not soft:
        return None, None
    projection = person.external_duties
    review = {"local": anchor.payload(), "sourceFingerprint": projection.fingerprint,
              **service_display_fields(plan, cell.key),
              "hard": [overlap_row(anchor, item) for item in hard],
              "soft": [overlap_row(anchor, item) for item in soft]}
    return ExternalDuties(projection.fingerprint, hard) if hard else None, review


def overlap_row(anchor, interval):
    return {"assignment": interval_payload(interval),
            "minutes": [max(anchor.start_minute, interval.start_minute), min(anchor.end_minute, interval.end_minute)]}


def project_people(session, people, dates):
    """Known hard facts stay blocking when stale; missing coverage never becomes clearance."""
    rows = session.scalars(select(CoordinationSourceRecord).order_by(CoordinationSourceRecord.namespace)).all()
    if not rows:
        return tuple(people)
    from nicegui_app.services.member_portal import MemberPortal
    revision, policy = MemberPortal._policy(session)
    if not policy.timezone:
        raise WorkflowConflictError("Configure the confirmed coordination timezone before using external duties.")
    states = tuple(read_state(session, row) for row in rows)
    if any(state.coverage.timezone != policy.timezone for state in states):
        raise WorkflowConflictError("External source timezone differs; reconcile it explicitly before scheduling.")
    mappings = mappings_for(session, tuple(row.namespace for row in rows))
    lookup = {(row.namespace, row.source_key): row.person_id for row in mappings}
    fingerprint = source_fingerprint(states, mappings, revision, policy.timezone)
    by_person = {person.id: {"hard": [], "soft": []} for person in people}
    for state in states:
        # Projection's clock only describes freshness; expiration does not remove facts.
        projected = project(state, lookup, now=state.coverage.observed_at, timezone_name=policy.timezone)
        for status in ("hard", "soft"):
            for interval in projected[status]:
                if interval.person_id in by_person and interval.duty_date in dates:
                    by_person[interval.person_id][status].append(interval)
    return tuple(replace(person, external_duties=ExternalDuties(fingerprint,
        *(tuple(sorted(by_person[person.id][status], key=lambda item: item.key)) for status in ("hard", "soft")))) for person in people)


def coordination_revision(session, now):
    """Refresh member views when mappings, source revisions or coverage clocks change."""
    source, mapping = CoordinationSourceRecord, PersonSourceMappingRecord
    rows = session.execute(select(source.namespace, source.revision,
        func.json_extract(source.document, "$.coverage.observedAt"),
        func.json_extract(source.document, "$.coverage.freshUntil")).order_by(source.namespace)).all()
    if not rows:
        return ()
    clock = now.replace(tzinfo=timezone.utc)
    coverage = [(namespace, revision,
                 bool(observed and clock < datetime.fromisoformat(observed)),
                 bool(expires and clock >= datetime.fromisoformat(expires)))
                for namespace, revision, observed, expires in rows]
    mappings = session.execute(select(mapping.namespace, mapping.source_key, mapping.person_id, mapping.version)
        .where(mapping.namespace.in_([row[0] for row in rows]))
        .order_by(mapping.namespace, mapping.source_key)).all()
    return coverage, [tuple(row) for row in mappings]


def own_duty_status(session, person_id, duties, *, now, publications=()):
    """Project status for own seats using publications whose proofs are verified by the caller."""
    if not duties:
        return duties
    from collections import defaultdict
    from datetime import date
    from nicegui_app.services.member_authorization import member_business_time
    clock = member_business_time(session)
    revision, policy = clock.policy_revision, clock.policy
    sources = session.scalars(select(CoordinationSourceRecord).order_by(CoordinationSourceRecord.namespace)).all()
    states = tuple(read_state(session, row) for row in sources)
    mappings = mappings_for(session, [row.namespace for row in sources]) if sources else ()
    lookup = {(row.namespace, row.source_key): row.person_id for row in mappings}
    fingerprint = (source_fingerprint(states, mappings, revision, policy.timezone) if states and policy.timezone
                   and all(state.coverage.timezone == policy.timezone for state in states) else None)
    projections = [project(state, lookup, now=now.replace(tzinfo=timezone.utc),
                   timezone_name=policy.timezone or state.coverage.timezone) for state in states]
    accepted_by_seat = defaultdict(set)
    if fingerprint is not None:
        for publication in publications:
            for grant in publication.plan.assignment_exceptions:
                if (grant.anchor.person_id == person_id and grant.external is not None
                        and grant.external.fingerprint == fingerprint):
                    key = (publication.identity.value, publication.version, grant.anchor.seat.value)
                    accepted_by_seat[key].update(grant.external.hard)
    for duty in duties:
        day = date.fromisoformat(duty["date"])
        start, end = minute_of_day(duty["serviceStart"]), minute_of_day(duty["serviceEnd"])
        matches = {kind: {item for projection in projections for item in projection[kind]
                         if item.person_id == person_id and item.duty_date == day
                         and item.start_minute < end and start < item.end_minute} for kind in ("hard", "soft")}
        accepted = accepted_by_seat.get((duty["scheduleId"], duty["version"], duty["seat"]), set())
        duty["externalHardConflict"] = bool(matches["hard"] - accepted)
        duty["externalHardAccepted"] = bool(matches["hard"] & accepted)
        duty["externalSoftWarning"] = bool(matches["soft"])
        duty["coordinationIncomplete"] = bool(sources) and (not policy.timezone or any(
            item["coverageState"] != "fresh_complete" or item["unmatchedAssignments"]
            or not item["coverage"].start <= day <= item["coverage"].end
            or set(item["coverage"].statuses) != {"hard", "soft"} for item in projections))
    return duties


class PhaseB:
    def __init__(self, portal):
        self.portal, self.workflow = portal, portal._workflow

    def _projection(self, session, state, mappings, *, fingerprint=None):
        _, policy = self.portal._policy(session)
        timezone_name = policy.timezone or state.coverage.timezone
        result = project(state, mappings, now=self.workflow._now().replace(tzinfo=timezone.utc), timezone_name=timezone_name)
        missing = [] if policy.timezone else ["coordination_timezone"]
        conflicts = []
        for publication in self.workflow._current_publications(session):
            if publication.status != "published":
                continue
            for cell in publication.plan.cells:
                if cell.state != "assigned":
                    continue
                row = row_for_seat(publication.plan.schedule, cell.key)
                for status in ("hard", "soft"):
                    for other in result[status]:
                        if (other.person_id == cell.prefect_id and other.duty_date == cell.key.duty_date
                                and other.start_minute < minute_of_day(row.service.end) and minute_of_day(row.service.start) < other.end_minute):
                            anchor = fact_for(publication.plan, publication.identity.value, cell)
                            accepted = status == "hard" and fingerprint is not None and any(
                                grant.anchor == anchor and grant.external is not None
                                and grant.external.fingerprint == fingerprint and other in grant.external.hard
                                for grant in publication.plan.assignment_exceptions)
                            conflicts.append({"scheduleId": publication.identity.value, "version": publication.version,
                                "seat": cell.key.value, "personId": cell.prefect_id, "externalAssignment": other.assignment_id,
                                "status": status, "local": anchor.payload(), "external": overlap_row(anchor, other),
                                "name": cell.prefect_name, "room": row.room,
                                "resolution": ("administrator_exception" if accepted else
                                               "needs_coordination" if status == "hard" else "soft_warning")})
        return {"namespace": state.namespace, "teamId": state.team_id, "revision": state.revision,
            "coverageState": result["coverageState"], "coverage": state.coverage.payload(), "missingConfiguration": missing,
            "hard": [interval_payload(row) for row in result["hard"]], "soft": [interval_payload(row) for row in result["soft"]],
            "unmatchedAssignments": list(result["unmatchedAssignments"]), "conflicts": conflicts,
            "schoolWideClearance": False, "adapter": "synthetic", "realAdapter": "NOT_IMPLEMENTED",
            "nextActor": "system_administrator", "availableActions": ["review_source", "review_identity_mapping", "coordinate_arrangements"]}

    def page(self):
        principal = self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            resolve_actor(session, principal, system_admin=True, require_team=False)
            rows = session.scalars(select(CoordinationSourceRecord).order_by(CoordinationSourceRecord.namespace)).all()
            states = tuple(read_state(session, row) for row in rows)
            bindings = mappings_for(session, [row.namespace for row in rows])
            mappings = {(row.namespace, row.source_key): row.person_id for row in bindings}
            revision, policy = self.portal._policy(session)
            fingerprint = (source_fingerprint(states, bindings, revision, policy.timezone) if policy.timezone
                           and all(state.coverage.timezone == policy.timezone for state in states) else None)
            return {"sources": [self._projection(session, state, mappings, fingerprint=fingerprint) for state in states],
                    "schoolWideClearance": False, "realAdapter": "NOT_IMPLEMENTED"}

    def _review(self, session, principal, raw, bindings):
        actor = resolve_actor(session, principal, system_admin=True, require_team=False)
        batch = SourceBatch.decode(raw)
        if len(batch.namespace) > 120 or batch.team_id == "study_prefects" or session.get(TeamRecord, batch.team_id) is None:
            raise ValueError("Choose a configured external team and a source namespace of at most 120 characters.")
        if not batch.namespace.startswith("synthetic:"):
            raise ValueError("Only explicitly synthetic source namespaces are enabled; no real adapter exists.")
        row = session.get(CoordinationSourceRecord, batch.namespace)
        state = read_state(session, row) if row else SourceState(batch.namespace, batch.team_id)
        updated = apply_batch(state, batch)
        if updated is state:
            raise WorkflowConflictError("This source event is already committed. Use its original command receipt, not another intake command.")
        existing = mappings_for(session, [batch.namespace])
        lookup = {(item.namespace, item.source_key): item.person_id for item in existing}
        if type(bindings) is not list or len(bindings) > 1000:
            raise ValueError("Provide explicit source-key/person-ID bindings.")
        available = {item.person_key for item in updated.assignments}
        current = {item.source_key for item in existing}
        seen, targets = set(), []
        for binding in bindings:
            if type(binding) is not dict or set(binding) != {"sourceKey", "personId"}:
                raise ValueError("A source mapping needs a source key and a person ID, never a name match.")
            key, identity = binding["sourceKey"], binding["personId"]
            if type(key) is not str or key not in available or key in current or key in seen or type(identity) is not str:
                raise ValueError("Map each unmapped source key once. Existing bindings require audited identity correction.")
            person = session.get(PersonRecord, identity)
            merge = session.get(PersonMergeRecord, identity)
            if person is None or merge and merge.active:
                raise ValueError("Choose the explicit current person identity.")
            seen.add(key)
            lookup[batch.namespace, key] = identity
            targets.append([identity, person.version])
        preview = self._projection(session, updated, lookup)
        effect = {**preview, "batchDigest": batch.digest, "previousRevision": state.revision,
            "stateDigest": digest(updated.payload()), "actorEvidence": actor.evidence(), "bindings": bindings,
            "mappingInputs": [[item.source_key, item.person_id, item.version] for item in existing], "peopleInputs": targets,
            "sourceEventId": batch.event_id, "blockers": [], "publicationsUnchanged": True}
        # New external facts may reveal a conflict. Record the fact and notice it;
        # never silently remove a valid local publication to make intake succeed.
        effect["fingerprint"] = digest({key: value for key, value in effect.items() if key != "coverageState"})
        return effect, updated, batch

    def preview(self, batch, *, bindings=None):
        principal = self.portal._guard()
        with self.workflow._session() as session:
            self.workflow._begin_consistent_read(session)
            return self._review(session, principal, batch, [] if bindings is None else bindings)[0]

    def receive(self, batch, *, bindings=None, fingerprint, confirmed, command_id):
        if confirmed is not True:
            raise ValueError("Confirm the synthetic source, mapping and known impacts.")
        principal = self.portal._guard()
        bindings = [] if bindings is None else bindings
        def action(session):
            review, state, parsed = self._review(session, principal, batch, bindings)
            if review["fingerprint"] != fingerprint:
                raise WorkflowConflictError("Source, mappings, authority or published impacts changed. Review again.")
            row = session.get(CoordinationSourceRecord, state.namespace)
            if row is None:
                row = CoordinationSourceRecord(namespace=state.namespace, team_id=state.team_id, adapter="synthetic")
                session.add(row)
            row.revision, row.document, row.command_id = state.revision, encoded(state.payload()), command_id
            session.flush()
            session.add(CoordinationEventRecord(namespace=state.namespace, event_id=parsed.event_id, revision=parsed.revision,
                document=encoded(parsed.payload()), command_id=command_id, received_at=self.workflow._now()))
            for binding in bindings:
                session.add(PersonSourceMappingRecord(namespace=state.namespace, source_key=binding["sourceKey"],
                    person_id=binding["personId"], version=1, command_id=command_id))
            affected = {row[4] for row in review["hard"] + review["soft"]}
            affected.update(item.person_id for item in mappings_for(session, [state.namespace]))
            day = member_business_time(session).membership_date
            affected.update(session.scalars(select(TeamMembershipRecord.person_id).where(
                TeamMembershipRecord.team_id.in_((state.team_id, "study_prefects")), TeamMembershipRecord.active.is_(True),
                TeamMembershipRecord.role_code == "head", TeamMembershipRecord.starts_on <= day, TeamMembershipRecord.ends_before > day)))
            for person in affected:
                session.add(PersonNoticeRecord(event_id=digest([command_id, OPERATION]), person_id=person,
                    command_id=command_id, kind=OPERATION, created_at=self.workflow._now()))
            return {"namespace": state.namespace, "revision": state.revision, "sourceEventId": parsed.event_id,
                "stateDigest": digest(state.payload()), "confirmed": True, "adapter": "synthetic", "realAdapter": "NOT_IMPLEMENTED",
                "conflicts": review["conflicts"], "publicationsUnchanged": True, "schoolWideClearance": False,
                "notificationRecorded": True, "reviewFingerprint": fingerprint}
        return self.portal._command(OPERATION, command_id, {"batch": batch, "bindings": bindings, "fingerprint": fingerprint}, action, system_admin=True)
