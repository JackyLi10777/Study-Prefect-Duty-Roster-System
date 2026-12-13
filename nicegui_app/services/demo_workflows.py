"""Demo composition of existing identity, command, parser and publication owners."""
from dataclasses import replace, asdict
from datetime import date, datetime, timezone, timedelta
from uuid import uuid4

from nicegui_app.access_context import AccessMode, PageContext, Principal
from nicegui_app.member_identity import member_subject, federated_subject
from nicegui_app.services.member_portal import MemberPortal
from nicegui_app.services.operation_context import PageContextWorkflowAdapter
from nicegui_app.services.workflow_types import PrefectInput
from nicegui_app.services.guest_workspace import demo_fixture
from nicegui_app.demo_contract import DemoUnavailable, DemoCapacityError

_MEMBER_ROLES = frozenset({"member", "member_counterpart"})
OPERATIONS = {
    "view": (False, frozenset({"head", "member", "member_counterpart", "teacher", "system_administrator", "workspace"})),
    "head.generate": (True, {"head"}), "head.publish": (True, {"head"}),
    "head.nonservice.snapshot": (False, {"head"}), "head.nonservice.record": (True, {"head"}),
    "head.availability.preview": (False, {"head"}), "head.availability.decide": (True, {"head"}),
    "member.availability.preview": (False, _MEMBER_ROLES), "member.availability.save": (True, _MEMBER_ROLES),
    "member.notifications.read": (True, _MEMBER_ROLES),
    "member.exchange.choices": (False, _MEMBER_ROLES), "member.exchange.preview": (False, _MEMBER_ROLES),
    "member.exchange.submit": (True, _MEMBER_ROLES), "member.exchange.detail": (False, _MEMBER_ROLES),
    "member.exchange.act": (True, _MEMBER_ROLES),
    "member.cover.choices": (False, _MEMBER_ROLES), "member.cover.preview": (False, _MEMBER_ROLES),
    "member.cover.submit": (True, _MEMBER_ROLES),
    "sa.reader.preview": (False, {"system_administrator"}), "sa.reader.apply": (True, {"system_administrator"}),
    "workspace.import.preview": (False, {"workspace"}), "workspace.import.commit": (True, {"workspace"}),
    "workspace.clock.advance": (False, {"workspace"}),
}


def write_operation(operation):
    if operation not in OPERATIONS:
        raise DemoUnavailable("This operation is not part of the bounded Demo.")
    return OPERATIONS[operation][0]


class _SyntheticPreparationOperator:
    """Narrow fixture/import port, always checked against the current owner role."""
    _METHODS = frozenset({"initialize_policy", "create_prefect", "prefects", "preview_prefect_import", "import_prefects"})

    def __init__(self, delegate, require_context, require_role, context_id):
        self._delegate, self._require_context, self._require_role, self._context_id = (
            delegate, require_context, require_role, context_id)

    def __getattr__(self, name):
        if name not in self._METHODS:
            raise AttributeError(name)
        self._require_context(self._context_id, bootstrap=False)
        self._require_role(self._context_id, "workspace")
        method = getattr(self._delegate, name)
        def invoke(*args, **kwargs):
            self._require_context(self._context_id, bootstrap=False)
            self._require_role(self._context_id, "workspace")
            return method(*args, **kwargs)
        return invoke


