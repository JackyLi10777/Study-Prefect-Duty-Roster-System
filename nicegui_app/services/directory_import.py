"""One atomic import writer with explicit, version-bound identity decisions.

Reusing an identity never edits its name, permissions or scheduling profile.
Those changes use their dedicated reviewed commands. Stable external row keys
are optional, but both namespace and key must be supplied together.
"""
from dataclasses import asdict, dataclass, field
from contextvars import ContextVar
from copy import deepcopy
import hashlib
import json

from sqlalchemy import select
from nicegui_app.services.command_outcome import CommandOutcome
from nicegui_app.services.operation_context import current_operation_actor
from roster_core.command_identity import normalize_command_id
from nicegui_app.persistence.models import PersonSourceMappingRecord, PrefectRecord, PersonMergeRecord
from nicegui_app.services.workflow_types import WorkflowConflictError, WorkflowError


@dataclass
class _ImportObservation:
    command_id: str
    payload: dict
    outcome: CommandOutcome = field(default_factory=lambda: CommandOutcome("unknown"))
    denied: bool = False
    finished: bool = False


_IMPORT_OBSERVATION = ContextVar("directory_import_observation", default=None)


def _import_payload(inputs, choices, fingerprint):
    return {"prefects": [asdict(item) for item in inputs], "identityChoices": deepcopy(choices),
            "identityFingerprint": fingerprint}


def _observe_import_call(workflow, inputs, kwargs, observation):
    """Observe only this exact existing writer; no authorization or transaction is added."""
    if (normalize_command_id(kwargs["command_id"]) != observation.command_id
            or _import_payload(inputs, kwargs["identity_choices"], kwargs["identity_fingerprint"]) != observation.payload):
        raise ValueError("Import observation does not match its captured intent")
    token = _IMPORT_OBSERVATION.set(observation)
    try:
        return workflow.import_prefects(deepcopy(inputs), **deepcopy(kwargs))
    except Exception as error:
        observation.denied = isinstance(error, PermissionError)
        error._command_outcome = observation.outcome
        raise
    finally:
        observation.finished = True
        _IMPORT_OBSERVATION.reset(token)


def _attest_import(workflow, observation, command_id, payload, receipt, *, replayed, backup_status):
    if observation is None:
        return
    actor = current_operation_actor()
    # The existing owner supplies actual stored receipt and claimed payload;
    # UI code must never stamp its captured identity onto a returned list.
    proof = {**deepcopy(receipt), "receiptFingerprint": digest(receipt), "operation": "prefects_imported", "payload": deepcopy(payload),
        "requestFingerprint": workflow._operation_fingerprint("prefects_imported", payload),
        "actor": asdict(actor) if actor is not None else None}
    fields = workflow._command_backup_fields(command_id, backup_status)
    observation.outcome.committed(proof, command_id, replayed=replayed, backup_status=fields["backupStatus"],
        backup_policy_version=fields.get("backupPolicyVersion", 1))


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
        separators=(",", ":")).encode()).hexdigest()


def source_key(item, *, seen=None):
    pair = item.source_namespace, item.source_key
    if pair == (None, None):
        return None
    if any(type(value) is not str or not value.strip() or value != value.strip()
           or len(value) > limit or any(ord(char) < 32 for char in value)
           for value, limit in zip(pair, (120, 160), strict=True)):
        raise WorkflowError("Supply a stable source namespace and row key together.")
    if pair[0].startswith("study-registration:"):
        raise WorkflowError("Use the Head questionnaire to review a school registration list.")
    if seen is not None:
        if pair in seen:
            raise WorkflowError("The import repeats a source row key; correct the source first.")
        seen.add(pair)
    return pair


