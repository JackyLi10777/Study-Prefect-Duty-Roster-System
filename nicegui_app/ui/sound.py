"""Optional semantic outcome cues; independent of music and business actions."""

from __future__ import annotations

from functools import lru_cache
import hashlib
import hmac
import json
import math
import time
from uuid import uuid4
from nicegui import ui

from nicegui_app.config import PROJECT_ROOT
from nicegui_app.ui.preferences import preference_get, preference_set, sound_scope, _sound_state
from nicegui_app.ui.theme import sound_feedback_enabled


SOUND_KINDS = {"submitted", "success", "complete", "warning", "error"}
VISUAL_FEEDBACK_KINDS = SOUND_KINDS | {"navigation", "working", "attention"}
SOUND_RECIPES = {
    "submitted": {"priority": 8, "cooldownMs": 800, "tones": [[349.23, 0, .10, .044], [349.23, .075, .10, .044]]},
    "success": {"priority": 10, "cooldownMs": 600, "tones": [[392.00, 0, .13, .052], [493.88, .085, .13, .052]]},
    "complete": {"priority": 12, "cooldownMs": 900, "tones": [[349.23, 0, .13, .050], [440, .09, .14, .047], [523.25, .18, .145, .048]]},
    "warning": {"priority": 20, "cooldownMs": 1200, "tones": [[392, 0, .115, .048], [369.99, .095, .12, .047]]},
    "error": {"priority": 25, "cooldownMs": 1500, "tones": [[329.63, 0, .125, .042], [293.66, .07, .12, .045]]},
}
MUSIC_AUTOPLAY_STORAGE_KEY = "music_autoplay"
DEFAULT_MUSIC_AUTOPLAY = False
DEFAULT_MUSIC_VOLUME = 0.20
MUSIC_VOLUME_DEFAULT_REVISION_KEY = "music_volume_default_revision"
MUSIC_VOLUME_DEFAULT_REVISION = 3


def music_autoplay_enabled() -> bool:
    """Return the browser-local preference from one canonical default."""
    return bool(preference_get(MUSIC_AUTOPLAY_STORAGE_KEY, DEFAULT_MUSIC_AUTOPLAY))


def set_music_autoplay(enabled: bool) -> None:
    preference_set(MUSIC_AUTOPLAY_STORAGE_KEY, bool(enabled))


def preferred_music_volume() -> float:
    # A stored value may be a deliberate choice, even if it matches an old default.
    return _bounded_float(
        preference_get("music_volume", None), default=DEFAULT_MUSIC_VOLUME, maximum=1.0,
    )


def preferred_sound_volume() -> float:
    return _bounded_float(preference_get("sound_volume", 0.35), default=0.35, maximum=1.0)


def set_music_volume(value: float) -> None:
    preference_set(MUSIC_VOLUME_DEFAULT_REVISION_KEY, MUSIC_VOLUME_DEFAULT_REVISION)
    preference_set(
        "music_volume",
        _bounded_float(value, default=DEFAULT_MUSIC_VOLUME, maximum=1.0),
    )


def set_sound_volume(value: float) -> None:
    preference_set("sound_volume", _bounded_float(value, default=0.35, maximum=1.0))


@lru_cache(maxsize=1)
def _sound_factory() -> str:
    source = (PROJECT_ROOT / 'nicegui_app/assets/interface_sound.js').read_text(encoding='utf-8')
    return source.replace('export function createInterfaceSound(', 'function createInterfaceSound(', 1)


def install_sound_runtime() -> None:
    try:
        scope = sound_scope()
        client = ui.context.client
        if scope is None:
            return
        if not hasattr(client, '_sy_sound_document'):
            client._sy_sound_document = uuid4().hex
        state = _sound_state()
        config = dict(scope=scope, documentId=client._sy_sound_document, recipes=SOUND_RECIPES,
            initial=dict(sound_feedback=state.get('sound_feedback') is True, sound_volume=preferred_sound_volume()))
        ui.run_javascript('(() => { try { '+_sound_factory() + '\n' +
            'if (!window.SingYinInterfaceSound || window.SingYinInterfaceSound.scope !== '+json.dumps(scope)+
            ' || window.SingYinInterfaceSound.documentId !== '+json.dumps(client._sy_sound_document)+') {'+
            'window.SingYinInterfaceSound?.dispose(); window.SingYinInterfaceSound=createInterfaceSound('+json.dumps(config)+',window); }'+
            'window.SingYinInterfaceSound.syncControls(); } catch {} })();')
    except Exception:
        pass  # Sound cannot prevent the page or a form from working.


