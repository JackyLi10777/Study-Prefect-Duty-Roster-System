"""Questionnaire application inside the existing Member command transaction.

These helpers do not authorize a caller, claim a command, commit, or back up.
The collection service owns those boundaries. A Head may recheck the exact
latest pending answer after its actual conflicts have been resolved elsewhere;
this module never invents a Head reduction/retention decision.
"""
from datetime import date
import hashlib
import json

from sqlalchemy import delete, select, func

from roster_core.command_identity import operation_fingerprint
from roster_core.publication import PublicationId
from roster_core.questionnaire_availability import (
    DAYS, automatic_eligible, decide_application, ordered_days, scheduling_state,
)
from nicegui_app.persistence.availability_collections import canonical
from nicegui_app.persistence.member_exchanges import mark_recheck_people
from nicegui_app.persistence.member_retention import current_retentions
from nicegui_app.persistence.models import (
    AvailabilityApplicationRecord as Application,
    AvailabilityChangeRecord, AvailabilityCollectionCurrentRecord as Collection,
    AvailabilityReductionRecord, AvailabilityResponseCurrentRecord as ResponseCurrent,
    AvailabilityResponseRevisionRecord as Response, OperationCommandRecord,
    PersonMergeRecord, PersonRecord, PersonCorrectionRecord, PrefectAvailabilityRecord,
    PublicationCurrentRecord, PublicationOccupancyRecord, TeamMembershipRecord,
)
from nicegui_app.services.effective_availability import append_changes, change_statement, membership_change
from nicegui_app.services.member_authorization import member_business_time
from nicegui_app.services.operation_context import current_operation_actor
from nicegui_app.services.workflow_types import WorkflowConflictError


RESOLUTION_OPERATION = 'availability_response_application_resolved'


def _erased_response(session,response):
    if response is None or getattr(response,'content_state','retained')=='retained':
        return False
    from nicegui_app.persistence.data_lifecycle import response_proof
    value = {column.name:getattr(response,column.name) for column in response.__table__.columns}
    response_proof(session.connection().connection.driver_connection,value)
    return True


def managed_collection(session, membership):
    """A school-year collection owns that exact membership's recurring input."""
    if isinstance(membership, str):
        membership = session.get(TeamMembershipRecord, membership)
    if membership is None:
        raise WorkflowConflictError('The selected school-year membership is unavailable.')
    return session.scalar(select(Collection).where(Collection.team_id == membership.team_id,
        Collection.year_start == membership.year_start))


def _baseline(session, membership_id):
    return ordered_days(session.scalars(select(PrefectAvailabilityRecord.day).where(
        PrefectAvailabilityRecord.membership_id == membership_id)).all())


def reject_recurring_write(session, membership_id, desired=None):
    """Permit unrelated profile edits, never a competing recurring writer."""
    if managed_collection(session, membership_id) is not None:
        if desired is None or ordered_days(desired) != _baseline(session, membership_id):
            raise WorkflowConflictError('Recurring availability is managed by the school-year questionnaire. '
                'Submit or correct its response; dated exceptions keep their existing workflow.')


def _application(session, response):
    rows = session.scalars(select(Application).where(Application.collection_id == response.collection_id,
        Application.person_id == response.person_id, Application.response_revision == response.revision)).all()
    if not rows:
        return None
    initial = [row for row in rows if row.resolution_of is None]
    if len(initial) != 1 or initial[0].command_id != response.command_id:
        raise ValueError('Questionnaire application has no unique original submission.')
    resolutions = [row for row in rows if row.resolution_of is not None]
    if (len(resolutions) > 1 or any(row.resolution_of != initial[0].command_id or row.status != 'applied'
            for row in resolutions) or resolutions and initial[0].status != 'pending'):
        raise ValueError('Questionnaire application resolution provenance is inconsistent.')
    return resolutions[0] if resolutions else initial[0]