def seed_synthetic_roles(workflow, *, scenario_date: date, context_id: str, lifetime_seconds=3600):
    """Fresh synthetic context only; the normal Product workflow has no admission hook.

    Local composition must prove its physical source/storage/profile and active
    role scope in both required methods. This is neither a Production bootstrap
    fallback nor permission to seed an existing database.
    """
    require_context = getattr(workflow, "_require_synthetic_context", None)
    require_role = getattr(workflow, "_require_synthetic_role", None)
    if not callable(require_context) or not callable(require_role):
        raise DemoUnavailable("Only an explicitly admitted synthetic composition may prepare these roles.")
    require_context(context_id, bootstrap=True)
    from nicegui_app.demo_contract import CONTEXT
    if type(context_id) is not str or CONTEXT.fullmatch(context_id) is None or type(scenario_date) is not date:
        raise ValueError("Use a fresh exact synthetic context and business date.")
    if (type(lifetime_seconds) is not int or not 30 <= lifetime_seconds <= 86400 or workflow.seed_path is not None
            or workflow.notification_smtp_policy not in (None, "local-synthetic-smtp-v1")):
        raise ValueError("Synthetic role preparation requires finite lifetime and an empty explicit source.")
    from sqlalchemy import select, func
    from nicegui_app.persistence.models import PersonRecord, MemberAccountRecord, GlobalGrantRecord, OperationCommandRecord
    with workflow._session() as session:
        if any(session.scalar(select(func.count()).select_from(model)) for model in
                (PersonRecord, MemberAccountRecord, GlobalGrantRecord, OperationCommandRecord)):
            raise DemoUnavailable("Synthetic role preparation refuses an existing database.")
    year_start = scenario_date.year if scenario_date.month >= 9 else scenario_date.year - 1
    principals, portals = {}, {}
    def portal(role, *, local=False):
        email = context_id + "-" + role + "@demo.example.test"
        provider_subject = "local-synthetic:" + context_id + ":" + role
        principal = Principal(AccessMode.LOCAL_MAINTENANCE if local else AccessMode.MEMBER,
            "local-synthetic-operator:" + context_id if local else federated_subject("synthetic", provider_subject),
            session_id=None if local else "local-synthetic:" + context_id + ":" + role,
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=lifetime_seconds),
            identity_issuer=None if local else "synthetic", identity_subject=None if local else provider_subject,
            verified_mailbox=None if local else member_subject(email))
        def guard(p):
            require_context(context_id, bootstrap=False)
            require_role(context_id, "workspace" if local else role)
            p.require_active()
            if p.mode is AccessMode.MEMBER:
                from nicegui_app.services.member_sessions import persistent_session_is_revoked
                if persistent_session_is_revoked(workflow, p):
                    raise DemoUnavailable("The synthetic session was revoked.")
        context = PageContext.create(principal, request_reference="synthetic:" + context_id,
            metadata={"context": "explicit-local-synthetic", "contextId": context_id})
        result = MemberPortal(workflow, context, identity_guard=guard)
        if not local:
            principals[role] = principal
        return result
    local = portal("workspace", local=True)
    operator = _SyntheticPreparationOperator(PageContextWorkflowAdapter(workflow, local._context),
        require_context, require_role, context_id)
    operator.initialize_policy(year_start, command_id="synthetic-opening-policy")
    selected = {}
    for index, item in enumerate(demo_fixture()["prefects"]):
        person = operator.create_prefect(PrefectInput(name_zh=item["nameZh"], form=item["form"],
            class_name=item["className"], role_code=item["role"], available_days=tuple(item["availableDays"]),
            year_start=year_start), command_id="synthetic-person-" + str(index))
        if item["role"] == "study_prefect" and "member" not in selected:
            selected["member"] = person
        elif item["role"] == "study_prefect" and "member_counterpart" not in selected:
            selected["member_counterpart"] = person
    for role, name, rank in (("head", "合成首席", "head"),
            ("system_administrator", "合成系統管理員", "study_prefect")):
        selected[role] = operator.create_prefect(PrefectInput(name_zh=name, form="F.6", class_name="6A",
            role_code=rank, available_days=(), year_start=year_start), command_id="synthetic-person-" + role)
    account_ids = {}
    for role, person in selected.items():
        email = context_id + "-" + role + "@demo.example.test"
        local.provision_email(person["id"], email, expected_version=person["version"], command_id="synthetic-mailbox-" + role)
        bound = portal(role)
        account_ids[role] = bound.activate(command_id="synthetic-activate-" + role)["accountId"]
        portals[role] = bound
    def authorities(session):
        require_context(context_id, bootstrap=True)
        head = session.get(MemberAccountRecord, account_ids["head"])
        manager = session.get(MemberAccountRecord, account_ids["system_administrator"])
        if head is None or manager is None:
            raise DemoUnavailable("Synthetic fixture authority is incomplete.")
        head.authority = "head"
        head.version += 1
        head.command_id = "synthetic-role-authority"
        session.add(GlobalGrantRecord(account_id=manager.id, grant="system_administrator", active=True,
            version=1, command_id="synthetic-role-authority"))
        return {"contextId": context_id, "synthetic": True, "headAccount": head.id,
            "headVersion": head.version, "administratorAccount": manager.id}
    local._command("local_synthetic_roles_initialized", "synthetic-role-authority",
        {"contextId": context_id, "synthetic": True}, authorities, setup=True)
    from roster_core.collaboration_policy import CollaborationPolicy, v10_self_service
    portals["head"].save_head_policy(v10_self_service(CollaborationPolicy(timezone="Asia/Hong_Kong",
        reply_timeout_enabled=False, return_consent="EXACT_CONFIRMATION", return_scope="EXPLICIT_PER_REQUEST")),
        expected_revision=0, command_id="synthetic-collaboration-policy")
    reader_id = str(uuid4())
    teacher_email = context_id + "-teacher@demo.example.test"
    review = portals["system_administrator"].teacher_readers().preview(reader_id, expected_version=0,
        action="grant", name="合成老師", email=teacher_email, reason="Explicit local fictional reader")
    portals["system_administrator"].teacher_readers().apply(review=review["review"], fingerprint=review["fingerprint"],
        confirmed=True, command_id="synthetic-reader-preparation")
    teacher = portal("teacher")
    teacher.activate(command_id="synthetic-reader-activate")
    portals["teacher"] = teacher
    return {"principals": principals, "portals": portals, "accountIds": account_ids, "personIds":
        {role: person["id"] for role, person in selected.items()}, "readerId": reader_id,
        "teacherEmail": teacher_email, "operator": operator, "yearStart": year_start}