def cue_for_receipt(receipt):
    if type(receipt) is not dict or receipt.get('replayed') is True:
        return None
    from roster_core.command_backup_policy import receipt_backup_valid
    if not receipt_backup_valid(receipt):
        return None
    if receipt.get('backupStatus') == 'pending':
        return 'warning'
    if receipt.get('backupStatus') not in ('verified', 'not_required'):
        return None
    application = receipt.get('application')
    if type(application) is dict and application.get('status') == 'pending':
        return 'submitted'
    return 'success'


def sound_event(kind: str, event_id: str | None):
    """Opaque, document-bound event metadata; contains no business/identity payload."""
    if kind not in SOUND_KINDS or not isinstance(event_id, str) or not event_id:
        return None
    try:
        scope = sound_scope()
        client = ui.context.client
        document = getattr(client, '_sy_sound_document', None)
        if scope is None or document is None:
            return None
        token = hmac.new(scope.encode(), event_id.encode(), hashlib.sha256).hexdigest()
        return dict(kind=kind, event=dict(id=token, at=time.time()*1000, documentId=document))
    except Exception:
        return None


def play_interface_sound(kind: str, *, event_id: str | None = None, force: bool = False) -> None:
    """Supplement visible feedback; force never overrides mute or creates a preview."""
    try:
        packet = sound_event(kind, event_id)
        if packet is None:
            return
        payload = packet['event']
        ui.run_javascript('window.SingYinInterfaceSound?.play('+json.dumps(kind)+','+json.dumps(payload)+');')
    except Exception:
        pass


def render_sound_preferences() -> None:
    """Local controls in existing settings/help; no new route or authority."""
    from nicegui_app.ui.i18n import t
    from nicegui_app.ui.html_safety import attr, text as html_text
    install_sound_runtime()
    enabled = sound_feedback_enabled()
    with ui.column().classes('w-full gap-3'):
        ui.label(t('interface_sounds')).classes('font-semibold')
        ui.label(t('audio_setup_notice')).classes('text-sm leading-6')
        # The browser preference owner requires a trusted click. A native button
        # keeps Enter/Space activation native instead of a framework click relay.
        ui.html('<button type="button" class="q-btn q-btn-item non-selectable q-btn--outline '
            'q-btn--rectangle text-primary q-btn--actionable q-focusable q-hoverable min-h-[44px]" '
            'data-sy-sound-toggle data-testid="sound-effects-master" aria-pressed="'+str(enabled).lower()+'" '
            'data-sy-sound-on="'+attr(t('enable_sound_feedback'))+'" '
            'data-sy-sound-off="'+attr(t('disable_sound_feedback'))+'">'
            '<span class="q-focus-helper" aria-hidden="true"></span>'
            '<span class="q-btn__content text-center col items-center q-anchor--skip justify-center row">'
            '<i class="q-icon notranslate material-icons on-left" aria-hidden="true">'+
            ('volume_up' if enabled else 'volume_off')+'</i><span class="block">'+
            html_text(t('interface_sounds'))+'</span></span></button>',sanitize=False)
        ui.label(t('interface_sound_volume'))
        ui.element('input').props('type=range min=0 max=100 step=1 data-sy-sound-volume data-testid=sound-effects-volume '+
            'value='+str(round(preferred_sound_volume()*100))+' aria-label="'+attr(t('interface_sound_volume'))+'"').style(
            'width:100%;min-height:44px;max-width:28rem;accent-color:var(--q-primary)')
        # Native disabled state belongs to the synchronous browser preference owner;
        # a stale framework disable prop must not block later keyboard activation.
        ui.html('<button type="button" class="q-btn q-btn--outline px-4 py-2 min-h-[44px]" '
            'data-sy-sound-preview data-testid="sound-effects-sample"'+
            (' disabled' if not enabled or preferred_sound_volume()==0 else '')+'>'+
            html_text(t('test_interface_sound'))+'</button>',sanitize=False)
        ui.run_javascript('window.SingYinInterfaceSound?.syncControls();')


def emit_interface_feedback(kind: str) -> None:
    """Emit one visual-only state response, including silent error feedback."""
    if kind not in VISUAL_FEEDBACK_KINDS:
        raise ValueError(f"Unknown interface feedback: {kind}")
    ui.run_javascript(
        "window.dispatchEvent("
        f"new CustomEvent('sy:feedback', {{detail: {{kind: {kind!r}}}}})"
        ");"
    )


def _bounded_float(value: object, *, default: float, maximum: float) -> float:
    try:
        parsed = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed):
        return default
    return min(max(parsed, 0.0), maximum)
