"""Read-only two-seat proposals, validated by the same rules as a real correction."""
from nicegui_app.services.ordinary_history import ordinary_history_arguments
from roster_policy.configurable import parse_business_id
from dataclasses import dataclass

from roster_core.dated_draft import DraftCell
from roster_core.publication import PublicationError, correct_publication
from roster_policy.configurable import SeatKey, row_for_seat

HEAD_REGISTRATION_BASIS = 'head_recorded_offline_agreement'
HEAD_REGISTRATION_REASON = 'Head registration of an offline-reported agreement'


class RegistrationClosed(PublicationError):
    """An affected duty has started since the roster was opened."""


def registration_seat(value):
    from datetime import date
    from roster_policy.configurable import BusinessId
    if type(value) is not str:
        raise PublicationError('Select an actual dated duty.')
    parts = value.split(':')
    if len(parts) != 3:
        raise PublicationError('Select an actual dated duty.')
    key = SeatKey(date.fromisoformat(parts[0]), parse_business_id(parts[1]), int(parts[2]))
    if key.value != value:
        raise PublicationError('Use the exact dated duty identity.')
    return key


def registration_digest(value):
    import hashlib, json
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode('utf8')).hexdigest()


def captured_registration(value, actor):
    import json
    fields = {'identity','version','kind','source','target','replacement','actor','basis','before','after','fingerprint'}
    if type(value) is not dict or set(value) != fields:
        raise PublicationError('Use the reviewed registration.')
    value = json.loads(json.dumps(value, allow_nan=False))
    if (value['basis'] != HEAD_REGISTRATION_BASIS or value['actor'] != actor
            or type(value['version']) is not int or value['version'] < 1
            or value['kind'] not in ('coverage','swap')):
        raise PublicationError('The captured registration differs from its actor or intent.')
    from roster_core.publication import PublicationId
    PublicationId(value['identity']); registration_seat(value['source'])
    if value['kind'] == 'coverage':
        if value['target'] is not None or type(value['replacement']) is not str or not value['replacement']:
            raise PublicationError('Select a replacement person.')
    else:
        registration_seat(value['target'])
        if value['replacement'] is not None:
            raise PublicationError('A swap must identify its second duty, not a replacement.')
    keys=[value['source']] + ([value['target']] if value['kind']=='swap' else [])
    for field in ('before','after'):
        rows=value[field]
        if (type(rows) is not list or len(rows)!=len(keys) or any(type(row) is not list or len(row)!=2
                or row[0]!=key or type(row[1]) is not str or not row[1] or len(row[1])>160
                for row,key in zip(rows,keys))):
            raise PublicationError('The captured assignment identities are incomplete.')
    if registration_digest({k:v for k,v in value.items() if k!='fingerprint'}) != value['fingerprint']:
        raise PublicationError('Registration review is incomplete or changed.')
    return value


def head_registration_deadline(workflow, session, captured):
    from datetime import datetime, time, timezone
    from zoneinfo import ZoneInfo
    from nicegui_app.services.member_authorization import collaboration_policy
    from roster_core.publication import PublicationId
    _, policy = collaboration_policy(session)
    if policy.timezone != 'Asia/Hong_Kong':
        raise PublicationError('Configure the school business timezone as Asia/Hong_Kong before registration.')
    # Reconstruct dates/start times from the immutable server-owned publication,
    # never from client time or a caller-supplied cutoff.
    original = workflow._read_publication(session, PublicationId(captured['identity']), captured['version'])
    cells = {c.key:c for c in original.plan.cells}
    keys = [registration_seat(captured['source'])]
    if captured['kind']=='swap': keys.append(registration_seat(captured['target']))
    starts=[]
    for key in keys:
        if key not in cells or cells[key].state!='assigned':
            raise PublicationError('Select an occupied duty from this publication.')
        row = row_for_seat(original.plan.schedule, key)
        starts.append(datetime.combine(key.duty_date,time.fromisoformat(row.service.start),tzinfo=ZoneInfo(policy.timezone)))
    return min(starts).astimezone(timezone.utc).replace(tzinfo=None)


def require_head_registration_before_start(workflow, deadline):
    """Clock-only final check against the server-captured immutable UTC start."""
    now=workflow._now()
    if now.tzinfo is not None:
        raise PublicationError('The workflow UTC clock is inconsistent.')
    if now >= deadline:
        raise RegistrationClosed('New Head registration must commit before the earliest affected duty starts.')


def require_head_registration_deadline(workflow, session, captured):
    require_head_registration_before_start(workflow, head_registration_deadline(workflow, session, captured))


