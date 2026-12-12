"""Session choice for the one operational Study Prefects workspace."""
from dataclasses import dataclass
from datetime import datetime, timezone
from threading import RLock
from uuid import uuid4

from nicegui_app.services.directory_identity import school_year_fields
from nicegui_app.services.member_authorization import member_business_time, resolve_actor


@dataclass(frozen=True)
class StudySelection:
    year: int | None
    account: str
    identity: str
    grant_version: int
    token: str
    expires: datetime


_selections = {}
_lock = RLock()


class StudyWorkScope:
    def __init__(self, workflow, principal):
        self.key = workflow, principal.session_id, principal.subject
        with _lock:
            self.binding = _selections.get(self.key)

    @property
    def selection(self):
        return self.binding if self.binding and self.binding.year is not None else None

    def require_current(self):
        with _lock:
            if _selections.get(self.key) != self.binding:
                raise PermissionError("The selected workspace changed. Reopen it before continuing.")

    def change(self, selection):
        with _lock:
            self.require_current()
            now = datetime.now(timezone.utc)
            for key in [key for key, old in _selections.items() if old.expires <= now]:
                del _selections[key]
            _selections[self.key] = selection


class StudyWorkAccess:
    @property
    def study_scope_token(self):
        binding = self._study_scope.binding
        return binding.token if binding else None

    @staticmethod
    def _study_year(session):
        return school_year_fields(member_business_time(session).membership_date)["year_start"]

    def _selected_study_year(self, session, actor):
        self._study_scope.require_current()
        choice = self._study_scope.selection
        if choice is None:
            return None
        if (not actor.global_grant or actor.account.id != choice.account or actor.identity.id != choice.identity
                or actor.global_grant.version != choice.grant_version or self._study_year(session) != choice.year):
            return None
        return choice.year

    def _study_head(self, session):
        principal = self._guard()
        if self._study_scope.selection is None:
            self._study_scope.require_current()
            actor = resolve_actor(session, principal, head=True)
            if actor.membership.team_id != "study_prefects":
                raise PermissionError("Select the Study Prefects workspace.")
            return actor, actor.membership.year_start
        actor = resolve_actor(session, principal, system_admin=True, require_team=False)
        year = self._selected_study_year(session, actor)
        if year is None:
            raise PermissionError("Select the current Study Prefects workspace again.")
        session.info["study_work_admin_year"] = year
        return actor, year

    def study_work_scope(self):
        with self._workflow._session() as session:
            self._workflow._begin_consistent_read(session)
            actor = resolve_actor(session, self._guard(), require_team=False, allow_reader=True)
            return dict(teamId="study_prefects", yearStart=self._study_year(session),
                        selected=self._selected_study_year(session, actor) is not None,
                        systemAdministrator=actor.global_grant is not None,
                        teamHead=bool(actor.membership and actor.membership.active and
                                      actor.membership.role_code == "head" and actor.account.authority == "head"))

    def select_study_work_scope(self, team_id, year_start):
        # An already-admitted write settles before its originating page loses its scope.
        with self._workflow.maintenance.serialized_operation(), self._workflow._session() as session:
            self._workflow._begin_consistent_read(session)
            principal = self._guard()
            actor = resolve_actor(session, principal, system_admin=True, require_team=False)
            if team_id != "study_prefects" or type(year_start) is not int or year_start != self._study_year(session):
                raise PermissionError("Choose the current Study Prefects school year.")
            self._study_scope.change(StudySelection(year_start, actor.account.id, actor.identity.id, actor.global_grant.version,
                                                   uuid4().hex, principal.expires_at))

    def clear_study_work_scope(self):
        with self._workflow.maintenance.serialized_operation():
            principal = self._guard()
            binding = self._study_scope.selection
            if binding is not None:
                self._study_scope.change(StudySelection(None, binding.account, binding.identity, binding.grant_version,
                                                       uuid4().hex, principal.expires_at))