def review(session, workflow, inputs, choices):
    if not inputs:
        raise WorkflowError("Import contains no prefects.")
    if choices is not None and (type(choices) is not list or len(choices) != len(inputs)
                               or any(value is not None and type(value) is not str for value in choices)):
        raise WorkflowError("Review one identity choice per import row.")
    seen = set()
    rows = []
    for index, item in enumerate(inputs):
        workflow._validate_prefect_input(item)
        key = source_key(item, seen=seen)
        mapping = session.get(PersonSourceMappingRecord, key) if key else None
        choice = choices[index] if choices is not None else None
        if mapping:
            if choice not in (None, mapping.person_id):
                raise WorkflowConflictError("The source identity is already mapped; use audited correction to change it.")
            choice = mapping.person_id
        person = session.get(PrefectRecord, choice) if choice not in (None, "create") else None
        if choice not in (None, "create") and person is None:
            raise WorkflowConflictError("Select an existing directory person by ID, not by name.")
        merged = session.get(PersonMergeRecord, person.id) if person else None
        if merged is not None and merged.active:
            raise WorkflowConflictError("This person was merged. Review the current source mapping or use audited correction.")
        rows.append({"row": index, "source": list(key) if key else None,
            "mappingVersion": mapping.version if mapping else None,
            "personId": person.id if person else None, "personVersion": person.version if person else None,
            "membershipVersion": person.membership_version if person else None,
            "choice": choice, "name": item.name_zh, "className": item.class_name,
            "existingName": person.name_zh if person else None,
            "effect": "create" if choice == "create" else "reuse_unchanged" if person else "choose_identity"})
    payload = {"input": [asdict(item) for item in inputs], "rows": rows}
    if any(row["effect"] == "create" and item.year_start is None
           for item, row in zip(inputs, rows, strict=True)):
        from nicegui_app.services.directory_identity import directory_year
        payload["defaultYear"] = directory_year(session)
    return {"rows": rows, "ready": all(row["effect"] != "choose_identity" for row in rows),
            "fingerprint": digest(payload)}


def commit(workflow, inputs, *, command_id, choices=None, fingerprint=None):
    inputs = list(inputs)
    # The legacy API's explicit import action means create new people. It never
    # performs name matching; keyed rows require the reviewed identity flow.
    if choices is None and fingerprint is None:
        if any(source_key(item) for item in inputs):
            raise WorkflowError("Review source identity mappings before importing keyed rows.")
        choices = ["create"] * len(inputs)
    operation = "prefects_imported"
    command_id = workflow._operation_command_id(operation, command_id)
    payload = _import_payload(inputs, choices, fingerprint)
    observation = _IMPORT_OBSERVATION.get()
    if observation is not None and (observation.command_id != command_id or observation.payload != payload):
        raise WorkflowConflictError("Import observation belongs to different work.")
    with workflow._session() as session:
        workflow._begin_serialized_write(session)
        command, receipt = workflow._claim_operation_command(session, operation_type=operation,
            command_id=command_id, payload=payload)
        replayed = receipt is not None
        if receipt is None:
            preview = review(session, workflow, inputs, choices)
            if not preview["ready"] or fingerprint is not None and preview["fingerprint"] != fingerprint:
                raise WorkflowConflictError("The import identity preview changed or is incomplete. Review it again.")
            new_inputs = [item for item, row in zip(inputs, preview["rows"], strict=True) if row["effect"] == "create"]
            fixed = [item.fixed_general_duty for item in new_inputs
                     if item.role_code == "assistant_head" and item.fixed_general_duty != "NONE"]
            occupied = session.scalar(select(PrefectRecord.id).where(PrefectRecord.active.is_(True),
                PrefectRecord.role_code == "assistant_head", PrefectRecord.fixed_general_duty.in_(fixed))) if fixed else None
            if len(fixed) != len(set(fixed)) or occupied is not None:
                raise WorkflowConflictError("Another active Assistant Head Study Prefect already owns this fixed weekday.")
            created = [workflow._new_prefect_record(session, item) for item in new_inputs]
            session.add_all(created)
            session.flush()
            from nicegui_app.services.effective_availability import initialize_baselines
            initialize_baselines(session, created, new_inputs, now=workflow._now(), command_id=command_id)
            queue = iter(created)
            outputs = []
            availability = workflow._availability_by_prefect(session)
            for item, row in zip(inputs, preview["rows"], strict=True):
                person = next(queue) if row["effect"] == "create" else session.get(PrefectRecord, row["personId"])
                key = source_key(item)
                if key and row["mappingVersion"] is None:
                    session.add(PersonSourceMappingRecord(namespace=key[0], source_key=key[1], person_id=person.id,
                        version=1, command_id=command_id))
                days = item.available_days if row["effect"] == "create" else tuple(day.name for day in availability.get(person.id, ()))
                outputs.append(workflow._prefect_output_from_days(person, days))
            receipt = {"prefects": outputs, "identityReview": preview}
            workflow._audit(session, operation, None, {"created": len(created), "reused": len(inputs)-len(created),
                "identityFingerprint": preview["fingerprint"]})
            workflow._commit_operation_command(session, record=command, result=receipt, roster_week_id=None)
            session.commit()
        else:
            session.rollback()
    _attest_import(workflow, observation, command_id, payload, receipt, replayed=replayed, backup_status="pending")
    workflow._settle_command_backup(command_id)
    _attest_import(workflow, observation, command_id, payload, receipt, replayed=replayed, backup_status="verified")
    return [dict(item) for item in receipt["prefects"]]
