"""First-use role preparation for the exact admitted, isolated local database.

No Production workflow calls this module. Restart validates the original durable
identity/command evidence and never recreates grants, memberships or permissions.
"""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import secrets
from zoneinfo import ZoneInfo

from sqlalchemy import select
from nicegui_app.access_context import AccessMode, PageContext
from nicegui_app.local_identity_provider import ROLES, canonical, derive, plain_file, read_sealed, write_sealed
from nicegui_app.member_identity import federated_subject, member_subject
from nicegui_app.persistence.database import database_readiness
from nicegui_app.persistence.models import LoginIdentityRecord, MemberAccountRecord, OperationCommandRecord
from nicegui_app.services.member_authorization import resolve_actor
from nicegui_app.services.member_portal import MemberPortal
from nicegui_app.services.roster_workflow import RosterWorkflow


class LocalSyntheticWorkflow(RosterWorkflow):
    """Only a fresh, explicit bootstrap phase owns the fixture preparation port."""
    fixed_trial_logins = True

    def __init__(self, *, contract):
        if (contract.get("profile") != "local-delivery" or contract.get("role") != "LOCAL_RELEASE"
                or contract.get("syntheticOnly") is not True or contract.get("externalDelivery") is not False):
            raise PermissionError("The qualified local synthetic application contract is required.")
        self.local_contract = contract
        self._local_seed_context = None
        self._local_seeding = False
        super().__init__(database_path=Path(contract["databasePath"]),
            backup_dir=Path(contract["backupDirectory"]), seed_path=None,
            notification_smtp_policy="local-synthetic-smtp-v1")

    @staticmethod
    def _synthetic_reader_reauthentication(session, reader, principal):
        # The local issuer uses this machine's clock, and cannot admit the
        # teacher while revoked. Exclude the entire second of revocation.
        from nicegui_app.persistence.models import TeacherReaderRevisionRecord
        revoked = session.get(TeacherReaderRevisionRecord, (reader.id, reader.version - 1))
        issued = principal.provider_token_issued_at
        return issued is not None and issued > int(revoked.created_at.replace(tzinfo=timezone.utc).timestamp())

    def _require_synthetic_context(self, context_id, *, bootstrap):
        if (not self._local_seeding or context_id != self._local_seed_context
                or self.database_path != Path(self.local_contract["databasePath"])
                or self.backup_dir != Path(self.local_contract["backupDirectory"])
                or self.notification_smtp_policy != "local-synthetic-smtp-v1"):
            raise PermissionError("Synthetic preparation is closed outside fresh local bootstrap.")

    def _require_synthetic_role(self, context_id, role):
        self._require_synthetic_context(context_id, bootstrap=False)
        if role not in {*ROLES, "workspace"}:
            raise PermissionError("This fixed synthetic preparation role is unavailable.")


def _command_proof(workflow, context_id):
    with workflow._session() as session:
        row = session.get(OperationCommandRecord, "synthetic-role-authority")
        if (row is None or row.operation_type != "local_synthetic_roles_initialized"
                or row.status != "committed" or row.completed_at is None
                or row.backup_policy_version != 2):
            raise PermissionError("The original synthetic authority command proof is unavailable.")
        result = json.loads(row.result_json)
        if result.get("contextId") != context_id or result.get("synthetic") is not True:
            raise PermissionError("The synthetic authority command belongs to another context.")
        return {"commandId": row.command_id, "operationType": row.operation_type,
            "requestFingerprint": row.request_fingerprint, "resultSha256": hashlib.sha256(row.result_json.encode()).hexdigest(),
            "backupPolicyVersion": row.backup_policy_version}


def _templates(workflow, context_id, *, legacy=False):
    result = {}
    with workflow._session() as session:
        # Validate the complete original seal before retiring a former synthetic role.
        for role in (*ROLES, "system_administrator") if legacy else ROLES:
            provider = "local-synthetic:" + context_id + ":" + role
            subject = federated_subject("synthetic", provider)
            mailbox = member_subject(context_id + "-" + role + "@demo.example.test")
            identity = session.scalar(select(LoginIdentityRecord).where(LoginIdentityRecord.subject == subject))
            account = session.get(MemberAccountRecord, identity.account_id) if identity else None
            if (identity is None or account is None or identity.issuer != "synthetic"
                    or identity.provider_subject != provider or identity.mailbox_subject != mailbox):
                raise PermissionError("The fixed synthetic login binding is missing or substituted.")
            # Enabled/bound/verified/status/grant values may legitimately be revoked.
            # Record original identity keys, then re-evaluate present authority at login.
            result[role] = {"subject": subject, "issuer": "synthetic", "providerSubject": provider,
                "mailbox": mailbox, "identityId": identity.id, "accountId": account.id, "personId": account.prefect_id}
    return result