def _recurring_receipt_days(session, command, membership):
    """Check the writer's stored projection, without inventing a receipt shape."""
    from nicegui_app.services.workflow_parts.persistence import PersistenceWorkflowMixin
    receipt = PersistenceWorkflowMixin._decode_operation_receipt(command.result_json)
    operation = command.operation_type
    if operation in {'prefect_created', 'prefect_updated', 'prefects_imported', 'prefects_batch_patched'}:
        candidates = (receipt.get('updated') if operation == 'prefects_batch_patched' else
            receipt.get('prefects') if operation == 'prefects_imported' else [receipt])
        if type(candidates) is not list or any(type(row) is not dict for row in candidates):
            raise ValueError('Recurring directory receipt is malformed.')
        matches = [row for row in candidates if row.get('id') == membership.person_id
                   and row.get('membershipId') == membership.membership_id]
        if len(matches) != 1:
            raise ValueError('Recurring receipt differs from its person/membership.')
        return ordered_days(matches[0]['availableDays'])
    if operation == 'study_registration_imported':
        # Earlier imports seeded five negative facts for each new membership.
        # They can explain a negative bit, never an available day or a response.
        collection = managed_collection(session, membership)
        if (collection is None or receipt.get('collectionId') != collection.collection_id
                or receipt.get('yearStart') != membership.year_start):
            raise ValueError('Initial availability belongs to a different school list.')
        return ()
    if operation == 'membership_enrolled':
        record = session.get(PersonCorrectionRecord, command.command_id)
        if record is None or record.person_id != membership.person_id or record.action != 'membership_enrolled':
            raise ValueError('Enrolment availability has no frozen review.')
        frozen = PersistenceWorkflowMixin._decode_operation_receipt(record.evidence)
        review = frozen['preview']
        from nicegui_app.services.member_security import digest
        from nicegui_app.persistence.models import AuditEventRecord
        audits = session.scalars(select(AuditEventRecord).where(AuditEventRecord.command_id == command.command_id,
            AuditEventRecord.event_type == operation)).all()
        payload = {'personId': review['personId'], 'expectedVersion': review['personVersion'], 'values': review['values'],
            'fingerprint': review['fingerprint'], 'confirmed': True, 'reason': frozen['reason'],
            'actor': audits[0].actor_subject if len(audits) == 1 else None}
        if (len(audits) != 1 or audits[0].actor_mode != 'member'
                or digest({key:value for key,value in review.items() if key != 'fingerprint'}) != review['fingerprint']
                or operation_fingerprint(operation, payload) != command.request_fingerprint
                or review['personId'] != membership.person_id or frozen['membershipId'] != membership.membership_id
                or receipt.get('personId') != membership.person_id or receipt.get('membershipId') != membership.membership_id
                or receipt.get('yearStart') != membership.year_start or receipt.get('status') != 'enrolled'):
            raise ValueError('Enrolment availability proof is inconsistent.')
        # Old explicit reviews predate carry-forward but still freeze their days.
        return ordered_days(review.get('effectiveAvailableDays', review['values']['availableDays']))
    if operation in {'availability_response_submitted', RESOLUTION_OPERATION}:
        application = session.get(Application, command.command_id)
        if (application is None or application.status != 'applied' or application.person_id != membership.person_id
                or application.membership_id != membership.membership_id
                or receipt.get('application') != application_receipt(application)):
            raise ValueError('Recurring questionnaire application proof is inconsistent.')
        return ordered_days(json.loads(application.after_days))
    if operation == 'member_availability_submitted':
        if (receipt.get('actorEvidence', {}).get('personId') != membership.person_id
                or receipt.get('actorEvidence', {}).get('membershipId') != membership.membership_id):
            raise ValueError('Recurring Member receipt has a different person.')
        return ordered_days(receipt['effectiveDays'])
    if operation == 'head_availability_maintained':
        if receipt.get('personId') != membership.person_id:
            raise ValueError('Recurring Head receipt has a different person.')
        return ordered_days(receipt['effectiveDays'])
    if operation == 'availability_reduction_decided':
        request = session.get(AvailabilityReductionRecord, receipt.get('requestId'))
        if (request is None or request.prefect_id != membership.person_id or request.status != 'approved'
                or request.decision_command_id != command.command_id
                or json.loads(request.intent).get('membershipId') != membership.membership_id):
            raise ValueError('Recurring reduction has no matching approval.')
        return ordered_days(receipt['effectiveDays'])
    return None  # Other writers need their own proven association, never a name/email guess.


