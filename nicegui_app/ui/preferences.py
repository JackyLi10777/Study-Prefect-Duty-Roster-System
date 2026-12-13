"""Access-aware UI preferences.

Legacy administrator preferences retain NiceGUI user storage. Music retains its
browser-local contract; sound effects use an opaque verified-account scope so
one user's opt-in cannot enable another user's effects. No roster data is stored.
"""

from __future__ import annotations

from typing import Any
from functools import lru_cache
import json
import math
import hashlib
import hmac
import re
from urllib.parse import unquote

from nicegui import app, ui

from nicegui_app.access_context import AccessMode
from nicegui_app.config import PROJECT_ROOT
from nicegui_app.runtime import current_page_context


def _store():  # type: ignore[no-untyped-def]
    try:
        context = current_page_context()
    except (RuntimeError, PermissionError):
        # A late callback after Guest expiry/revocation must never be promoted
        # to durable administrator storage.  Client storage is the fail-closed
        # fallback for any page whose verified context is no longer available.
        return app.storage.client
    if context.preference_store is not None:
        return context.preference_store
    return (
        app.storage.client
        if context.principal.mode is AccessMode.GUEST
        else app.storage.user
    )


def preference_get(key: str, default: Any = None) -> Any:
    if key in {"sound_feedback", "sound_volume"}:
        return _sound_state().get(key, default)
    if key in _AUDIO_KEYS:
        state = _audio_state()
        if state is not None and key in state:
            return state[key]
    return _store().get(key, default)


def preference_set(key: str, value: Any) -> None:
    if key in _AUDIO_KEYS and not _valid_audio_value(key, value):
        raise ValueError("Invalid audio preference")
    if key in {"sound_feedback", "sound_volume"}:
        state = _sound_state()
        state[key] = value
        ui.run_javascript(f"window.SingYinInterfaceSound?.set({json.dumps(key)}, {json.dumps(value)});")
        return
    _store()[key] = value
    if key in _AUDIO_KEYS:
        state = _audio_state()
        if state is not None:
            state[key] = value
            ui.run_javascript(f"window.SingYinAudioPreferences?.set({json.dumps(key)}, {json.dumps(value)});")


def preference_delete(key: str) -> None:
    if key in {"sound_feedback", "sound_volume"}:
        preference_set(key, False if key == "sound_feedback" else 0.35)
        return
    _store().pop(key, None)
    if key in _AUDIO_KEYS:
        state = _audio_state()
        if state is not None:
            state.pop(key, None)
            ui.run_javascript(f"window.SingYinAudioPreferences?.remove({json.dumps(key)});")


_AUDIO_KEYS = frozenset({"music_autoplay", "music_volume", "sound_feedback", "sound_volume"})
_AUDIO_COOKIE = "sy-audio-preferences-v1"
_SOUND_COOKIE = "sy-sound-preferences-v1"
_SOUND_SECRET = None


def configure_sound_scope(secret: str) -> None:
    """Reuse the existing protected storage secret; this token grants no authority."""
    global _SOUND_SECRET
    _SOUND_SECRET = secret.encode('utf-8') if isinstance(secret, str) and secret else None


def personal_preference_key(purpose: str, owner: tuple) -> str | None:
    """Isolate a small preference in this browser's user store without storing identities."""
    if _SOUND_SECRET is None or not owner:
        return None
    value = json.dumps([purpose, *owner], separators=(',', ':')).encode('utf-8')
    return 'personal-v1-' + hmac.new(_SOUND_SECRET, value, hashlib.sha256).hexdigest()


def personal_preference_store():
    """Provide durable browser storage after owners resolve their account-scoped key."""
    principal = current_page_context().principal
    principal.require_active()
    if principal.mode not in {AccessMode.ADMIN, AccessMode.MEMBER}:
        raise PermissionError("A signed-in account is required for personal preferences.")
    return app.storage.user


def directory_preference_key() -> str | None:
    # The gateway signs the named administrator's email as its subject. The local
    # trial operator, Guest and local maintenance console have no personal account.
    principal = current_page_context().principal
    if (principal.mode is not AccessMode.ADMIN or not principal.key_id
            or not principal.session_id or principal.expires_at is None
            or getattr(app.state, 'service_weave_owner_trial', None)
            or not re.fullmatch(r'[^@\s]+@[^@\s]+', principal.subject)):
        return None
    return personal_preference_key('directory-filters', (principal.mode.value, principal.subject))


