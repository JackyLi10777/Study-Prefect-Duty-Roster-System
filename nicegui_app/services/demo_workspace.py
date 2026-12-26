"""Independent bounded local Demo; no Product singleton, old database or provider fallback."""
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import threading
import time
from uuid import uuid4

from nicegui_app.demo_contract import (DemoLocalBinding, DemoLimits, DemoLease, DemoUnavailable,
    DemoCapacityError, DemoTakeoverRequired, DemoCleanupPending, OWNER, ROLES, physical_path)
from nicegui_app.services.guest_workspace import GuestSnapshotCodec, GuestSnapshotError
from nicegui_app.services.roster_workflow import RosterWorkflow
from nicegui_app.services.command_outcome import CommandOutcome, failure_outcome

_CALL = ContextVar("service_weave_local_demo_call", default=None)
_ROOT_MARKER = "DEMO_ROOT.json"
_CONTEXT_MARKER = "DEMO_CONTEXT.json"


@dataclass
class _Workspace:
    identity: str
    owner: str = field(repr=False)
    directory: Path
    client_id: str
    expires_at: float
    scenario: datetime
    generation: int = 1
    write_order: int = 0
    role: str = "head"
    running: bool = False
    seeding: bool = True
    stopped: bool = False
    cleanup_complete: bool = False
    workflow: object = None
    portals: dict = field(default_factory=dict)
    fixture: dict = field(default_factory=dict)
    drafts: dict = field(default_factory=dict)


class _DemoWorkflow(RosterWorkflow):
    """Same transaction owners; guard the lease again at actual write/audit boundaries."""
    def __init__(self, workspace, guard):
        self._demo_workspace, self._demo_guard = workspace, guard
        super().__init__(database_path=workspace.directory / "sandbox.sqlite3",
            backup_dir=workspace.directory / "backups", seed_path=None, notification_smtp_policy=None)

    def _require_synthetic_context(self, context_id, *, bootstrap=False):
        if context_id != self._demo_workspace.identity or (bootstrap and not self._demo_workspace.seeding):
            raise DemoUnavailable("This workflow is not in its fresh synthetic bootstrap.")
        self._demo_guard()

    def _require_synthetic_role(self, context_id, role):
        self._require_synthetic_context(context_id)
        if not self._demo_workspace.seeding:
            lease = _CALL.get()
            if type(lease) is not DemoLease or lease.role != role:
                raise DemoUnavailable("This synthetic role does not own the callback.")

    def _synthetic_reader_reauthentication(self, session, reader, principal):
        # Changing to the administrator and back issues a different lease.
        # The previous teacher generation can no longer enter this workflow.
        self._require_synthetic_role(self._demo_workspace.identity, "teacher")
        return principal == self._demo_workspace.fixture["principals"]["teacher"]

    def _now(self):
        workspace = self._demo_workspace
        return workspace.scenario + timedelta(microseconds=workspace.write_order)

    def _assert_business_write_admitted(self, *args, **kwargs):
        self._demo_guard()
        return super()._assert_business_write_admitted(*args, **kwargs)

    def _audit(self, *args, **kwargs):
        self._demo_guard()
        return super()._audit(*args, **kwargs)