def confirmed_recurring(session, membership):
    """Read effective recurring facts only, never dated leave or pending intent.

    Membership enrolment freezes this projection in its existing correction
    evidence. Stable person/team/membership keys, not names or accounts, own it.
    """
    days = _baseline(session, membership.membership_id)
    facts = session.scalars(select(AvailabilityChangeRecord).where(
        AvailabilityChangeRecord.membership_id == membership.membership_id,
        AvailabilityChangeRecord.person_id == membership.person_id,
        AvailabilityChangeRecord.team_id == membership.team_id,
        AvailabilityChangeRecord.rule_profile == 'weekly',
        AvailabilityChangeRecord.start_date.is_(None),
        AvailabilityChangeRecord.end_date.is_(None)).order_by(AvailabilityChangeRecord.sequence)).all()
    latest = {row.weekday: row for row in facts}
    if any(weekday not in range(len(DAYS)) for weekday in latest):
        raise ValueError('Recurring availability has an invalid weekday.')
    if not days:
        if any(row.allowed for row in latest.values()):
            raise ValueError('Empty recurring availability contradicts committed facts.')
        collection = managed_collection(session, membership)
        pointer = session.get(ResponseCurrent, (collection.collection_id, membership.person_id)) if collection else None
        response = session.get(Response, (collection.collection_id, membership.person_id, pointer.revision)) if pointer else None
        applied = _application(session, response) if response else None
        erased = _erased_response(session,response)
        if (response is not None and response.membership_id == membership.membership_id
                and applied is not None and applied.status == 'applied'
                and ((not erased and response.answer_kind == 'none_available')
                    or erased and json.loads(applied.after_days)==[])):
            command_ids = {applied.command_id}
        else:
            enrolment = session.scalar(select(PersonCorrectionRecord).where(
                PersonCorrectionRecord.person_id == membership.person_id,
                PersonCorrectionRecord.action == 'membership_enrolled',
                func.json_extract(PersonCorrectionRecord.evidence, '$.membershipId') == membership.membership_id))
            if enrolment is None:
                return None
            frozen = json.loads(enrolment.evidence)['preview'].get('recurringAvailabilitySource')
            if frozen is None:
                return None  # An empty initial profile is not a confirmed no-days answer.
            if (frozen['personId'] != membership.person_id or frozen['teamId'] != membership.team_id
                    or frozen['yearStart'] >= membership.year_start or frozen['kind'] != 'none_available'
                    or frozen['days'] != []):
                raise ValueError('Carried no-days provenance is inconsistent.')
            command_ids = {enrolment.command_id}
    else:
        if any(row.allowed != (DAYS[weekday] in days) for weekday, row in latest.items()):
            raise ValueError('Recurring availability does not reconcile with committed facts.')
        if any(DAYS.index(day) not in latest for day in days):
            # Historic seed profiles may have bits but no committed input proof.
            # Do not break unrelated reads or silently approve their carry-forward.
            collection = managed_collection(session, membership)
            pointer = session.get(ResponseCurrent, (collection.collection_id, membership.person_id)) if collection else None
            response = session.get(Response, (collection.collection_id, membership.person_id, pointer.revision)) if pointer else None
            _erased_response(session,response)
            applied = _application(session, response) if response else None
            if applied is None or applied.status != 'applied' or ordered_days(json.loads(applied.after_days)) != days:
                return None
            command_ids = {applied.command_id}
        else:
            command_ids = {row.command_id for row in latest.values()}
    commands = []
    for identity in sorted(command_ids):
        command = session.get(OperationCommandRecord, identity)
        if command is None or command.status != 'committed' or command.completed_at is None:
            raise ValueError('Recurring availability requires committed command evidence.')
        confirmed = _recurring_receipt_days(session, command, membership)
        if confirmed is None:
            return None
        if (not days and confirmed or any(row.allowed != (DAYS[weekday] in confirmed)
                for weekday, row in latest.items() if row.command_id == identity)):
            raise ValueError('Recurring facts differ from their stored receipt.')
        commands.append({'commandId': identity, 'operation': command.operation_type,
            'requestFingerprint': command.request_fingerprint,
            'receiptSha256': hashlib.sha256(command.result_json.encode('utf8')).hexdigest()})
    return {'personId': membership.person_id, 'teamId': membership.team_id,
        'membershipId': membership.membership_id, 'membershipVersion': membership.membership_version,
        'yearStart': membership.year_start, 'days': list(days),
        'kind': 'weekdays' if days else 'none_available', 'commands': commands,
        'facts': [{'sequence': row.sequence, 'weekday': row.weekday, 'allowed': bool(row.allowed),
                   'commandId': row.command_id} for _, row in sorted(latest.items())]}


