"""Templates stay in the bounded Guest workspace, never browser directory storage."""
from copy import deepcopy
import hashlib

from roster_core.command_identity import normalize_command_id, operation_fingerprint
from roster_core.custom_template import capture_template, encode_template, decode_template
from nicegui_app.services.custom_templates import TemplateSnapshot, TemplateResult, template_identity, template_update, list_arguments
from nicegui_app.services.dated_draft_types import draft_identity, draft_version
from nicegui_app.services.workflow_types import WorkflowError, WorkflowConflictError


def validate_template_state(state):
    values = state.get("customTemplates", {})
    if type(values) is not dict or len(values) > 100:
        raise WorkflowError("Guest template capacity or shape is invalid.")
    commands = set()
    for identity, records in values.items():
        template_identity(identity)
        if type(records) is not list or not records or len(records) > 100:
            raise WorkflowError("Guest template history is invalid.")
        for row in records:
            if type(row) is not dict or set(row) != {"document", "active", "command"} or type(row["active"]) is not bool:
                raise WorkflowError("Invalid Guest template revision.")
            decode_template(row["document"])
            command = normalize_command_id(row["command"])
            if command in commands or command != row["command"]:
                raise WorkflowError("Guest template commands must identify one revision.")
            commands.add(command)
    return values


def validate_template_transition(before, after, *, command_id=None):
    old, new = validate_template_state(before), validate_template_state(after)
    if any(identity not in new or new[identity][:len(rows)] != rows for identity, rows in old.items()):
        raise WorkflowError("Template history cannot be rewritten or removed.")
    added = [row for identity, rows in new.items() for row in rows[len(old.get(identity, [])):]]
    if command_id is not None and (len(added) > 1 or any(row["command"] != command_id for row in added)):
        raise WorkflowError("Each template change requires its own command.")


def read_template(state, identity, version=None):
    template_identity(identity)
    rows = validate_template_state(state).get(identity)
    if not rows:
        raise WorkflowError("Template was not found.")
    version = len(rows) if version is None else version
    draft_version(version)
    if version > len(rows):
        raise WorkflowError("Template revision was not found.")
    row = rows[version - 1]
    return TemplateSnapshot(identity, version, decode_template(row["document"]), row["active"])


class GuestCustomTemplateMixin:
    def custom_template(self, identity, *, version=None):
        self._require_read()
        return read_template(self._state(), identity, version)

    def custom_templates(self, *, page=1, archived=False):
        self._require_read()
        list_arguments(page, archived)
        state = self._state()
        records = validate_template_state(state)
        values = [TemplateSnapshot(identity, len(rows), decode_template(rows[-1]["document"]), rows[-1]["active"])
            for identity, rows in sorted(records.items()) if rows[-1]["active"] is not archived]
        return tuple(values[(page - 1) * 20:page * 20])

    def save_custom_template(self, schedule_id, *, expected_draft_version, name, command_id):
        from nicegui_app.services.guest_dated_drafts import draft_reference_snapshot, validate_draft_state
        draft_identity(schedule_id)
        draft_version(expected_draft_version)
        identity = "TPL-" + hashlib.sha256(normalize_command_id(command_id).encode()).hexdigest()[:32]
        def save(state):
            if len(validate_draft_state(state).get(schedule_id, [])) != expected_draft_version:
                raise WorkflowConflictError("The source draft changed; review its settings again.")
            draft = draft_reference_snapshot(state, (schedule_id, expected_draft_version))
            return TemplateSnapshot(identity, 1, capture_template(draft.draft, name), True)
        return self._run_guest_template("custom_template_saved", command_id, identity,
            dict(schedule_id=schedule_id, draft_version=expected_draft_version, name=name), save)

    def update_custom_template(self, identity, *, expected_version, command_id, name=None, active=None, post_display=None):
        template_identity(identity)
        draft_version(expected_version)
        def update(state):
            previous = read_template(state, identity)
            if previous.version != expected_version:
                raise WorkflowConflictError("The template changed; reload before editing.")
            return template_update(previous, name=name, active=active, post_display=post_display)
        payload = dict(identity=identity, expected_version=expected_version, name=name, active=active)
        if post_display is not None:
            payload["post_display"] = post_display
        return self._run_guest_template("custom_template_updated", command_id, identity, payload, update)

    def _run_guest_template(self, operation, command_id, identity, payload, action):
        self._require_modify()
        command_id = normalize_command_id(command_id)
        view = self._view()
        digest = operation_fingerprint(operation, payload)
        replay = self._replay_guest_publication_command(view, command_id, digest)
        if replay is None:
            state = deepcopy(view.state)
            result = action(state)
            state.setdefault("customTemplates", {}).setdefault(identity, []).append(
                dict(document=encode_template(result.settings), active=result.active, command=command_id))
            replay = self._commit(view, state, operation, command_id=command_id, request_digest=digest)
        records = validate_template_state(replay.state).get(identity, [])
        versions = [index for index, row in enumerate(records, 1) if row["command"] == command_id]
        if len(versions) != 1:
            raise WorkflowError("Guest template receipt does not identify this command.")
        result = read_template(replay.state, identity, versions[0])
        return TemplateResult(command_id, result, "not_applicable", replay.replayed)
