"""Small page-owned dated editor; database versions and retries remain server-owned."""
from dataclasses import dataclass, field
from uuid import uuid4

from roster_core.schedule_draft import stage_draft
from roster_core.dated_draft import canonical_locks, DraftLockError
from nicegui_app.services.dated_draft_types import DatedDraftSnapshot
from nicegui_app.services.workflow_types import WorkflowError


@dataclass
class DatedEditor:
    snapshot: DatedDraftSnapshot
    pending: dict = field(default_factory=dict)
    generation: int = 0
    saving: bool = False
    recovery_pending: bool = False
    _undo: list = field(default_factory=list)
    _redo: list = field(default_factory=list)
    _intent: tuple | None = None
    _candidate_people: dict = field(default_factory=dict)
    _locks: tuple | None = None

    @property
    def locks(self):
        return self.snapshot.draft.locks if self._locks is None else self._locks

    @property
    def changed_keys(self):
        return set(self.pending) | (set(self.locks) ^ set(self.snapshot.draft.locks))

    @property
    def dirty(self):
        return bool(self.changed_keys)

    @property
    def preview(self):
        return self._apply(self.pending) if self.dirty else self.snapshot.draft

    def _apply(self, changes, *, candidates=None, locks=None):
        people = {person.id: person for person in self.snapshot.draft.people}
        people.update(self._candidate_people if candidates is None else candidates)
        return stage_draft(self.snapshot.draft, changes, people=tuple(sorted(people.values(), key=lambda person: person.id)),
                          locks=self.locks if locks is None else locks)

    def stage_lock(self, key, locked):
        if type(locked) is not bool:
            raise WorkflowError("Choose whether to lock or unlock the assignment.")
        keys = set(self.locks)
        keys.add(key) if locked else keys.discard(key)
        self.stage_changes({}, locks=canonical_locks(tuple(keys)))

    def _remember(self):
        self._undo.append((dict(self.pending), self._locks))
        self._undo = self._undo[-50:]
        self._redo.clear()

    def stage(self, key, identity, *, candidate=None):
        self.stage_changes({key: identity}, candidates=(() if candidate is None else (candidate,)))

    def prepare_changes(self, changes, *, candidates=(), locks=None):
        """Resolve a complete proposal without changing this editor."""
        if self.saving or self.recovery_pending:
            raise WorkflowError("Wait for the current save or repair its backup before editing.")
        proposal = dict(self.pending)
        originals = {cell.key: cell for cell in self.snapshot.draft.cells}
        directory = dict(self._candidate_people)
        preview = {cell.key: cell for cell in self.preview.cells} if changes else {}
        for key, identity in changes.items():
            if key not in originals:
                raise WorkflowError("The selected seat is not part of this roster.")
            if key in self.locks and preview[key].prefect_id != identity:
                raise DraftLockError("Unlock the assignment before changing it.")
            if originals[key].prefect_id == identity:
                proposal.pop(key, None)
            else:
                proposal[key] = identity
        for candidate in candidates:
            if candidate.id not in changes.values():
                raise WorkflowError("The returned candidate does not match this choice.")
            directory[candidate.id] = candidate
        proposed_locks = self.locks if locks is None else canonical_locks(locks)
        return proposal, proposed_locks, directory

    def stage_changes(self, changes, *, candidates=(), locks=None):
        """Validate all edits and record one undo boundary together."""
        proposal, proposed_locks, directory = self.prepare_changes(changes, candidates=candidates, locks=locks)
        self._apply(proposal, candidates=directory, locks=proposed_locks)
        if proposal == self.pending and proposed_locks == self.locks:
            return
        self._remember()
        self._candidate_people = directory
        self.pending = proposal
        self._locks = proposed_locks if proposed_locks != self.snapshot.draft.locks else None
        self._intent = None
        self.generation += 1

    def undo(self):
        if self.saving or self.recovery_pending or not self._undo:
            return
        self._redo.append((dict(self.pending), self._locks))
        self.pending, self._locks = self._undo.pop()
        self._intent = None
        self.generation += 1

    def redo(self):
        if self.saving or self.recovery_pending or not self._redo:
            return
        self._undo.append((dict(self.pending), self._locks))
        self.pending, self._locks = self._redo.pop()
        self._intent = None
        self.generation += 1

    def prepare_save(self):
        if self.saving or self.recovery_pending or not self.dirty:
            raise WorkflowError("There is no available unsaved change.")
        if self._intent is None:
            self._intent = (f"dated-edit:{uuid4().hex}", self.snapshot.version, dict(self.pending), self.locks)
        self.saving = True
        return self._intent

    def review_rebase(self, latest, *, keep_saved=()):
        """Build a validated local proposal on a newer base, without saving either.

        Only local assignment/lock deltas are carried forward. Unrelated remote
        edits and locks survive; obsolete candidate objects and undo frames do not.
        """
        if self.saving or self.recovery_pending:
            raise WorkflowError("Wait for the current save or repair its backup before reviewing.")
        if (latest.schedule_id != self.snapshot.schedule_id
                or latest.version <= self.snapshot.version
                or type(latest.draft) is not type(self.snapshot.draft)):
            raise WorkflowError("Review a newer version of this same draft.")
        if not self.changed_keys <= {cell.key for cell in latest.draft.cells}:
            raise WorkflowError("An edited seat was removed; resolve that local edit first.")
        # Keep an assignment and its lock together. A mixed choice still has to
        # pass the same whole-draft validation as every other edit.
        keep_saved = set(keep_saved)
        if not keep_saved <= self.changed_keys:
            raise WorkflowError("Review only seats edited on this page.")
        proposal = DatedEditor(latest)
        removed = set(self.snapshot.draft.locks) - set(self.locks) - keep_saved
        added = set(self.locks) - set(self.snapshot.draft.locks) - keep_saved
        for key in canonical_locks(tuple(removed)):
            proposal.stage_lock(key, False)
        proposal.stage_changes({k: v for k, v in self.pending.items() if k not in keep_saved})
        for key in canonical_locks(tuple(added)):
            proposal.stage_lock(key, True)
        return proposal

    def accept_rebase(self, latest, *, expected_generation, keep_saved=()):
        if expected_generation != self.generation:
            raise WorkflowError("Local changes changed during review; review again.")
        proposal = self.review_rebase(latest, keep_saved=keep_saved)
        self.snapshot = latest
        self.pending = dict(proposal.pending)
        self._locks = proposal._locks
        self._candidate_people.clear()
        self._intent = None
        # The old undo stack belongs to the old base. One undo removes this
        # complete local merge without undoing someone else's saved changes.
        self._undo = [({}, None)] if proposal.dirty else []
        self._redo.clear()
        self.generation += 1

    def finish(self, result):
        self.saving = False
        if result is None:
            return  # Retain both intent and input; retry uses the same command.
        self.snapshot = result.snapshot
        self.pending.clear()
        self._locks = None
        self._undo.clear()
        self._redo.clear()
        self._intent = None
        self.recovery_pending = result.backup_status == "pending"
        self._candidate_people.clear()
        self.generation += 1