def scheduling_status(session, membership):
    if isinstance(membership, str):
        membership = session.get(TeamMembershipRecord, membership)
    return _scheduling_status(session, membership, managed_collection(session, membership))


def scheduling_statuses(session, memberships):
    """Resolve a collection once per team and school year in this read."""
    collections = {}
    statuses = {}
    for member in memberships:
        key = (member.team_id, member.year_start)
        if key not in collections:
            collections[key] = managed_collection(session, member)
        statuses[member.membership_id] = _scheduling_status(session, member, collections[key])
    return statuses


def _scheduling_status(session, membership, collection):
    pointer = session.get(ResponseCurrent, (collection.collection_id, membership.person_id)) if collection else None
    response = session.get(Response, (collection.collection_id, membership.person_id, pointer.revision)) if pointer else None
    application = _application(session, response) if response else None
    erased = _erased_response(session,response)
    if response is not None and response.membership_id != membership.membership_id:
        raise ValueError('Questionnaire response differs from its school-year membership.')
    state = scheduling_state(managed=collection is not None, responded=response is not None,
        application_status=application.status if application else None,
        positive=(bool(json.loads(application.after_days)) if erased and application is not None and application.status=='applied'
            else response is not None and not erased and response.answer_kind == 'weekdays'))
    recurring = confirmed_recurring(session, membership) if state in {'awaiting_response', 'application_pending'} else None
    return {'managed': collection is not None, 'state': state,
        'automaticEligible': automatic_eligible(state, confirmed_recurring=bool(recurring and recurring['days'])),
        **({'recurringSource': recurring} if recurring else {}),
        'collectionId': collection.collection_id if collection else None,
        'responseRevision': response.revision if response else None,
        'answerKind': 'erased' if erased else response.answer_kind if response else None,
        **({'contentDisposition':'LOGICALLY_ERASED'} if erased else {}),
        'applicationCommandId': application.command_id if application else None}


def _latest_response(session, collection_id, person_id):
    collection = session.get(Collection, collection_id)
    pointer = session.get(ResponseCurrent, (collection_id, person_id))
    response = session.get(Response, (collection_id, person_id, pointer.revision)) if pointer else None
    if _erased_response(session,response):
        raise WorkflowConflictError('The original questionnaire content was disposed; retained effective availability has a separate owner.')
    member = session.get(TeamMembershipRecord, response.membership_id) if response else None
    person = session.get(PersonRecord, person_id)
    merged = session.get(PersonMergeRecord, person_id)
    if (collection is None or response is None or member is None or person is None
            or merged is not None and merged.active or not member.active
            or member.person_id != person_id or member.team_id != collection.team_id
            or member.year_start != collection.year_start
            or not date(collection.year_start, 9, 1) <= member.starts_on < member.ends_before <= date(collection.year_start + 1, 9, 1)):
        raise WorkflowConflictError('The current response needs an active, unchanged school-year appointment.')
    return collection, response, member, person


def _desired(response):
    if getattr(response,'content_state','retained')!='retained':
        raise ValueError('Erased questionnaire codec fields are not an answer.')
    days = tuple(day for index, day in enumerate(DAYS) if response.weekday_mask & (1 << index))
    if (response.answer_kind not in {'weekdays', 'none_available'}
            or not 0 <= response.weekday_mask <= 31
            or (response.answer_kind == 'weekdays') != bool(days)):
        raise ValueError('Invalid stored questionnaire weekday evidence.')
    return days