def seed(registry, workspace):
    value = seed_synthetic_roles(workspace.workflow, scenario_date=workspace.scenario.date(),
        context_id=workspace.identity, lifetime_seconds=registry.limits.ttl_seconds)
    workspace.portals = value.pop("portals")
    workspace.fixture = {**value, "scenarioStart": workspace.scenario}


def _strict(payload, required, optional=()):
    if set(payload) - set(required) - set(optional) or set(required) - set(payload):
        raise ValueError("Demo input does not match the selected operation.")


def _roster_receipt(result, *, publication):
    from roster_core.command_backup_policy import receipt_fields
    snapshot = result.snapshot
    return {"commandId": result.command_id, "replayed": result.replayed,
        **receipt_fields(result.backup_policy_version or 1, result.backup_status),
        "id": snapshot.identity.value if publication else snapshot.schedule_id,
        "version": snapshot.version, "status": snapshot.status if publication else "draft"}


def _import(registry, workspace, payload, *, review_required=True):
    from nicegui_app.utils.prefect_import import parse_prefect_import_text
    if type(payload.get("text")) is not str or len(payload["text"].encode("utf-8")) > registry.limits.maximum_import_bytes:
        raise DemoCapacityError("Import text exceeds the local Demo bound.")
    parsed = parse_prefect_import_text(payload["text"])
    if parsed.issues or not parsed.rows:
        raise ValueError("; ".join(parsed.issues) or "Import contains no valid rows.")
    rows = tuple(replace(row, year_start=workspace.fixture["yearStart"]) for row in parsed.rows)
    if len(rows) > registry.limits.maximum_people:
        raise DemoCapacityError("Import contains too many people.")
    operator = workspace.fixture["operator"]
    if not review_required:
        return rows, None
    review = operator.preview_prefect_import(rows, identity_choices=payload.get("choices"))
    new_count = sum(row["effect"] == "create" for row in review["rows"])
    if len(operator.prefects()) + new_count > registry.limits.maximum_people:
        raise DemoCapacityError("Import exceeds the Demo directory capacity.")
    return rows, review