def sound_scope() -> str | None:
    try:
        principal = current_page_context().principal
        principal.require_active()
        if _SOUND_SECRET is None or principal.mode not in {AccessMode.ADMIN, AccessMode.MEMBER, AccessMode.GUEST}:
            return None
        value = principal.mode.value + '\0' + principal.subject
        if principal.mode is AccessMode.GUEST:
            value += '\0' + (principal.session_id or '')
        return hmac.new(_SOUND_SECRET, ('sound-owner/1\0'+value).encode('utf-8'), hashlib.sha256).hexdigest()
    except Exception:
        return None


def decode_sound_preferences(raw: str, scope: str | None) -> dict[str, Any]:
    """Fail quiet; legacy unscoped opt-ins cannot identify their account owner."""
    if not isinstance(raw, str) or len(raw) > 1024 or not isinstance(scope, str) or re.fullmatch('[a-f0-9]{64}', scope) is None:
        return {}
    try:
        value = json.loads(unquote(raw))
    except (ValueError, TypeError):
        return {}
    if (type(value) is not dict or set(value) != {'version', 'scope', 'sound_feedback', 'sound_volume'}
            or type(value['version']) is not int or value['version'] != 1 or value['scope'] != scope
            or not _valid_audio_value('sound_feedback', value['sound_feedback'])
            or not _valid_audio_value('sound_volume', value['sound_volume'])):
        return {}
    return {key:value[key] for key in ('sound_feedback', 'sound_volume')}


def _sound_state() -> dict[str, Any]:
    try:
        client = ui.context.client
        scope = sound_scope()
        if scope is None:
            return {}
        state = getattr(client, '_sy_sound_preferences', None)
        if state is None or getattr(client, '_sy_sound_scope', None) != scope:
            request = client.request
            state = decode_sound_preferences(request.cookies.get(_SOUND_COOKIE, ''), scope) if request else {}
            client._sy_sound_preferences, client._sy_sound_scope = state, scope
        return state
    except Exception:
        return {}


def _valid_audio_value(key: str, value: Any) -> bool:
    if key in {"music_autoplay", "sound_feedback"}:
        return type(value) is bool
    return key in _AUDIO_KEYS and type(value) in {int, float} and math.isfinite(value) and 0 <= value <= 1


def decode_audio_preferences(raw: str) -> dict[str, Any]:
    """Treat every browser field as untrusted; ignore unrelated/sensitive keys."""
    if not isinstance(raw, str) or len(raw) > 1024:
        return {}
    try:
        value = json.loads(unquote(raw))
    except (ValueError, TypeError):
        return {}
    if not isinstance(value, dict) or type(value.get("version")) is not int or value["version"] != 1:
        return {}
    return {key: field for key, field in value.items() if _valid_audio_value(key, field)}


def _audio_state() -> dict[str, Any] | None:
    try:
        client = ui.context.client
        request = client.request
    except (RuntimeError, AttributeError):
        return None
    if request is None:
        return None
    state = getattr(client, "_sy_audio_preferences", None)
    if state is None:
        state = decode_audio_preferences(request.cookies.get(_AUDIO_COOKIE, ""))
        client._sy_audio_preferences = state
    return state


@lru_cache(maxsize=1)
def _audio_runtime() -> str:
    # One browser implementation is bundled by Worker and injected by NiceGUI.
    factory = (PROJECT_ROOT / "nicegui_app/assets/browser_audio_preferences.js").read_text(encoding="utf-8").removeprefix("export ")
    return "if (!window.SingYinAudioPreferences) {" + factory + "window.SingYinAudioPreferences = createAudioPreferences(document, {getItem: k => localStorage.getItem(k), setItem: (k,v) => localStorage.setItem(k,v)}, location.protocol);}"


def install_browser_audio_preferences() -> None:
    """Adopt cookie hints before rendering; seed only existing explicit choices."""
    state = _audio_state()
    if state is None:
        return
    legacy = {key: value for key in _AUDIO_KEYS if _valid_audio_value(key, value := _store().get(key))}
    for key, value in legacy.items():
        state.setdefault(key, value)
    ui.run_javascript(f"{_audio_runtime()}window.SingYinAudioPreferences.seed({json.dumps(state)});")
    from nicegui_app.ui.sound import install_sound_runtime
    install_sound_runtime()


__all__ = ["preference_delete", "preference_get", "preference_set"]