def _pending_reductions(session, member):
    pending = []
    for row in session.scalars(select(AvailabilityReductionRecord).where(
            AvailabilityReductionRecord.prefect_id == member.person_id,
            AvailabilityReductionRecord.status == 'pending').order_by(AvailabilityReductionRecord.id)):
        intent = json.loads(row.intent)
        scope = intent.get('scope')
        if scope:
            intersects = date.fromisoformat(scope['start']) < member.ends_before and date.fromisoformat(scope['end']) >= member.starts_on
        else:
            # Old unscoped evidence has no reliable alternate membership owner;
            # keep it visible for an actual withdrawal/rejection, never assume it away.
            intersects = intent.get('membershipId', member.membership_id) == member.membership_id
        if intersects:
            pending.append({'kind': 'pending_reduction', 'requestId': row.id,
                'requestVersion': row.version, 'scope': scope})
    return pending


def _published_days(member, desired, facts, rows):
    # The proposed answer replaces the recurring baseline. Dated decisions,
    # individual restrictions and school activities keep their separate scopes.
    from roster_core.effective_availability import resolve_availability
    baseline = {member.person_id: tuple(DAYS.index(day) for day in desired)}
    result = {}
    for mode in {row.mode for row in rows}:
        dates = {row.duty_date for row in rows if row.mode == mode}
        changes = []
        for fact, restriction, activity in facts:
            if fact.rule_profile == mode and fact.start_date is not None:
                change = membership_change(member, fact, restriction, activity)
                if change is not None:
                    changes.append(change)
        resolution = resolve_availability(team_id=member.team_id, rule_profile=mode,
                                          baselines=baseline, dates=dates, changes=changes)
        result.update({(mode, item.duty_date): item for item in resolution.decisions})
    return result


def _impact(session, workflow, collection, response, member, person):
    desired, before = _desired(response), _baseline(session, member.membership_id)
    facts = session.execute(change_statement().where(
        AvailabilityChangeRecord.membership_id == member.membership_id,
        AvailabilityChangeRecord.person_id == member.person_id,
        AvailabilityChangeRecord.team_id == member.team_id).order_by(AvailabilityChangeRecord.sequence)).all()
    conflicts = []
    if member.role_code == 'assistant_head' and member.fixed_general_duty != 'NONE' and member.fixed_general_duty not in desired:
        conflicts.append({'kind': 'fixed_assist_day', 'weekday': member.fixed_general_duty})
    conflicts.extend(_pending_reductions(session, member))
    published = []
    retentions = {}
    display_sources = {}
    rows = session.scalars(select(PublicationOccupancyRecord).join(PublicationCurrentRecord,
        (PublicationCurrentRecord.schedule_id == PublicationOccupancyRecord.schedule_id)
        & (PublicationCurrentRecord.version == PublicationOccupancyRecord.version)).where(
            PublicationOccupancyRecord.person_id == member.person_id,
            PublicationOccupancyRecord.team_id == member.team_id,
            PublicationOccupancyRecord.duty_date >= member.starts_on,
            PublicationOccupancyRecord.duty_date < member.ends_before).order_by(
                PublicationOccupancyRecord.schedule_id, PublicationOccupancyRecord.duty_date,
                PublicationOccupancyRecord.business, PublicationOccupancyRecord.seat_index)).all()
    proposed = _published_days(member, desired, facts, rows)
    for row in rows:
        day = proposed[row.mode, row.duty_date]
        allowed = bool(desired) and day.allowed and not any(
            rule.overlaps(row.business, row.start_minute, row.end_minute) for rule in day.restrictions)
        item = {'scheduleId': row.schedule_id, 'version': row.version, 'date': row.duty_date.isoformat(),
            'post': row.business, 'seatIndex': row.seat_index, 'ruleProfile': row.mode,
            'datedSequence': day.sequence or None, 'retentionDecisionId': None}
        from roster_policy.configurable import CustomBusinessId, parse_business_id, SeatKey
        from nicegui_app.services.dated_document import service_display_fields
        business = parse_business_id(row.business)
        if isinstance(business, CustomBusinessId):
            source_key = (row.schedule_id, row.version)
            if source_key not in display_sources:
                display_sources[source_key] = workflow._read_publication(session, PublicationId(row.schedule_id), row.version)
            item.update(service_display_fields(display_sources[source_key].plan,
                SeatKey(row.duty_date, business, row.seat_index)))
        if not allowed and desired:
            key = (row.schedule_id, row.version)
            if key not in retentions:
                publication = workflow._read_publication(session, PublicationId(row.schedule_id), row.version)
                retentions[key] = current_retentions(session, publication)
            retained = next((proof for proof in retentions[key] if proof.person_id == member.person_id
                and proof.seat.duty_date == row.duty_date and proof.seat.business.value == row.business
                and proof.seat.seat_index == row.seat_index), None)
            if retained is not None:
                allowed = True
                item['retentionDecisionId'] = retained.decision_id
        published.append(item)
        if not allowed:
            conflicts.append({'kind': 'published_assignment', **item})
    previous = session.get(Response, (response.collection_id, response.person_id, response.revision - 1)) if response.revision > 1 else None
    previous_application = _application(session, previous) if previous else None
    editorial_only = bool(desired) and desired == before and previous is not None and _desired(previous) == desired and previous_application is not None and previous_application.status == 'applied'
    if editorial_only:
        # Explanation/first-year edits do not reapply a baseline or supersede an
        # independent in-flight reduction. Existing input owners remain intact.
        conflicts = []
    evidence = {'collectionId': collection.collection_id, 'collectionVersion': collection.current_version,
        'personId': person.id, 'personVersion': person.version, 'responseRevision': response.revision,
        'responseCommandId': response.command_id, 'membershipId': member.membership_id,
        'membershipVersion': member.membership_version, 'desiredDays': list(desired), 'currentDays': list(before),
        'fixedAssistDay': member.fixed_general_duty, 'editorialOnly': editorial_only,
        'conflicts': conflicts, 'published': published,
        'availabilityFacts': [[row.sequence, row.rule_profile, row.weekday, bool(row.allowed),
            row.start_date.isoformat() if row.start_date else None, row.end_date.isoformat() if row.end_date else None,
            row.command_id, row.request_id] for row, _, _ in facts]}
    return evidence