def invoke(registry, workspace, lease, operation, payload, command_id):
    if operation not in OPERATIONS or lease.role not in OPERATIONS[operation][1]:
        raise DemoUnavailable("This Demo role is not authorized for the selected task.")
    portal = workspace.portals.get(lease.role)
    if operation == "view":
        _strict(payload, ())
        if lease.role == "teacher":
            return {"reader": portal.teacher_readers().snapshot()}
        if lease.role == "head":
            # A Demo hosts at most four ordinary weeks. Use its published index
            # even after a lost acknowledgement or a replay of draft creation.
            publications = portal.head_published_rosters()
            published_weeks = {item["week"] for item in publications["items"]}
            drafts = []
            for item in workspace.drafts.values():
                if item["week"] in published_weeks:
                    continue
                snapshot = portal.head_roster_draft(item["id"])
                drafts.append({**item, "version": snapshot.version, "plan": snapshot.draft})
            return {"openingPolicy": portal.head_roster_policy(workspace.fixture["yearStart"]), "drafts": drafts,
                "publications": publications, "availabilityRequests": portal.head_availability_request_page(),
                "authority": portal.security().page()}
        if lease.role in _MEMBER_ROLES:
            return {"home": portal.home_snapshot(), "availability": portal.my_availability(),
                "requests": portal.my_availability_request_page(), "exchanges": portal.exchange_requests(),
                "notifications": portal.notification_page()}
        if lease.role == "system_administrator":
            return {"authority": portal.security().page(), "readers": portal.teacher_readers().directory()}
        return {"limits": asdict(registry.limits), "people": workspace.fixture["operator"].prefects(),
            "scenarioTimeUtc": workspace.scenario.isoformat() + "Z"}
    if operation == "head.generate":
        _strict(payload, ("weekIndex", "policyRevision", "confirmed"))
        index = payload["weekIndex"]
        if type(index) is not int or not 0 <= index < registry.limits.maximum_weeks:
            raise ValueError("Choose one of the bounded fictional weeks.")
        if (len(workspace.drafts) >= registry.limits.maximum_weeks
                and portal.head_roster_command_result(command_id) is None):
            raise DemoCapacityError("The Demo draft capacity is full.")
        start = workspace.fixture["scenarioStart"].date() + timedelta(weeks=index)
        result = portal.head_generate_roster(workspace.fixture["yearStart"], payload["policyRevision"], start,
            confirmed=payload["confirmed"], command_id=command_id)
        workspace.drafts[result.snapshot.schedule_id] = {"id": result.snapshot.schedule_id,
            "version": result.snapshot.version, "week": start.isoformat()}
        return _roster_receipt(result, publication=False)
    if operation == "head.publish":
        _strict(payload, ("draftId", "expectedVersion", "confirmed"))
        if payload["draftId"] not in workspace.drafts:
            raise DemoUnavailable("This draft is not owned by the Demo context.")
        result = portal.head_publish_roster(payload["draftId"], expected_draft_version=payload["expectedVersion"],
            confirmed=payload["confirmed"], command_id=command_id)
        return _roster_receipt(result, publication=True)
    if operation == "head.availability.preview":
        _strict(payload, ("requestId", "expectedVersion"))
        return portal.preview_availability_decision(payload["requestId"], expected_version=payload["expectedVersion"])
    if operation == "head.nonservice.snapshot":
        _strict(payload, ("publicationId",))
        return portal.nonservice_corrections().snapshot(payload["publicationId"])
    if operation == "head.nonservice.record":
        _strict(payload, ("publicationId", "cell", "personId", "publicationVersion", "expectedRevision", "notServed"), ("reason",))
        return portal.nonservice_corrections().record(payload["publicationId"], payload["cell"], payload["personId"],
            publication_version=payload["publicationVersion"], expected_revision=payload["expectedRevision"],
            not_served=payload["notServed"], reason=payload.get("reason", ""), command_id=command_id)
    if operation == "head.availability.decide":
        _strict(payload, ("requestId", "expectedVersion", "approve", "reason", "publishedAction", "fingerprint"))
        return portal.decide_availability(payload["requestId"], expected_version=payload["expectedVersion"],
            approve=payload["approve"], reason=payload["reason"], published_action=payload["publishedAction"],
            preview_fingerprint=payload["fingerprint"], command_id=command_id)
    if operation == "member.availability.preview":
        _strict(payload, ("days", "expectedVersion"))
        return portal.preview_availability(payload["days"], expected_version=payload["expectedVersion"])
    if operation == "member.availability.save":
        _strict(payload, ("days", "expectedVersion", "reason"))
        return portal.save_availability(payload["days"], expected_version=payload["expectedVersion"],
            reason=payload["reason"], command_id=command_id)
    if operation == "member.notifications.read":
        _strict(payload, ("notifications",))
        return portal.mark_notifications_read(payload["notifications"], command_id=command_id)
    if operation.startswith("member.exchange.") or operation.startswith("member.cover."):
        action = operation.rsplit(".", 1)[1]
        cover = operation.startswith("member.cover.")
        if action == "detail":
            _strict(payload, ("id",))
            return portal.exchange_request(payload["id"])
        if action == "act":
            _strict(payload, ("id", "expectedVersion", "action", "proposalDigest", "confirmed"), ("oneOffConfirmed",))
            return portal.act_on_exchange(payload["id"], expected_version=payload["expectedVersion"], action=payload["action"],
                proposal_digest=payload["proposalDigest"], confirmed=payload["confirmed"],
                one_off_confirmed=payload.get("oneOffConfirmed", False), command_id=command_id)
        if action == "choices":
            _strict(payload, ("identity", "source"))
            return (portal.one_way_cover_choices if cover else portal.exchange_choices)(payload["identity"], payload["source"])
        fields = ("identity", "source", "recipient" if cover else "target", "expectedVersion")
        _strict(payload, fields if action == "preview" else (*fields, "fingerprint", "reason", "confirmed"),
            ("oneOffConfirmed",) if action == "submit" and not cover else ())
        args = (payload["identity"], payload["source"], payload["recipient"] if cover else payload["target"])
        kwargs = {"expected_version": payload["expectedVersion"]}
        if action == "preview":
            return (portal.preview_one_way_cover if cover else portal.preview_exchange)(*args, **kwargs)
        return (portal.submit_one_way_cover if cover else portal.submit_exchange)(*args, **kwargs,
            preview_fingerprint=payload["fingerprint"], request_reason=payload["reason"], confirmed=payload["confirmed"],
            command_id=command_id, **({} if cover else {"one_off_confirmed": payload.get("oneOffConfirmed", False)}))
    if operation == "sa.reader.preview":
        _strict(payload, ("action",))
        row = next(row for row in portal.teacher_readers().directory() if row["id"] == workspace.fixture["readerId"])
        return portal.teacher_readers().preview(row["id"], expected_version=row["version"], action=payload["action"],
            name=row["name"], email=row["email"], target_account_id=row["account_id"], reason="Local fictional Demo access decision")
    if operation == "sa.reader.apply":
        _strict(payload, ("review", "fingerprint", "confirmed"))
        if payload["review"].get("readerId") != workspace.fixture["readerId"]:
            raise DemoUnavailable("Select this context's fictional teacher only.")
        return portal.teacher_readers().apply(review=payload["review"], fingerprint=payload["fingerprint"],
            confirmed=payload["confirmed"], command_id=command_id)
    if operation == "workspace.clock.advance":
        _strict(payload, ("minutes",))
        minutes = payload["minutes"]
        if type(minutes) is not int or not 1 <= minutes <= 24 * 60:
            raise ValueError("Choose an explicit forward clock step of at most one fictional day.")
        proposed = workspace.scenario + timedelta(minutes=minutes)
        if proposed - workspace.fixture["scenarioStart"] > timedelta(weeks=registry.limits.maximum_weeks):
            raise DemoCapacityError("The fictional clock cannot leave the bounded scenario.")
        workspace.scenario = proposed
        return {"scenarioTimeUtc": proposed.isoformat() + "Z", "ttlChanged": False, "productionClockChanged": False}
    if operation.startswith("workspace.import."):
        _strict(payload, ("text", "choices") if operation.endswith("preview") else
            ("text", "choices", "fingerprint", "confirmed"))
        if operation.endswith("preview"):
            return _import(registry, workspace, payload)[1]
        if payload["confirmed"] is not True:
            raise ValueError("Explicitly confirm the original directory import.")
        from nicegui_app.persistence.models import OperationCommandRecord
        with workspace.workflow._session() as session:
            existing = session.get(OperationCommandRecord, command_id) is not None
        rows, review = _import(registry, workspace, payload, review_required=not existing)
        if review is not None and review["fingerprint"] != payload["fingerprint"]:
            raise ValueError("Review and confirm the exact directory identities.")
        # Existing writer verifies the complete original payload and actor before
        # replay; current capacity or a new mapping cannot block its receipt.
        from nicegui_app.services.directory_import import _ImportObservation, _import_payload, _observe_import_call
        kwargs = {"command_id": command_id, "identity_choices": payload["choices"], "identity_fingerprint": payload["fingerprint"]}
        observation = _ImportObservation(command_id, _import_payload(rows, payload["choices"], payload["fingerprint"]))
        _observe_import_call(workspace.fixture["operator"], rows, kwargs, observation)
        if observation.outcome.evidence != "committed" or observation.outcome.receipt is None:
            raise RuntimeError("Directory import did not provide an authoritative receipt.")
        return observation.outcome.receipt
    raise DemoUnavailable("Unsupported Demo operation.")