def prepare_identities(workflow, *, secret, directory, source):
    """Caller holds the existing single-origin process lock throughout startup."""
    if database_readiness(workflow.database_path) != "ok":
        raise PermissionError("The new local database is not at the exact admitted schema/readiness baseline.")
    directory = Path(directory)
    manifest_path = directory / "local-synthetic-identities.json"
    started_path = directory / "local-bootstrap.started"
    complete_path = directory / "local-bootstrap-complete.json"
    key = derive(secret, "synthetic-identities")
    workflow.bootstrap()
    if workflow.sessions is None or workflow.diagnostic_only or workflow.backup_repair_error:
        raise PermissionError("Local database bootstrap is not write-admitted.")
    if manifest_path.exists():
        value = read_sealed(manifest_path, key)
        if (type(value) is not dict or set(value) != {"schemaVersion", "contextId", "sourceAtSeed", "templates", "commandProof"}
                or type(value["schemaVersion"]) is not int or value["schemaVersion"] != 1 or type(value["contextId"]) is not str
                or re.fullmatch(r"[a-f0-9]{32}", value["contextId"]) is None):
            raise PermissionError("The durable synthetic bootstrap manifest is invalid.")
        context_id = value["contextId"]
        if (plain_file(started_path).read_text(encoding="ascii") != context_id
                or type(value["templates"]) is not dict
                or value["templates"] != _templates(workflow, context_id, legacy="system_administrator" in value["templates"])
                or value["commandProof"] != _command_proof(workflow, context_id)):
            raise PermissionError("The local database no longer matches its original synthetic identity proof.")
        completion = read_sealed(complete_path, key)
        if completion != {"contextId": context_id, "manifestSha256": hashlib.sha256(canonical(value)).hexdigest()}:
            raise PermissionError("Local first-use bootstrap did not complete; retain all partial artifacts.")
        return {**value, "templates": {role: value["templates"][role] for role in ROLES}}
    if started_path.exists() or complete_path.exists():
        raise PermissionError("Interrupted local bootstrap requires explicit recovery; it will not be reseeded.")
    from sqlalchemy import func
    from nicegui_app.persistence.models import PersonRecord, GlobalGrantRecord
    with workflow._session() as session:
        if any(session.scalar(select(func.count()).select_from(model)) for model in
                (PersonRecord, MemberAccountRecord, GlobalGrantRecord, OperationCommandRecord)):
            raise PermissionError("An existing local business database requires its original bootstrap proof.")
    context_id = secrets.token_hex(16)
    with started_path.open("x", encoding="ascii") as stream:
        stream.write(context_id)
        stream.flush()
        import os
        os.fsync(stream.fileno())
    plain_file(started_path)
    workflow._local_seed_context, workflow._local_seeding = context_id, True
    try:
        from nicegui_app.services.demo_workflows import seed_synthetic_roles
        # Business clock is real. The first roster is deliberately not generated or
        # published here; Head performs that actual task after reviewing the policy.
        today = datetime.now(timezone.utc).astimezone(ZoneInfo("Asia/Hong_Kong")).date()
        seed_synthetic_roles(workflow, scenario_date=today, context_id=context_id)
    finally:
        workflow._local_seeding = False
    value = {"schemaVersion": 1, "contextId": context_id, "sourceAtSeed": source,
        "templates": _templates(workflow, context_id), "commandProof": _command_proof(workflow, context_id)}
    write_sealed(manifest_path, key, value, create=True)
    write_sealed(complete_path, key, {"contextId": context_id,
        "manifestSha256": hashlib.sha256(canonical(value)).hexdigest()}, create=True)
    return value


def resolve_synthetic_role(session, template, role, principal):
    """Check the sealed binding within the current read or write transaction."""
    if role not in ROLES:
        raise PermissionError("Choose an available trial role.")
    if (principal.subject != template["subject"] or principal.identity_issuer != "synthetic"
            or principal.identity_subject != template["providerSubject"]
            or principal.verified_mailbox != template["mailbox"]):
        raise PermissionError("The synthetic provider binding differs.")
    actor = resolve_actor(session, principal, head=role == "head",
        require_team=role in {"head", "member", "member_counterpart"},
        allow_reader=role == "teacher")
    if (actor.identity.id != template["identityId"] or actor.account.id != template["accountId"]
            or actor.person.id != template["personId"]):
        raise PermissionError("The original synthetic identity was rebound.")
    if role == "teacher" and actor.account.account_kind != "teacher_reader":
        raise PermissionError("The prepared teacher must retain its restricted reader identity.")
    return actor


def authorize_role(workflow, template, role, principal, guard):
    """The template selects an identity, never grants a role on restart/login."""
    guard(principal)
    with workflow._session() as session:
        workflow._begin_consistent_read(session)
        resolve_synthetic_role(session, template, role, principal)
    # Same current reader-history/publication checks as the actual reader page.
    if role == "teacher":
        context = PageContext.create(principal, request_reference="local-provider")
        MemberPortal(workflow, context, identity_guard=guard).teacher_readers().home_revision()