def application_receipt(row):
    return {'commandId': row.command_id, 'collectionId': row.collection_id, 'personId': row.person_id,
        'responseRevision': row.response_revision, 'membershipId': row.membership_id, 'status': row.status,
        'beforeDays': json.loads(row.before_days), 'afterDays': json.loads(row.after_days),
        'ledgerSequences': json.loads(row.ledger_sequences), 'conflicts': json.loads(row.conflicts),
        'membershipVersionBefore': row.membership_version_before, 'membershipVersionAfter': row.membership_version_after,
        'resolutionOf': row.resolution_of}


application_output = application_receipt
latest_application = _application


def _claimed(session, command_id, operation, *, actor_subject, intent_evidence):
    actor = current_operation_actor()
    command = session.get(OperationCommandRecord, command_id)
    if (actor is None or actor.command_id != command_id or command is None
            or command.status != 'pending' or command.operation_type != operation):
        raise RuntimeError('Questionnaire application requires the current claimed Member command.')
    payload = json.loads(intent_evidence)
    if (type(payload) is not dict or canonical(payload) != intent_evidence or 'actor' in payload
            or actor.subject != actor_subject
            or command.request_fingerprint != operation_fingerprint(operation, {**payload, 'actor': actor_subject})):
        raise WorkflowConflictError('Questionnaire application intent differs from its claimed command.')
    if session.get(Application, command_id) is not None:
        raise WorkflowConflictError('This command already has application evidence; use its original receipt.')


