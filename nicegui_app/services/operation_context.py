"""Request-bound audit identity for transactional workflow operations.

The official workflow is process-local and shared by many NiceGUI clients.
Therefore actor information must never be stored on the workflow instance:
doing so would allow concurrent tabs to overwrite one another.  A context
variable keeps the verified principal attached to the current call instead.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from dataclasses import replace
from functools import wraps
from inspect import signature
from typing import Any, Callable, Iterator
from uuid import uuid4

from roster_core.command_identity import CommandIdentityError, normalize_command_id

from nicegui_app.access_context import AccessMode, PageContext


@dataclass(frozen=True)
class OperationActor:
    """Privacy-bounded identity copied from one verified page context."""

    mode: str
    subject: str
    request_reference: str
    command_id: str | None = None


_CURRENT_ACTOR: ContextVar[OperationActor | None] = ContextVar(
    "sing_yin_operation_actor",
    default=None,
)

# Keep the live principal out of OperationActor and its serialised audit data.
_PAGE_PRINCIPAL: ContextVar[Any] = ContextVar("service_weave_page_principal", default=None)


def current_workflow_principal():
    return _PAGE_PRINCIPAL.get()


# Only the fixed MemberPortal roster methods establish this transient scope.
# Keep it outside OperationActor, whose fields are serialized in existing audit.
_HEAD_ROSTER: ContextVar[Any] = ContextVar('sing_yin_head_roster', default=None)


@contextmanager
def bind_head_roster(workflow, authorize, outcome, *, registration=None, operations=None, children=None):
    operations = frozenset(operations if operations is not None else
                          {'publication_corrected'} if registration is not None else
                          {'dated_draft_created', 'publication_published'})
    token = _HEAD_ROSTER.set((workflow, authorize, outcome, operations, registration, children or {}))
    try:
        yield
    finally:
        _HEAD_ROSTER.reset(token)


@contextmanager
def independent_roster_automation():
    """The existing reconciler owns its automation actor, not the caller's Head scope."""
    token = _HEAD_ROSTER.set(None)
    try:
        yield
    finally:
        _HEAD_ROSTER.reset(token)


def head_roster_scope(workflow):
    scope = _HEAD_ROSTER.get()
    if scope is None:
        return None
    actor = current_operation_actor()
    if scope[0] is not workflow or actor is None or actor.mode != 'member':
        raise PermissionError('The Head roster scope differs from its workflow identity.')
    return scope


def current_operation_actor() -> OperationActor | None:
    """Return the actor bound to the current workflow call, if any."""

    return _CURRENT_ACTOR.get()


@contextmanager
def bind_operation_actor(actor: OperationActor) -> Iterator[None]:
    """Bind one actor without leaking it into later requests."""

    from nicegui_app.observability import bind_actor_request_reference

    token: Token[OperationActor | None] = _CURRENT_ACTOR.set(actor)
    try:
        with bind_actor_request_reference(actor.request_reference):
            yield
    finally:
        _CURRENT_ACTOR.reset(token)


class PageContextWorkflowAdapter:
    """Attach a verified page identity to every official workflow call."""

    def __init__(self, workflow: Any, context: PageContext) -> None:
        if context.principal.mode not in {
            AccessMode.ADMIN,
            AccessMode.LOCAL_MAINTENANCE,
        }:
            raise PermissionError(
                "the official workflow requires an administrative principal"
            )
        self._workflow = workflow
        self._principal = context.principal
        self._actor = OperationActor(
            mode=context.principal.mode.value,
            subject=context.principal.subject,
            request_reference=context.request_reference,
        )

    @property
    def access_mode(self) -> AccessMode:
        """Expose the verified mode without exposing the mutable page context."""

        return AccessMode(self._actor.mode)

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self._workflow, name)
        if not callable(attribute):
            return attribute

        requires_command = "command_id" in signature(attribute).parameters

        @wraps(attribute)
        def invoke(*args: Any, **kwargs: Any) -> Any:
            # A rendered page or websocket can outlive the verified session.
            # Re-check at the exact workflow boundary; client polling is only UX.
            self._principal.require_active()
            supplied_command = kwargs.get("command_id")
            if requires_command or "command_id" in kwargs:
                try:
                    command_id = normalize_command_id(supplied_command)
                except CommandIdentityError as error:
                    raise ValueError(
                        f"{name} requires one valid stable command_id for the user intent"
                    ) from error
                # The target and its audited actor must see the same identity;
                # normalizing only the actor leaves two meanings for a retry.
                kwargs["command_id"] = command_id
            else:
                command_id = f"ui-{uuid4().hex}"
            token = _PAGE_PRINCIPAL.set(self._principal)
            try:
                with bind_operation_actor(replace(self._actor, command_id=command_id)):
                    return attribute(*args, **kwargs)
            finally:
                _PAGE_PRINCIPAL.reset(token)

        return invoke


__all__ = [
    "OperationActor",
    "PageContextWorkflowAdapter",
    "bind_operation_actor",
    "current_operation_actor",
]