def registration_swap_choices(current, source, review, started):
    """Check both recipients against live dates. A same-day swap frees both original duties."""
    from roster_core.assist_seats import plan_policy, plan_rotation, seat_role_allowed
    from roster_core.effective_availability import available_for_seat, membership_allows_date
    from roster_policy.configurable import ScheduleMode

    plan = current.plan
    people = {person.id: person for person in review.eligible}
    people.update((row.person.id, row.person) for row in review.excluded)
    cp = plan.schedule.mode is ScheduleMode.CP

    def can_receive(person_id, key):
        person = people.get(person_id)
        day = key.duty_date
        return (person is not None and membership_allows_date(person, day)
                and available_for_seat(person, key, plan.schedule, rule_profile="cp" if cp else "weekly")
                and (cp or seat_role_allowed(person, key, plan_rotation(plan, day), plan_policy(plan, day))))

    return tuple(cell for cell in plan.cells
                 if cell.state == "assigned" and cell.prefect_id != source.prefect_id
                 and cell.key not in plan.locks and cell.key.value not in started
                 and can_receive(cell.prefect_id, source.key)
                 and can_receive(source.prefect_id, cell.key))


def head_registration_review(workflow, session, current, *, actor, kind, source, replacement=None, target=None):
    from nicegui_app.persistence.member_retention import current_retentions
    from roster_core.publication import effective_occupancy
    if current.status != 'published':
        raise PublicationError('Select a current published roster.')
    if any(item.team_id!='study_prefects' for item in effective_occupancy((current,))):
        raise PermissionError('This publication belongs to another team.')
    cells={c.key:c for c in current.plan.cells}
    if source not in cells or cells[source].state!='assigned':
        raise PublicationError('Select an occupied duty.')
    keys=[source]
    if kind=='coverage' and target is None and type(replacement) is str and replacement:
        changes={source:replacement}
        if replacement==cells[source].prefect_id:
            raise PublicationError('This person already holds the duty.')
    elif kind=='swap' and replacement is None and target in cells and target!=source and cells[target].state=='assigned':
        keys.append(target);changes={source:cells[target].prefect_id,target:cells[source].prefect_id}
        if changes[source]==changes[target]:raise PublicationError('Select duties held by different people.')
    else:raise PublicationError('Choose a replacement or a second occupied duty in the same publication.')
    if any(key in current.plan.locks for key in keys):
        raise PublicationError('An affected duty is explicitly locked; use the existing authorized lock workflow first.')
    publications = workflow._current_publications(session)
    people, leaves, occupied = workflow._publication_inputs(session, current.plan, exclude=current.identity,
                                                           publications=publications)
    proposed=correct_publication(current,changes,reason=HEAD_REGISTRATION_REASON,command_id='head-registration-preview',
        people=people,leaves=leaves,occupied=occupied,retained_weekdays=current_retentions(session,current),
        **ordinary_history_arguments(current.plan, publications, exclude=current.identity, session=session))
    after={c.key:c for c in proposed.plan.cells}
    document=dict(identity=current.identity.value,version=current.version,kind=kind,source=source.value,
        target=target.value if target is not None else None,replacement=replacement,actor=actor,basis=HEAD_REGISTRATION_BASIS,
        before=[[k.value,cells[k].prefect_id] for k in keys],after=[[k.value,after[k].prefect_id] for k in keys])
    document['fingerprint']=registration_digest(document)
    require_head_registration_deadline(workflow,session,document)
    return document


def validate_head_registration(workflow, session, captured):
    from roster_core.publication import PublicationId
    from nicegui_app.services.workflow_types import WorkflowConflictError
    current=workflow._read_publication(session,PublicationId(captured['identity']))
    if current.version!=captured['version']:
        raise WorkflowConflictError('The publication changed; review current holders before recording this report.')
    review=head_registration_review(workflow,session,current,actor=captured['actor'],kind=captured['kind'],
        source=registration_seat(captured['source']),replacement=captured['replacement'],
        target=registration_seat(captured['target']) if captured['target'] is not None else None)
    if review!=captured:
        raise WorkflowConflictError('The reviewed holders or proposal changed. Review this report again.')


@dataclass(frozen=True)
class PublicationTransferReview:
    version: int
    changes: tuple[tuple[SeatKey, str | None], ...]
    before: tuple[DraftCell, ...]
    after: tuple[DraftCell, ...]
    unlocked: tuple[SeatKey, ...]


def review_transfer(current, source, target, *, people, leaves=(), occupied=(), retained_weekdays=(), ordinary_history=None):
    cells = {cell.key: cell for cell in current.plan.cells}
    if source == target or source not in cells or target not in cells:
        raise PublicationError("Choose two different existing seats.")
    left, right = cells[source], cells[target]
    if left.state != "assigned" or right.state not in {"assigned", "vacant"}:
        raise PublicationError("Move an assigned person to an assigned or explicitly vacant seat.")
    changes = {source: right.prefect_id, target: left.prefect_id}
    # This value is never saved or returned as a publication/receipt. Commit must
    # recheck the current version and live inputs through correct_publication.
    proposed = correct_publication(current, changes, reason="Read-only move/swap review",
        command_id="publication-transfer-preview", people=people, leaves=leaves, occupied=occupied, retained_weekdays=retained_weekdays,
        **({"ordinary_history": ordinary_history} if ordinary_history is not None else {}))
    after = {cell.key: cell for cell in proposed.plan.cells}
    return PublicationTransferReview(current.version, tuple(changes.items()), (left, right),
        (after[source], after[target]), tuple(key for key in (source, target) if key in current.plan.locks))