def apply_response(session, workflow, response, *, command_id, now, actor_subject, actor_account_id,
                   intent_evidence, resolution_of=None):
    """Store one entire answer's application, without opening another owner."""
    session.flush()
    collection, latest, member, person = _latest_response(session, response.collection_id, response.person_id)
    if latest.revision != response.revision or not response.application_required:
        raise WorkflowConflictError('Only the exact current application-enabled response may be applied.')
    _claimed(session, command_id, RESOLUTION_OPERATION if resolution_of else 'availability_response_submitted',
        actor_subject=actor_subject, intent_evidence=intent_evidence)
    existing = _application(session, response)
    if resolution_of is None:
        if (command_id != response.command_id or existing is not None or actor_subject != response.actor_subject
                or actor_account_id != response.actor_account_id or intent_evidence != response.intent_evidence):
            raise WorkflowConflictError('Initial application belongs only to its original submission command.')
    elif existing is None or existing.status != 'pending' or existing.command_id != resolution_of:
        raise WorkflowConflictError('The pending application changed; review the current response.')
    evidence = _impact(session, workflow, collection, response, member, person)
    if resolution_of is not None and evidence['conflicts']:
        raise WorkflowConflictError('Resolve the actual fixed-duty, published-duty or pending-request conflicts before applying.')
    decision = decide_application(evidence['currentDays'], evidence['desiredDays'], conflicts=bool(evidence['conflicts']))
    before_version = member.membership_version
    sequences = []
    if decision.changed_days:
        for allowed in (False, True):
            weekdays = [DAYS.index(day) for day in decision.changed_days if (day in decision.effective_days) == allowed]
            if weekdays:
                sequences.extend(append_changes(session, member.person_id, weekdays, allowed, now=now,
                    command_id=command_id, membership_id=member.membership_id))
        session.execute(delete(PrefectAvailabilityRecord).where(PrefectAvailabilityRecord.membership_id == member.membership_id))
        session.add_all(PrefectAvailabilityRecord(prefect_id=member.person_id, membership_id=member.membership_id, day=day)
            for day in decision.effective_days)
        member.membership_version += 1
    row = Application(command_id=command_id, collection_id=response.collection_id, person_id=response.person_id,
        response_revision=response.revision, membership_id=member.membership_id, status=decision.status,
        before_days=canonical(evidence['currentDays']), after_days=canonical(list(decision.effective_days)),
        ledger_sequences=canonical(sequences), conflicts=canonical(evidence['conflicts']),
        actor_subject=actor_subject, actor_account_id=actor_account_id, intent_evidence=intent_evidence,
        membership_version_before=before_version, membership_version_after=member.membership_version,
        created_at=now, resolution_of=resolution_of)
    session.add(row)
    if not evidence['editorialOnly']:
        # Eligibility may change even when the recurring weekday bits do not.
        # Existing D22 review owns any later invalidation; never revive a request.
        mark_recheck_people(session, (member.person_id,))
    session.flush()
    return application_receipt(row)


def resolution_preview(session, workflow, collection_id, person_id):
    """The collection service must perform its ordinary Head authority check."""
    collection, response, member, person = _latest_response(session, collection_id, person_id)
    if member_business_time(session).membership_date >= member.ends_before:
        raise WorkflowConflictError('This appointment has ended. Its response is read-only.')
    application = _application(session, response)
    if application is None or application.status != 'pending':
        raise WorkflowConflictError('There is no current pending questionnaire application to resolve.')
    evidence = _impact(session, workflow, collection, response, member, person)
    evidence.update(applicationCommandId=application.command_id, canApply=not evidence['conflicts'])
    return {**evidence, 'fingerprint': hashlib.sha256(canonical(evidence).encode('utf-8')).hexdigest()}


def resolve_pending(session, workflow, collection_id, person_id, *, expected_response_revision,
                    expected_membership_version, preview_fingerprint, command_id, now,
                    actor_subject, actor_account_id, intent_evidence):
    """Recheck and apply; no response edit, fabricated approval or publication write."""
    if type(expected_response_revision) is not int or type(expected_membership_version) is not int:
        raise ValueError('Explicit integer response and membership versions are required.')
    if intent_evidence != canonical({'collectionId': collection_id, 'personId': person_id,
            'expectedResponseRevision': expected_response_revision,
            'expectedMembershipVersion': expected_membership_version, 'previewFingerprint': preview_fingerprint}):
        raise WorkflowConflictError('The Head resolution intent differs from the reviewed response.')
    review = resolution_preview(session, workflow, collection_id, person_id)
    if (review['responseRevision'] != expected_response_revision or review['membershipVersion'] != expected_membership_version
            or review['fingerprint'] != preview_fingerprint or not review['canApply']):
        raise WorkflowConflictError('The questionnaire application preview changed or is still blocked. Review it again.')
    response = session.get(Response, (collection_id, person_id, expected_response_revision))
    return apply_response(session, workflow, response, command_id=command_id, now=now,
        resolution_of=review['applicationCommandId'], actor_subject=actor_subject,
        actor_account_id=actor_account_id, intent_evidence=intent_evidence)