class DemoRegistry:
    def __init__(self, root: Path, *, binding: DemoLocalBinding, limits=DemoLimits(),
                 monotonic=time.monotonic, wall_clock=time.time,
                 scenario_start=datetime(2026, 11, 2, 7, 0), owner_guard=None):
        if type(binding) is not DemoLocalBinding or type(limits) is not DemoLimits:
            raise ValueError("Typed local Demo binding and limits are required.")
        if (type(scenario_start) is not datetime or scenario_start.tzinfo is not None
                or scenario_start.year != 2026 or scenario_start.weekday() != 0):
            raise ValueError("Use the explicit fictional 2026 Monday scenario clock.")
        if os.environ.get("MEMBER_ACCESS_ENABLED") != "1":
            raise DemoUnavailable("Demo requires the admitted local Member application; no auth fallback.")
        self.root, self.binding, self.limits = binding.validate(root), binding, limits
        self._monotonic, self._wall_clock = monotonic, wall_clock
        if owner_guard is not None and not callable(owner_guard):
            raise ValueError("Local owner guard must be callable.")
        self._owner_guard = owner_guard
        self._scenario_start = scenario_start
        self._condition = threading.Condition(threading.RLock())
        self._contexts, self._owners = {}, {}
        self._queue = deque()
        self._running = 0
        self._halted = threading.Event()
        self.cleanup_observations = deque(maxlen=32)
        if not self.root.exists():
            self.root.mkdir(parents=False)
        if not tuple(self.root.iterdir()):
            with (self.root / _ROOT_MARKER).open("x", encoding="utf-8") as marker:
                marker.write(json.dumps({"schema": 1, "profile": "local-delivery", "storageId": uuid4().hex}))
        physical_path(self.root)
        marker = physical_path(self.root / _ROOT_MARKER)
        if marker.is_symlink() or not marker.is_file() or marker.stat().st_size > 256:
            raise DemoUnavailable("Demo root ownership marker unavailable.")
        value = json.loads(marker.read_text(encoding="utf-8"))
        if (type(value) is not dict or set(value) != {"schema", "profile", "storageId"}
                or value["schema"] != 1 or value["profile"] != "local-delivery"
                or not re.fullmatch("[0-9a-f]{32}", value["storageId"])):
            raise DemoUnavailable("Demo root identity does not match.")
        children = tuple(self.root.iterdir())
        if len(children) > 9 or any(p.name != _ROOT_MARKER and not re.fullmatch("boot-[0-9a-f]{32}", p.name) for p in children):
            raise DemoUnavailable("Unknown or excessive retained Demo boot artifacts; review cleanup.")
        self.boot_id = uuid4().hex
        self.boot_root = self.root / ("boot-" + self.boot_id)
        self.boot_root.mkdir()
        self._codec = GuestSnapshotCodec(secrets.token_bytes(32), boot_id=self.boot_id,
            ttl_seconds=limits.ttl_seconds, clock=lambda: int(self._wall_clock()))

    @staticmethod
    def new_owner():
        return secrets.token_hex(32)

    @staticmethod
    def _owner(owner):
        if type(owner) is not str or OWNER.fullmatch(owner) is None:
            raise DemoUnavailable("Demo owner binding unavailable.")

    @staticmethod
    def _client(client_id):
        if type(client_id) is not str or not 1 <= len(client_id) <= 128 or any(ord(c) < 33 for c in client_id):
            raise DemoUnavailable("Demo client binding unavailable.")

    def _context_guard(self, workspace):
        with self._condition:
            if (self._halted.is_set() or workspace.stopped or self._contexts.get(workspace.identity) is not workspace
                    or self._monotonic() >= workspace.expires_at):
                raise DemoUnavailable("Demo stopped or expired; no further access is permitted.")
            physical_path(workspace.directory)
            if workspace.seeding:
                if self._owner_guard is not None:
                    self._owner_guard(workspace.owner)
                if _CALL.get() != (self, workspace.identity, "seed"):
                    raise DemoUnavailable("Demo bootstrap is not owned by this context.")
            else:
                lease = _CALL.get()
                if self._require(lease) is not workspace:
                    raise DemoUnavailable("Captured callback belongs to another Demo context.")

    def _issue(self, workspace):
        remaining = int(workspace.expires_at - self._monotonic())
        if remaining < 1:
            raise DemoUnavailable("Demo expired.")
        ticket = self._codec.seal(session_id=workspace.owner, workspace_id=workspace.identity,
            tab_id=workspace.client_id, revision=workspace.generation,
            state={"role": workspace.role, "context": "independent-demo"},
            expires_at=int(self._wall_clock()) + remaining)
        return DemoLease(workspace.identity, workspace.generation, workspace.role,
            workspace.client_id, workspace.owner, ticket)

    def _require(self, lease):
        if type(lease) is not DemoLease:
            raise DemoUnavailable("A captured Demo lease is required.")
        workspace = self._contexts.get(lease.context_id)
        if (self._halted.is_set() or workspace is None or workspace.stopped
                or workspace.owner != lease.owner or workspace.client_id != lease.client_id
                or workspace.generation != lease.generation or workspace.role != lease.role
                or self._monotonic() >= workspace.expires_at):
            raise DemoUnavailable("Demo ownership, role, generation or lifetime changed.")
        if self._owner_guard is not None:
            self._owner_guard(workspace.owner)
        try:
            proof = self._codec.open(lease.ticket, expected_session_id=lease.owner,
                expected_workspace_id=lease.context_id, expected_tab_id=lease.client_id,
                minimum_revision=lease.generation)
        except GuestSnapshotError as error:
            raise DemoUnavailable("Demo lease is not from this active boot.") from error
        if proof.revision != lease.generation or proof.state != {"role": lease.role, "context": "independent-demo"}:
            raise DemoUnavailable("Demo role ticket differs from its captured lease.")
        return workspace

    def alive(self, lease):
        try:
            with self._condition:
                self._require(lease)
            return True
        except PermissionError:
            return False

    def open(self, owner, client_id):
        self._owner(owner)
        self._client(client_id)
        with self._condition:
            if self._owner_guard is not None:
                self._owner_guard(owner)
            self.expire()
            if self._halted.is_set():
                raise DemoUnavailable("Demo is stopped for this application boot.")
            prior = self._contexts.get(self._owners.get(owner))
            if prior is not None and prior.stopped:
                self._purge(prior)
                if not prior.cleanup_complete:
                    raise DemoCleanupPending("Previous context cleanup is incomplete.")
            elif prior is not None:
                if prior.client_id != client_id:
                    raise DemoTakeoverRequired(prior.identity, prior.generation)
                return self._issue(prior)
            if len(self._contexts) >= self.limits.maximum_contexts:
                raise DemoCapacityError("Demo capacity is full; existing contexts remain unchanged.")
            identity = uuid4().hex
            directory = self.boot_root / identity
            directory.mkdir()
            workspace = _Workspace(identity, owner, directory, client_id,
                self._monotonic() + self.limits.ttl_seconds, self._scenario_start)
            (directory / _CONTEXT_MARKER).write_text(json.dumps({"schema": 1, "boot": self.boot_id,
                "context": identity, "ownerDigest": hashlib.sha256(owner.encode()).hexdigest(), "synthetic": True}), encoding="utf-8")
            self._contexts[identity] = workspace
            self._owners[owner] = identity
            token = _CALL.set((self, identity, "seed"))
            try:
                workspace.workflow = _DemoWorkflow(workspace, lambda: self._context_guard(workspace))
                workspace.workflow.bootstrap()
                from nicegui_app.services.demo_workflows import seed
                seed(self, workspace)
                workspace.seeding = False
                return self._issue(workspace)
            except Exception:
                workspace.stopped = True
                self._purge(workspace)
                raise
            finally:
                _CALL.reset(token)

    def takeover(self, owner, client_id, *, expected):
        self._owner(owner)
        self._client(client_id)
        with self._condition:
            if self._owner_guard is not None:
                self._owner_guard(owner)
            workspace = self._contexts.get(self._owners.get(owner))
            if workspace is None or workspace.owner != owner or workspace.stopped or self._monotonic() >= workspace.expires_at:
                raise DemoUnavailable("No active context belongs to this owner.")
            if expected != (workspace.identity, workspace.generation):
                raise DemoUnavailable("The offered Demo has since changed.")
            if workspace.running:
                raise DemoCapacityError("Wait for the current action to settle before takeover.")
            workspace.generation += 1
            workspace.client_id, workspace.role = client_id, "head"
            self._condition.notify_all()
            return self._issue(workspace)

    def select_role(self, lease, role):
        if type(role) is not str or role not in ROLES:
            raise DemoUnavailable("Choose an explicit Demo role.")
        with self._condition:
            workspace = self._require(lease)
            if workspace.running:
                raise DemoCapacityError("Wait for the current action before changing role.")
            workspace.generation += 1
            workspace.role = role
            self._condition.notify_all()
            return self._issue(workspace)

    @contextmanager
    def _admitted(self, lease):
        ticket = object()
        end = self._monotonic() + self.limits.queue_deadline_seconds
        with self._condition:
            workspace = self._require(lease)
            if len(self._queue) >= self.limits.maximum_waiting:
                raise DemoCapacityError("The bounded Demo queue is full.")
            self._queue.append(ticket)
            self._condition.notify_all()
            try:
                while True:
                    self._require(lease)
                    if (self._queue[0] is ticket and not workspace.running
                            and self._running < self.limits.maximum_running):
                        self._queue.popleft()
                        workspace.running = True
                        self._running += 1
                        break
                    remaining = end - self._monotonic()
                    if remaining <= 0:
                        raise DemoCapacityError("Demo queue deadline expired without dispatch.")
                    self._condition.wait(remaining)
            except BaseException:
                if ticket in self._queue:
                    self._queue.remove(ticket)
                self._condition.notify_all()
                raise
        token = _CALL.set(lease)
        try:
            yield workspace
        finally:
            _CALL.reset(token)
            with self._condition:
                workspace.running = False
                self._running -= 1
                if workspace.stopped or self._monotonic() >= workspace.expires_at:
                    workspace.stopped = True
                    self._purge(workspace)
                self._condition.notify_all()

    def call(self, lease, operation, payload=None, *, command_id=None):
        from nicegui_app.services.demo_workflows import invoke, write_operation
        from roster_core.command_identity import normalize_command_id
        dispatched = False
        writing = False
        try:
            if type(operation) is not str or (payload is not None and type(payload) is not dict):
                raise ValueError("Choose a fixed Demo operation and structured input.")
            payload = json.loads(json.dumps(payload or {}, allow_nan=False))
            if len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > self.limits.maximum_import_bytes + 4096:
                raise DemoCapacityError("Demo input exceeds its bounded size.")
            writing = write_operation(operation)
            if writing:
                command_id = normalize_command_id(command_id)
            elif command_id is not None:
                raise ValueError("Read operations do not accept command identities.")
            with self._admitted(lease) as workspace:
                self._storage_bound(workspace)
                if writing:
                    # Separate consecutive commands in frozen scenario time. Otherwise
                    # newest-first requests and notices sort by random ID on ties.
                    workspace.write_order += 1
                dispatched = True
                try:
                    result = invoke(self, workspace, lease, operation, payload, command_id)
                except Exception as error:
                    proof = failure_outcome(error)
                    if proof.receipt is not None:
                        bound = self._bind_receipt(lease, operation, proof.receipt, command_id)
                        error._command_outcome = CommandOutcome(proof.evidence, bound)
                    raise
                if writing:
                    result = self._bind_receipt(lease, operation, result, command_id)
                try:
                    with self._condition:
                        self._require(lease)
                    self._storage_bound(workspace)
                except Exception as error:
                    if writing:
                        error._command_outcome = CommandOutcome("committed", result)
                    raise
                return result
        except Exception as error:
            if not dispatched:
                error._command_outcome = CommandOutcome("not_started")
            raise

    @staticmethod
    def _bind_receipt(lease, operation, receipt, command_id):
        from roster_core.command_backup_policy import receipt_backup_valid
        if (type(receipt) is not dict or not receipt_backup_valid(receipt)
                or receipt.get("commandId") != command_id or type(receipt.get("replayed")) is not bool):
            raise ValueError("Demo writer did not provide its authoritative command receipt.")
        return {**receipt, "demoBinding": {"contextId": lease.context_id, "generation": lease.generation,
            "role": lease.role, "operation": operation}}

    def _storage_bound(self, workspace):
        physical_path(workspace.directory)
        total = 0
        for suffix in ("", "-wal", "-shm", "-journal"):
            p = workspace.directory / ("sandbox.sqlite3" + suffix)
            if p.exists() or p.is_symlink() or getattr(p, "is_junction", lambda: False)():
                physical_path(p)
                if not p.is_file():
                    raise DemoUnavailable("Unexpected Demo database path type.")
                total += p.stat().st_size
        if total > self.limits.maximum_database_bytes:
            workspace.stopped = True
            raise DemoCapacityError("Demo storage capacity reached; context closed for cleanup.")

    def describe(self, lease):
        with self._condition:
            workspace = self._require(lease)
            return {"contextId": workspace.identity, "generation": workspace.generation, "role": workspace.role,
                "scenarioTimeUtc": workspace.scenario.isoformat() + "Z", "fictional": True,
                "remainingSeconds": max(0, int(workspace.expires_at - self._monotonic())),
                "running": self._running, "waiting": len(self._queue), "externalDelivery": False}


    def capture_and_close_for_local_acceptance(self, destination: Path, nonce: str):
        """Trusted HostOps only: retain verified synthetic proof before owned purge.

        The fixed installed HostOps owner first verifies its current SA and MAC.
        No HTTP/Demo callback exposes this method or accepts an evidence path.
        Each original context retains its own lease and owner during the copy;
        HostOps authority never becomes a replacement Demo role.
        """
        from scripts.windows_local_release import verify_local_application_contract
        from scripts.local_installed_contract import CONTRACT_PATH
        contract = verify_local_application_contract(CONTRACT_PATH)
        if type(nonce) is not str or re.fullmatch(r"[0-9a-f]{32}", nonce) is None:
            raise DemoUnavailable("Use the original fixed HostOps nonce.")
        expected = Path(contract["supportDirectory"]) / "local-operations" / nonce / "demo"
        if (physical_path(Path(destination)) != physical_path(expected)
                or physical_path(Path(contract["demoRoot"])) != self.root
                or Path(contract["databasePath"]) != self.binding.application_database
                or Path(contract["backupDirectory"]) != self.binding.application_backups
                or Path(contract["logDirectory"]) != self.binding.application_logs
                or self._owner_guard is None):
            raise DemoUnavailable("Installed Demo evidence ownership differs.")
        destination = physical_path(expected)
        if not destination.parent.is_dir() or destination.exists():
            raise DemoUnavailable("Retain existing/partial Demo evidence; do not retry over it.")
        with self._condition:
            if (self._halted.is_set() or self._running or self._queue
                    or len(self._contexts) > self.limits.maximum_contexts):
                raise DemoUnavailable("Demo evidence requires idle, bounded current contexts.")
            workspaces = tuple(self._contexts.values())
            leases = []
            for workspace in workspaces:
                if workspace.running or workspace.stopped or workspace.seeding:
                    raise DemoUnavailable("A Demo context is not ready for a closed checkpoint.")
                lease = self._issue(workspace)
                self._require(lease)
                backups = physical_path(workspace.directory / "backups")
                if backups.exists() and (not backups.is_dir() or tuple(backups.iterdir())):
                    raise DemoUnavailable("Unknown Demo recovery material must be retained.")
                leases.append((workspace, lease))
            destination.mkdir()
            rows = []
            for workspace, lease in leases:
                self._require(lease)
                self._storage_bound(workspace)
                token = _CALL.set(lease)
                try:
                    snapshot = physical_path(workspace.workflow.create_verified_maintenance_backup(
                        purpose="candidate_readiness"))
                    manifest = physical_path(snapshot.with_suffix(".manifest.json"))
                    verified = workspace.workflow.verify_backup(snapshot)
                    if (verified.get("valid") is not True or verified.get("integrity") != "ok"
                            or snapshot.parent != workspace.directory / "backups"):
                        raise DemoUnavailable("Actual Demo recovery snapshot did not verify.")
                    raw, manifest_raw = snapshot.read_bytes(), manifest.read_bytes()
                    if (len(raw) > self.limits.maximum_database_bytes or len(manifest_raw) > 65536
                            or hashlib.sha256(raw).hexdigest() != verified.get("sha256")):
                        raise DemoUnavailable("Demo recovery evidence changed or exceeded its bound.")
                    copied = physical_path(destination / (workspace.identity + ".sqlite3"))
                    copied_manifest = copied.with_suffix(".manifest.json")
                    for target, content in ((copied, raw), (copied_manifest, manifest_raw)):
                        with target.open("xb") as stream:
                            stream.write(content)
                            stream.flush()
                            os.fsync(stream.fileno())
                        physical_path(target)
                        if target.read_bytes() != content:
                            raise DemoUnavailable("Demo evidence copy verification failed.")
                    checked = workspace.workflow.verify_backup(copied)
                    if checked.get("valid") is not True or checked.get("sha256") != verified["sha256"]:
                        raise DemoUnavailable("Copied Demo snapshot failed existing recovery verification.")
                    self._require(lease)
                    fixture = workspace.fixture
                    row = {"contextId": workspace.identity, "generation": lease.generation,
                        "role": lease.role, "ownerDigest": hashlib.sha256(workspace.owner.encode()).hexdigest(),
                        "scenarioTimeUtc": workspace.scenario.isoformat() + "Z",
                        "fixture": {name: fixture[name] for name in
                            ("accountIds", "personIds", "readerId", "teacherEmail", "yearStart")},
                        "protection": {"path": str(copied), "sha256": verified["sha256"], "bytes": len(raw),
                            "manifest": str(copied_manifest), "manifestSha256": hashlib.sha256(manifest_raw).hexdigest(),
                            "manifestBytes": len(manifest_raw), "revision": verified["schemaRevision"],
                            "purpose": "candidate_readiness"}}
                    # Remove only this generated internal pair, after verifying its
                    # exact immutable copy. The ordinary purge refuses other files.
                    if snapshot.read_bytes() != raw or manifest.read_bytes() != manifest_raw:
                        raise DemoUnavailable("Original Demo recovery material changed; retain it.")
                    snapshot.unlink()
                    manifest.unlink()
                finally:
                    _CALL.reset(token)
                workspace.stopped = True
                workspace.generation += 1
                self._purge(workspace)
                if not workspace.cleanup_complete:
                    raise DemoUnavailable("Demo copy exists but original cleanup is incomplete.")
                rows.append({**row, "closedGeneration": workspace.generation,
                    "stopped": True, "cleanupComplete": True})
            value = {"schema": "service-weave.local-demo-checkpoint/1", "nonce": nonce,
                "bootId": self.boot_id, "contexts": rows, "running": 0, "waiting": 0,
                "retainedContexts": len(self._contexts), "allCapturedContextsClosed": True,
                "evidenceRetained": True, "allCopiesPurged": False}
            with (destination / "manifest.json").open("x", encoding="utf-8") as stream:
                json.dump(value, stream, ensure_ascii=False, sort_keys=True, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            return {**value, "manifest": str(destination / "manifest.json"),
                "manifestSha256": hashlib.sha256((destination / "manifest.json").read_bytes()).hexdigest()}

    def reset(self, lease):
        with self._condition:
            workspace = self._require(lease)
            if workspace.running:
                raise DemoCapacityError("Wait for the current action to settle before reset.")
            owner, client = workspace.owner, workspace.client_id
            workspace.stopped = True
            self._purge(workspace)
            if not workspace.cleanup_complete:
                raise DemoCleanupPending("Reset refused because cleanup is incomplete.")
            return self.open(owner, client)

    def stop_context(self, lease):
        with self._condition:
            workspace = self._require(lease)
            workspace.stopped = True
            workspace.generation += 1
            if not workspace.running:
                self._purge(workspace)
            self._condition.notify_all()
            return {"stopped": True, "cleanupComplete": workspace.cleanup_complete}

    def stop_owner(self, owner):
        """Existing local provider's security cleanup, after its durable revoke.

        Do not require positive owner authority here: revocation deliberately
        removed it. Caller supplies its purpose-derived owner, never a context
        path or a school permission. No HTTP route accepts this input.
        """
        self._owner(owner)
        with self._condition:
            workspace = self._contexts.get(self._owners.get(owner))
            if workspace is None:
                return {"stopped": True, "cleanupComplete": True}
            workspace.stopped = True
            workspace.generation += 1
            if not workspace.running:
                self._purge(workspace)
            self._condition.notify_all()
            return {"stopped": True, "cleanupComplete": workspace.cleanup_complete}

    def expire(self):
        with self._condition:
            for workspace in tuple(self._contexts.values()):
                if self._monotonic() >= workspace.expires_at:
                    workspace.stopped = True
                    if not workspace.running:
                        self._purge(workspace)
            self._condition.notify_all()

    def emergency_stop(self):
        self._halted.set()
        with self._condition:
            for workspace in tuple(self._contexts.values()):
                workspace.stopped = True
                workspace.generation += 1
                if not workspace.running:
                    self._purge(workspace)
            self._condition.notify_all()

    def close(self, *, deadline_seconds=5):
        if type(deadline_seconds) not in (int, float) or not 0 < deadline_seconds <= 10:
            raise ValueError("Choose a bounded cleanup deadline.")
        self.emergency_stop()
        end = self._monotonic() + deadline_seconds
        with self._condition:
            while self._running or self._queue:
                remaining = end - self._monotonic()
                if remaining <= 0:
                    break
                self._condition.wait(remaining)
            complete = not self._contexts and self._running == 0 and not self._queue
            if complete and self.boot_root.exists():
                physical_path(self.boot_root).rmdir()
            return {"closed": True, "cleanupComplete": complete, "running": self._running,
                "waiting": len(self._queue), "retainedContexts": len(self._contexts)}

    def _purge(self, workspace):
        if workspace.running:
            return
        try:
            if workspace.workflow is not None:
                workspace.workflow._dispose_database_connections()
            directory = physical_path(workspace.directory)
            if directory.parent != self.boot_root or directory.name != workspace.identity:
                raise DemoUnavailable("Demo cleanup target escaped ownership.")
            original = directory.stat()
            marker = physical_path(directory / _CONTEXT_MARKER)
            if not marker.is_file() or marker.stat().st_size > 1024:
                raise DemoUnavailable("Demo cleanup marker is unavailable.")
            marker_bytes = marker.read_bytes()
            value = json.loads(marker_bytes.decode("utf-8"))
            if value != {"schema": 1, "boot": self.boot_id, "context": workspace.identity,
                    "ownerDigest": hashlib.sha256(workspace.owner.encode()).hexdigest(), "synthetic": True}:
                raise DemoUnavailable("Demo cleanup ownership evidence changed.")
            allowed = {_CONTEXT_MARKER, "sandbox.sqlite3", "sandbox.sqlite3-wal", "sandbox.sqlite3-shm", "sandbox.sqlite3-journal",
                ".sandbox.sqlite3.serialized-operations.sqlite3", ".sandbox.sqlite3.calculation.sqlite3"}
            entries = tuple(directory.iterdir())
            if len(entries) > 16:
                raise DemoUnavailable("Unexpected Demo cleanup inventory.")
            directories = []
            for p in entries:
                physical_path(p)
                if p.name in allowed and p.is_file():
                    continue
                if p.name in {"backups", ".sandbox.sqlite3.operations"} and p.is_dir() and not tuple(p.iterdir()):
                    directories.append(p)
                    continue
                raise DemoUnavailable("Unknown Demo artifact retained; cleanup refused.")
            # A transient sharing violation must leave ownership verifiable on retry.
            for p in entries:
                if p != marker and p not in directories:
                    p.unlink()
            for p in directories:
                p.rmdir()
            marker.unlink()
            try:
                directory.rmdir()
            except OSError:
                # Restore proof only in the same empty directory, never over another file.
                if os.path.samestat(original, physical_path(directory).stat()) and not any(directory.iterdir()):
                    with marker.open("xb") as stream:
                        stream.write(marker_bytes)
                raise
            workspace.cleanup_complete = True
            self._contexts.pop(workspace.identity, None)
            if self._owners.get(workspace.owner) == workspace.identity:
                self._owners.pop(workspace.owner, None)
            self.cleanup_observations.append({"contextId": workspace.identity, "cleanupComplete": True})
        except Exception as error:
            workspace.cleanup_complete = False
            self.cleanup_observations.append({"contextId": workspace.identity, "cleanupComplete": False,
                "errorType": type(error).__name__})
