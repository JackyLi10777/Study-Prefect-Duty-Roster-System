"""Accessible page-specific music controls and local library management."""

from __future__ import annotations

import json
from hashlib import sha256
from uuid import uuid4

from nicegui import events, run, ui

from nicegui_app.access_context import AccessMode, Capability, PageContext
from nicegui_app.runtime import current_page_context, require_runtime_principal_active
from nicegui_app.services.music_library import (
    MAX_AUDIO_BYTES,
    BUILTIN_TRACKS,
    MUSIC_CONTEXTS,
    MUSIC_PROFILE_PREFERENCES,
    MusicLibrary,
    MusicLibraryError,
    MusicTrack,
    builtin_tracks_for_context,
    next_track_id,
    resolve_music_profile,
)
from nicegui_app.services.online_music import YouTubeSettings
from nicegui_app.services.youtube_audio_import import (
    YouTubeAudioImportError,
    YouTubeAudioImporter,
    youtube_import_ready,
)
from nicegui_app.ui.youtube_music import (
    _require_media_callback,
    _require_media_management,
    render_youtube_panel,
    render_youtube_settings,
)
from nicegui_app.ui.html_safety import attr
from nicegui_app.ui.i18n import t
from nicegui_app.ui.preferences import preference_get, preference_set, sound_scope
from nicegui_app.ui.sound import (
    music_autoplay_enabled,
    preferred_music_volume,
    render_sound_preferences,
    set_music_autoplay,
    set_music_volume,
)
from nicegui_app.ui.theme import current_theme


def music_context_label(context: str) -> str:
    return t(f"music_context_{context}")


def music_track_label(track: MusicTrack) -> str:
    arrangement = t(f"music_arrangement_{track.arrangement}")
    timing = f" · {track.duration}" if track.duration else ""
    return f"{track.title} — {track.artist} · {arrangement}{timing}"


def _tracks_for_page(
    context: str,
    *,
    profile: str,
    guest_mode: bool,
) -> list[MusicTrack]:
    """Resolve a playlist without exposing the persistent custom catalogue to guests."""

    if guest_mode:
        return builtin_tracks_for_context(context, profile=profile)
    return MusicLibrary().tracks_for_context(context, profile=profile)


def _music_state_script(state: str) -> str:
    """Keep the trigger, live status, and page state in sync in one place."""
    label = t(f"music_status_{state}")
    accessible_name = f'{t("page_music")} — {label}'
    return (
        "(() => {"
        f"const state = {json.dumps(state)};"
        f"const label = {json.dumps(label, ensure_ascii=False)};"
        f"const accessibleName = {json.dumps(accessible_name, ensure_ascii=False)};"
        "document.body.dataset.syMusicAutoplay = state;"
        "const trigger = document.querySelector('[data-testid=page-music-button]');"
        "if (trigger) {"
        "trigger.dataset.musicState = state;"
        "trigger.setAttribute('aria-label', accessibleName);"
        "trigger.setAttribute('title', label);"
        "const glyph = state === 'playing' ? 'graphic_eq' : 'headphones';"
        "if (!window.__syIconMotion?.setPersistentGlyph(trigger, glyph, {animate:true})) {"
        "const icon = trigger.querySelector('.q-icon'); if (icon) icon.textContent = glyph; }"
        "}"
        "const status = document.querySelector('[data-testid=music-playback-status]');"
        "if (status) { status.dataset.musicState = state; status.textContent = label; }"
        + _music_toggle_state_script()
        + "})();"
    )


_MUSIC_PLAYBACK_STATES = (
    "starting",
    "loading",
    "playing",
    "paused",
    "blocked",
    "transport",
    "decoding",
    "lifecycle",
    "error",
    "off",
)


def _music_state_callback_script() -> str:
    """Return one localised callback used by the shared browser controller."""
    labels = {state: t(f"music_status_{state}") for state in _MUSIC_PLAYBACK_STATES}
    page_music = t("page_music")
    return (
        "(state) => {"
        f"const labels = {json.dumps(labels, ensure_ascii=False)};"
        f"const pageMusic = {json.dumps(page_music, ensure_ascii=False)};"
        "const label = labels[state] || labels.error;"
        "document.body.dataset.syMusicAutoplay = state;"
        "const trigger = document.querySelector('[data-testid=page-music-button]');"
        "if (trigger) { trigger.dataset.musicState = state; trigger.setAttribute('aria-label', pageMusic + ' — ' + label); trigger.setAttribute('title', label);"
        "const glyph = state === 'playing' ? 'graphic_eq' : 'headphones';"
        "if (!window.__syIconMotion?.setPersistentGlyph(trigger, glyph, {animate:true})) {"
        "const icon = trigger.querySelector('.q-icon'); if (icon) icon.textContent = glyph; } }"
        "const status = document.querySelector('[data-testid=music-playback-status]');"
        "if (status) { status.dataset.musicState = state; status.textContent = label; }"
        + _music_toggle_state_script()
        + "}"
    )


def _music_toggle_state_script() -> str:
    return (
        "const toggle=document.querySelector('[data-testid=music-play-toggle]');"
        "if(toggle){const active=['playing','loading','starting'].includes(state);"
        f"const action=active?{json.dumps(t('music_pause_now'), ensure_ascii=False)}:{json.dumps(t('music_retry_playback'), ensure_ascii=False)};"
        "toggle.setAttribute('aria-label',action);toggle.setAttribute('aria-pressed',String(active));"
        "const text=toggle.querySelector('.sy-music-toggle-label');if(text)text.textContent=action;"
        "const icon=toggle.querySelector('.q-icon');if(icon)icon.textContent=active?'pause':'play_arrow';}"
    )


def _music_attempt_script(*, volume: float) -> str:
    callback = _music_state_callback_script()
    return (
        "(() => {"
        "const audio = document.querySelector('audio.sy-page-music-audio');"
        "const controller = window.SingYinMusicController;"
        f"const applyState = {callback};"
        "if (!audio || !controller) { applyState('error'); return; }"
        "controller.bind(audio, {onState: applyState});"
        f"void controller.attempt(audio, {{volume: {volume!r}, onState: applyState}});"
        "})();"
    )


def _music_toggle_handler_script(*, volume: float) -> str:
    callback = _music_state_callback_script()
    return (
        "() => {"
        "const audio = document.querySelector('audio.sy-page-music-audio');"
        "const controller = window.SingYinMusicController;"
        f"const applyState = {callback};"
        "if (!audio || !controller) { applyState('error'); return; }"
        "controller.bind(audio, {onState: applyState});"
        "if(['playing','loading','starting'].includes(document.body.dataset.syMusicAutoplay)){"
        "controller.pause(audio,{onState:applyState,state:'paused'});return;}"
        f"void controller.attempt(audio, {{volume: {volume!r}, onState: applyState}});"
        "}"
    )


def _music_pause_handler_script() -> str:
    callback = _music_state_callback_script()
    return (
        "() => {"
        "const controller = window.SingYinMusicController;"
        f"const applyState = {callback};"
        "if (!controller) { applyState('error'); return; }"
        "const pending = window.__syMusicDeferredScripts;"
        "if (pending) { delete pending.autoplay; delete pending['track-resume']; }"
        "controller.pauseAll({onState: applyState, state: 'paused'});"
        "}"
    )


def _music_off_script() -> str:
    return (
        "(() => {"
        "const pending = window.__syMusicDeferredScripts;"
        "if (pending) { delete pending.autoplay; delete pending['track-resume']; }"
        f"const applyState = {_music_state_callback_script()};"
        "if (window.SingYinMusicController) window.SingYinMusicController.pauseAll({onState: applyState, state: 'off'});"
        "else { document.querySelectorAll('audio.sy-page-music-audio').forEach(a => a.pause()); applyState('off'); }"
        "})();"
    )


def _music_continuity_script(context: str, *, scope=None, tracks=()) -> str:
    """Supply only this page's authorized local sources to the existing controller."""
    return ("(() => { const audio=document.querySelector('audio.sy-page-music-audio');"
        "window.SingYinMusicController?.bindContinuity(audio, "
        + json.dumps(dict(scope=scope, context=context,
            tracks=[dict(id=track.id, source=track.asset_url) for track in tracks]))[:-1]
        + ", onState:" + _music_state_callback_script() + "}); })();")


def _music_continuity_scope(page: PageContext) -> str | None:
    owner = sound_scope()
    if owner is None or not page.principal.session_id:
        return None
    value = f'{owner}\0{page.principal.session_id}\0{page.principal.auth_epoch}'
    return sha256(value.encode('utf-8')).hexdigest()


def _require_music_callback(context: PageContext) -> None:
    active = current_page_context()
    # Guest connect replaces the provisional context of the same rendered page.
    if active is not context and not (
        context.principal.mode is AccessMode.GUEST
        and context.metadata.get("binding") == "provisional"
        and active.metadata.get("binding") == "stable"
        and (client_id := context.metadata.get("clientId"))
        and active.metadata.get("clientId") == client_id
        and active.principal is context.principal
        and active.preference_store is context.preference_store
    ):
        raise PermissionError("Music controls belong to another page context.")
    active.require(Capability.SESSION_PREFERENCES_MODIFY)
    require_runtime_principal_active(active.principal)


def _register_music_preference(control, kind, *, scale=1):
    client = ui.context.client
    controls = getattr(client, '_sy_music_preference_controls', None)
    if controls is None:
        controls = client._sy_music_preference_controls = {'autoplay': [], 'volume': [], 'syncing': False}
    controls[kind].append((control, scale))
    context = current_page_context()

    def changed(event):
        if controls['syncing']:
            return
        _require_music_callback(context)
        value = event.value is True if kind == 'autoplay' else float(event.value) / scale
        if kind == 'autoplay':
            set_music_autoplay(value)  # Future-page preference; never a play/pause command.
        else:
            set_music_volume(value)
            value = preferred_music_volume()
            ui.run_javascript("document.querySelectorAll('audio.sy-page-music-audio').forEach(a=>{"
                f"a.volume={value!r};a.dataset.syBaseVolume=String(a.volume);" + "});")
        controls['syncing'] = True
        try:
            for peer, peer_scale in controls[kind]:
                if not peer.is_deleted:
                    peer.set_value(value if kind == 'autoplay' else value * peer_scale)
        finally:
            controls['syncing'] = False
    control.on_value_change(changed)


def _music_render_scope_script(render_token: str) -> str:
    """Start a fresh deferred-work scope for one rendered music control."""

    return (
        "(() => {"
        f"window.__syMusicRenderToken = {json.dumps(render_token)};"
        "window.__syMusicDeferredScripts = Object.create(null);"
        "})()"
    )


def _deferred_music_script(
    script: str,
    *,
    delay_ms: int,
    key: str,
    render_token: str,
) -> str:
    """Delay browser work without creating a NiceGUI element-bound timer.

    Route navigation can delete a timer's parent slot before a server-side
    ``ui.timer`` fires. A keyed browser timer is scoped to the current path and
    render token; a newer render invalidates all work from an earlier instance,
    including an A-to-B-to-A navigation that returns to the same path.
    """

    return (
        "(() => {"
        f"const renderToken = {json.dumps(render_token)};"
        "if (window.__syMusicRenderToken !== renderToken) return;"
        "const registry = window.__syMusicDeferredScripts || "
        "(window.__syMusicDeferredScripts = Object.create(null));"
        f"const key = {json.dumps(key)};"
        "const token = Symbol(key);"
        "const pathname = window.location.pathname;"
        "registry[key] = token;"
        f"window.setTimeout(() => {{"
        "if (registry[key] !== token) return;"
        "delete registry[key];"
        "if (window.__syMusicRenderToken !== renderToken) return;"
        "if (window.location.pathname !== pathname) return;"
        f"{script}"
        f"}}, {max(0, int(delay_ms))});"
        "})()"
    )


def _cancel_deferred_music_script(*, key: str, render_token: str) -> str:
    """Cancel one pending action only when its originating render is current."""

    return (
        "(() => {"
        f"const renderToken = {json.dumps(render_token)};"
        "if (window.__syMusicRenderToken !== renderToken) return;"
        "const registry = window.__syMusicDeferredScripts;"
        "if (!registry) return;"
        f"delete registry[{json.dumps(key)}];"
        "})()"
    )


def _deferred_audio(source: str) -> ui.element:
    """Keep the track inert until explicit playback, including on WebKit."""
    with ui.element("div").classes("w-full").props("data-sy-music-transport"):
        audio = ui.element("audio").classes("sy-page-music-audio w-full").props("preload=none playsinline")
        audio.props["data-sy-track-src"] = source
        audio.props["aria-label"] = t("page_music")
        seek = ui.element("input").classes("w-full min-h-[44px]").props(
            "type=range min=0 max=1000 step=1 value=0 disabled data-testid=music-seek"
        )
        seek.props["aria-label"] = t("music_seek_position")
        ui.label("0:00 / —").classes("text-xs tabular-nums").props("data-testid=music-time")
    return audio


def render_personal_music_preferences() -> None:
    """Browser-local preferences, without media-library or external privileges."""
    current_page_context().require(Capability.SESSION_PREFERENCES_MODIFY)
    with ui.column().classes('w-full gap-3').props('data-testid=personal-music-preferences'):
        ui.label(t('page_music')).classes('font-semibold')
        enabled = ui.switch(t('music_autoplay'), value=music_autoplay_enabled()).props(
            'data-testid=personal-music-autoplay')
        _register_music_preference(enabled, 'autoplay')
        ui.label(t('music_autoplay_hint')).classes('text-sm text-[var(--sy-muted)]')
        ui.label(t('music_volume')).classes('text-sm')
        volume = ui.slider(min=0, max=1, step=0.01, value=preferred_music_volume()).props(
            f'aria-label="{attr(t("music_volume"))}" data-testid=personal-music-volume').classes('w-full')
        _register_music_preference(volume, 'volume')
        ui.label(t('music_profile_auto_hint')).classes('text-sm text-[var(--sy-muted)]')


def render_page_music_control(context: str) -> None:
    """Render one low-volume playlist with an explicit, persisted autoplay preference."""
    page = current_page_context()
    page.require(Capability.SESSION_PREFERENCES_MODIFY)
    # Personal playback never opens the operator's private custom catalogue or
    # online provider. Library management retains its independent capability.
    guest_mode = page.principal.mode not in {AccessMode.ADMIN, AccessMode.LOCAL_MAINTENANCE}
    autoplay_enabled = music_autoplay_enabled()
    profile_preference = str(preference_get("music_profile", "auto"))
    if profile_preference not in MUSIC_PROFILE_PREFERENCES:
        profile_preference = "auto"
    resolved_profile = resolve_music_profile(profile_preference, current_theme())
    tracks = _tracks_for_page(
        context,
        profile=resolved_profile,
        guest_mode=guest_mode,
    )
    authorized_tracks = list(BUILTIN_TRACKS)
    if not guest_mode:
        authorized_tracks.extend(MusicLibrary().all_custom_tracks())
    online_settings = YouTubeSettings.from_environment()
    if not tracks and (guest_mode or not online_settings.enabled):
        return
    render_token = f"music-{uuid4().hex}"
    ui.run_javascript(_music_render_scope_script(render_token))

    def close_panel() -> None:
        panel.set_visibility(False)
        ui.run_javascript("document.querySelector('[data-testid=page-music-button]')?.focus()")

    # State and transport live for the whole page; only optional controls wait
    # for disclosure. Inserting sibling controls never moves/replaces the audio.
    controls = {}
    mounted = [False]
    playback = {}
    if tracks:
        track_by_id = {track.id: track for track in authorized_tracks}
        track_ids = [track.id for track in tracks]
        saved_track = str(preference_get(f"music_track_{context}", track_ids[0]))
        selected_track_id = saved_track if saved_track in track_by_id else track_ids[0]
        saved_mode = str(preference_get("music_playback_mode", "sequential"))
        playback_mode = saved_mode if saved_mode in {"sequential", "shuffle"} else "sequential"

        playback.update(track=selected_track_id, mode=playback_mode)
    with ui.card().classes("sy-music-dialog w-full max-w-lg p-0").props(
        f'role=region aria-label="{attr(t("page_music"))}" tabindex=-1 data-testid=page-music-dialog'
    ) as panel:
        with ui.column().classes("w-full gap-0"):
            header_host = ui.element("div").style("display:contents")
            with ui.column().classes("w-full gap-4 p-5"):
                before_transport = ui.element("div").style("display:contents")
                audio = _deferred_audio(track_by_id[playback["track"]].asset_url) if tracks else None
                after_transport = ui.element("div").style("display:contents")
    panel.set_visibility(False)
    panel.on("keydown.escape", close_panel)

    def load_track(track_id: str, *, continue_playback: bool) -> None:
        _require_music_callback(page)
        track = track_by_id.get(track_id)
        if track is None:
            return
        if not continue_playback:
            ui.run_javascript(
                _cancel_deferred_music_script(
                    key="track-resume",
                    render_token=render_token,
                )
            )
        playback["track"] = track.id
        preference_set(f"music_track_{context}", track.id)
        audio.props["data-sy-track-src"] = track.asset_url
        ui.run_javascript(
            "window.SingYinMusicController?.selectTrack("
            f"document.getElementById({json.dumps(audio.html_id)}), {json.dumps(track.asset_url)});"
        )
        if controls:
            controls["now"].set_text(music_track_label(track))
            controls["track"].value = track.id
        if continue_playback:
            ui.run_javascript(
                _deferred_music_script(
                    _music_attempt_script(volume=preferred_music_volume()),
                    delay_ms=160,
                    key="track-resume",
                    render_token=render_token,
                )
            )

    def choose_track(event: events.ValueChangeEventArguments) -> None:
        track_id = str(event.value)
        if track_id != playback.get("track"):
            load_track(track_id, continue_playback=False)

    def choose_mode(event: events.ValueChangeEventArguments) -> None:
        _require_music_callback(page)
        mode = str(event.value)
        if mode in {"sequential", "shuffle"}:
            playback["mode"] = mode
            preference_set("music_playback_mode", mode)

    def advance_playlist() -> None:
        following = next_track_id(track_ids, playback["track"], playback["mode"])
        load_track(following, continue_playback=True)

    if audio is not None:
        def restored_track(event):
            _require_music_callback(page)
            detail = event.args.get('detail', {}) if isinstance(event.args, dict) else {}
            track = track_by_id.get(detail.get('id'))
            if track is None:
                raise PermissionError('The retained music source is unavailable to this page.')
            playback['track'] = track.id
            audio.props['data-sy-track-src'] = track.asset_url
            if controls:
                controls['track'].set_options({identity: music_track_label(track_by_id[identity])
                    for identity in dict.fromkeys([*track_ids, track.id])}, value=track.id)
                controls['now'].set_text(music_track_label(track))
        audio.on('sy-track-restored', restored_track, args=['detail'])
        audio.on("ended", advance_playlist)
        ui.run_javascript(
            _deferred_music_script(
                _music_continuity_script(context, scope=_music_continuity_scope(page), tracks=authorized_tracks),
                delay_ms=120,
                key="continuity",
                render_token=render_token,
            )
        )

    def mount_controls() -> None:
        if mounted[0]:
            return
        with header_host:
            with ui.row().classes("sy-music-dialog-header w-full items-start justify-between gap-4"):
                with ui.row().classes("items-center gap-3 no-wrap"):
                    ui.icon("headphones").classes("sy-music-dialog-icon").props("aria-hidden=true")
                    with ui.column().classes("gap-0 min-w-0"):
                        ui.label(t("page_music")).classes("sy-music-dialog-title")
                        ui.label(music_context_label(context)).classes("sy-music-dialog-context")
                ui.button(icon="close", on_click=close_panel).props(
                    f'flat round aria-label="{attr(t("close"))}"'
                )

        with before_transport:
            ui.label(t("music_optional_notice")).classes("text-sm leading-6 text-[var(--sy-muted)]")
            initial_state = "starting" if autoplay_enabled and tracks else "off"
            with ui.row().classes("sy-music-playback-status items-center gap-2").props(
                "role=status aria-live=polite"
            ):
                ui.icon("circle").classes("sy-music-status-dot").props("aria-hidden=true")
                ui.label(t(f"music_status_{initial_state}")).props(
                    f"data-testid=music-playback-status data-music-state={initial_state}"
                )
            autoplay_switch = ui.switch(
                t("music_autoplay"),
                value=music_autoplay_enabled(),
            ).props("name=music-autoplay data-testid=music-autoplay-switch").classes(
                "sy-tactile-toggle"
            )
            ui.label(t("music_autoplay_hint")).classes("text-xs leading-5 text-[var(--sy-muted)] -mt-3")

            _register_music_preference(autoplay_switch, 'autoplay')
            ui.label(t('music_volume')).classes('text-xs text-[var(--sy-muted)]')
            volume_slider = ui.slider(min=0, max=1, step=.01, value=preferred_music_volume()).props(
                f'data-testid=music-volume aria-label="{attr(t("music_volume"))}"'
            ).classes('w-full')
            _register_music_preference(volume_slider, 'volume')
            profile_select = ui.select(
                label=t("music_profile"),
                options={
                    "auto": t("music_profile_auto"),
                    "bright": t("music_profile_bright"),
                    "quiet": t("music_profile_quiet"),
                },
                value=profile_preference,
            ).props("name=music-profile autocomplete=off").classes("w-full")

            async def choose_profile(event: events.ValueChangeEventArguments) -> None:
                _require_music_callback(page)
                preference = str(event.value)
                if preference not in MUSIC_PROFILE_PREFERENCES:
                    return
                previous = str(preference_get("music_profile", "auto"))
                if previous not in MUSIC_PROFILE_PREFERENCES:
                    previous = "auto"
                if preference == previous:
                    return
                from nicegui_app.ui.shell import _reload_after_preference_change
                if not await _reload_after_preference_change(lambda: preference_set("music_profile", preference)):
                    profile_select.set_value(previous)

            profile_select.on_value_change(choose_profile)
            ui.label(t("music_profile_auto_hint")).classes("text-xs leading-5 text-[var(--sy-muted)]")

            if not bool(preference_get("audio_setup_seen", False)):
                with ui.column().classes("sy-audio-setup w-full gap-3 p-4") as audio_setup:
                    ui.label(t("audio_setup_title")).classes("font-semibold")
                    ui.label(t("audio_setup_notice")).classes("text-sm leading-6 text-[var(--sy-muted)]")

                    def enable_and_preview() -> None:
                        preference_set("audio_setup_seen", True)
                        audio_setup.set_visibility(False)

                    def keep_quiet() -> None:
                        preference_set("audio_setup_seen", True)
                        audio_setup.set_visibility(False)

                    with ui.row().classes("w-full gap-3 flex-wrap"):
                        ui.button(t("enable_and_test_sound"), icon="volume_up", on_click=enable_and_preview).props("data-sy-sound-enable")
                        ui.button(t("keep_quiet"), icon="volume_off", on_click=keep_quiet).props("flat data-sy-sound-disable")

            if tracks:
                track_select = ui.select(
                    label=t("music_track"),
                    options={identity: music_track_label(track_by_id[identity])
                        for identity in dict.fromkeys([*track_ids, playback['track']])},
                    value=playback["track"],
                ).props("name=music-track autocomplete=off").classes("sy-music-track-select w-full")
                mode_select = ui.select(
                    label=t("music_playback_mode"),
                    options={"sequential": t("music_mode_sequential"), "shuffle": t("music_mode_shuffle")},
                    value=playback["mode"],
                ).props("name=music-playback-mode autocomplete=off").classes("sy-music-mode-select w-full")
                now_playing = ui.label(music_track_label(track_by_id[playback["track"]])).classes("sy-music-now-playing").props("aria-live=polite")
                controls.update(track=track_select, now=now_playing)
                track_select.on_value_change(choose_track)
                mode_select.on_value_change(choose_mode)
        with after_transport:
            if tracks:
                ui.label(t("music_loop_notice")).classes("text-xs leading-5 text-[var(--sy-muted)]")
                with ui.row().classes("sy-music-recovery-actions w-full gap-3 flex-wrap"):
                    with ui.button(icon="play_arrow").props(
                        f'outline data-testid=music-play-toggle aria-pressed=false aria-label="{attr(t("music_retry_playback"))}"'
                    ) as playback_toggle:
                        ui.label(t("music_retry_playback")).classes('sy-music-toggle-label')
                    playback_toggle.on(
                        "click",
                        js_handler=_music_toggle_handler_script(volume=preferred_music_volume()),
                    )
            if not guest_mode:
                render_youtube_panel(context, online_settings)
        mounted[0] = True
        ui.run_javascript("(() => {const state=document.body.dataset.syMusicAutoplay || 'off';" + _music_toggle_state_script() + "})();")

    if tracks:
        ui.run_javascript(
            _deferred_music_script(
                "(() => {"
                "const audio = document.querySelector('audio.sy-page-music-audio');"
                "if (!audio) return;"
                "if (audio.dataset.syContinuityPlaying === 'false') {"
                f"{_music_state_script('paused')}"
                "return;"
                "}"
                "const resumed=audio.dataset.syContinuityPlaying==='true';"
                "const fresh=audio.dataset.syContinuityPlaying==='new';"
                f"const initialAutoplay={json.dumps(autoplay_enabled)};"
                "const preference=window.SingYinAudioPreferences?.read?.().music_autoplay===true;"
                "if (!resumed && !(fresh && initialAutoplay && preference)) return;"
                f"{_music_attempt_script(volume=preferred_music_volume())}"
                "})()",
                delay_ms=350,
                key="autoplay",
                render_token=render_token,
            ),
        )

    def open_dialog() -> None:
        mount_controls()
        panel.set_visibility(True)
        ui.run_javascript(
            _deferred_music_script(
                "document.querySelector('[data-testid=page-music-dialog]')?.focus();"
                "document.querySelectorAll('audio.sy-page-music-audio').forEach(a => {"
                f"a.volume = {preferred_music_volume()!r}; a.dataset.syBaseVolume = String(a.volume);"
                "});"
                "const currentState = document.body.dataset.syMusicAutoplay;"
                f"if (currentState) ({_music_state_callback_script()})(currentState);",
                delay_ms=120,
                key="dialog-focus",
                render_token=render_token,
            ),
        )

    initial_trigger_state = "starting" if autoplay_enabled and tracks else "off"
    ui.button(icon="headphones", on_click=open_dialog).props(
        f'flat round aria-label="{attr(t("page_music"))} — '
        f'{attr(t(f"music_status_{initial_trigger_state}"))}" '
        f'data-testid=page-music-button data-music-state={initial_trigger_state} '
        'data-sy-icon-motion-role=play data-sy-icon-story-category=persistent'
    ).classes("sy-music-trigger").style("color: var(--sy-nav-ink) !important").tooltip(t("page_music"))


def render_music_library_settings() -> None:
    """Render audio preferences and guided local-import management in Settings."""
    page_context = current_page_context()
    _require_media_callback(page_context)
    library = MusicLibrary()
    context_options = {context: music_context_label(context) for context in MUSIC_CONTEXTS}
    render_youtube_settings()

    with ui.card().classes(
        "sy-surface sy-settings-section sy-settings-preference "
        "sy-audio-settings sy-operations-panel w-full p-6"
    ).props("data-testid=audio-settings"):
        with ui.row().classes("w-full items-start justify-between gap-4 flex-wrap"):
            with ui.column().classes("gap-1 max-w-2xl"):
                ui.label(t("audio_preferences")).classes("text-lg font-semibold")
                ui.label(t("audio_preferences_intro")).classes("text-sm leading-6 text-[var(--sy-muted)]")
            ui.icon("graphic_eq").classes("sy-settings-section-icon").props("aria-hidden=true")

        render_sound_preferences()
        autoplay_switch = ui.switch(
            t("music_autoplay"),
            value=music_autoplay_enabled(),
        ).props("name=settings-music-autoplay data-testid=settings-music-autoplay").classes(
            "sy-tactile-toggle"
        )
        ui.label(t("music_autoplay_hint")).classes("text-xs leading-5 text-[var(--sy-muted)]")
        music_slider = ui.slider(min=0, max=100, value=round(preferred_music_volume() * 100)).props(
            f'label aria-label="{attr(t("music_volume"))}"'
        ).classes("w-full max-w-md mt-2")
        ui.label(t("music_volume")).classes("text-xs text-[var(--sy-muted)]")

        _register_music_preference(autoplay_switch, 'autoplay')
        _register_music_preference(music_slider, 'volume', scale=100)

    with ui.card().classes(
        "sy-surface sy-settings-section sy-settings-preference "
        "sy-music-settings sy-operations-panel w-full p-6"
    ).props("data-testid=music-library-settings"):
        with ui.row().classes("w-full items-start justify-between gap-4 flex-wrap"):
            with ui.column().classes("gap-1 max-w-2xl"):
                ui.label(t("music_library")).classes("text-lg font-semibold")
                ui.label(t("music_library_intro")).classes("text-sm leading-6 text-[var(--sy-muted)]")
            ui.icon("library_music").classes("sy-settings-section-icon").props("aria-hidden=true")

        with ui.expansion(t("music_usage_guide"), icon="help_outline").classes("w-full mt-4"):
            ui.label(t("music_usage_steps")).classes("text-sm leading-7 text-[var(--sy-muted)]")
            ui.label(t("music_rights_notice")).classes("text-sm leading-7 text-[var(--sy-muted)] mt-2")

        profile_preference = str(preference_get("music_profile", "auto"))
        if profile_preference not in MUSIC_PROFILE_PREFERENCES:
            profile_preference = "auto"
        profile_select = ui.select(
            label=t("music_profile"),
            options={
                "auto": t("music_profile_auto"),
                "bright": t("music_profile_bright"),
                "quiet": t("music_profile_quiet"),
            },
            value=profile_preference,
        ).props("name=settings-music-profile autocomplete=off").classes("w-full max-w-md mt-4")

        def save_profile(event: events.ValueChangeEventArguments) -> None:
            preference = str(event.value)
            if preference in MUSIC_PROFILE_PREFERENCES:
                preference_set("music_profile", preference)

        profile_select.on_value_change(save_profile)
        ui.label(t("music_profile_auto_hint")).classes("text-xs leading-5 text-[var(--sy-muted)] max-w-2xl")

        ui.separator().classes("my-5")
        ui.label(t("import_local_music")).classes("font-semibold")
        ui.label(t("import_local_music_notice")).classes("text-sm leading-6 text-[var(--sy-muted)]")
        upload_context = ui.select(
            label=t("music_page_category"),
            options=context_options,
            value="dashboard",
        ).props("name=music-page-category autocomplete=off").classes("w-full max-w-md mt-3")

        async def import_audio(event: events.UploadEventArguments) -> None:
            try:
                _require_media_callback(page_context, Capability.FILE_UPLOAD)
                content = await event.file.read()
                _require_media_callback(page_context, Capability.FILE_UPLOAD)
                library.add_local_audio(original_name=event.file.name, content=content, context=str(upload_context.value))
            except MusicLibraryError as error:
                ui.notify(t(f"music_error_{error.code}"), type="negative", timeout=7_000)
                return
            ui.notify(t("music_imported"), type="positive")
            ui.navigate.reload()

        ui.upload(
            label=t("choose_audio_files"),
            multiple=True,
            max_file_size=MAX_AUDIO_BYTES,
            max_total_size=150 * 1024 * 1024,
            max_files=12,
            on_upload=import_audio,
            on_rejected=lambda: ui.notify(t("music_error_size"), type="negative"),
            auto_upload=True,
        ).props("accept=.m4a,.mp3,.ogg,.wav").classes("w-full max-w-2xl mt-3")

        ui.separator().classes("my-5")
        ui.label(t("youtube_local_import_title")).classes("font-semibold")
        ui.label(t("youtube_local_import_intro")).classes("text-sm leading-6 text-[var(--sy-muted)]")
        ui.label(t("youtube_local_import_rights")).classes("text-xs leading-5 text-[var(--sy-muted)] mt-1")
        if youtube_import_ready():
            import_url = ui.input(label=t("youtube_local_import_url")).props(
                "name=youtube-local-import-url type=url autocomplete=off inputmode=url"
            ).classes("w-full max-w-2xl mt-3")
            import_context = ui.select(
                label=t("music_page_category"),
                options=context_options,
                value="devotional",
            ).props("name=youtube-local-import-context autocomplete=off").classes("w-full max-w-md")
            import_status = ui.label(t("youtube_local_import_working")).classes(
                "sy-inline-progress text-sm leading-6 text-[var(--sy-muted)]"
            ).props("role=status aria-live=polite")
            import_status.set_visibility(False)

            async def import_from_youtube() -> None:
                _require_media_callback(page_context, Capability.FILE_UPLOAD,
                    Capability.EXTERNAL_INTEGRATION, Capability.BACKGROUND_JOB)
                selected_url = str(import_url.value or "")
                selected_context = str(import_context.value)

                def import_selected_url():  # type: ignore[no-untyped-def]
                    _require_media_management(page_context, Capability.FILE_UPLOAD,
                        Capability.EXTERNAL_INTEGRATION, Capability.BACKGROUND_JOB)
                    return YouTubeAudioImporter().import_url(url=selected_url, context=selected_context)

                download_button.disable()
                import_status.set_visibility(True)
                try:
                    result = await run.io_bound(import_selected_url)
                except YouTubeAudioImportError as error:
                    key = (
                        f"youtube_import_error_{error.code}"
                        if error.code in {"url", "download", "no_audio", "total_size", "duplicate"}
                        else f"music_error_{error.code}"
                    )
                    ui.notify(t(key), type="negative", timeout=8_000)
                    return
                finally:
                    import_status.set_visibility(False)
                    download_button.enable()
                ui.notify(t("youtube_local_import_done").format(count=len(result.tracks)), type="positive")
                ui.navigate.reload()

            download_button = ui.button(
                t("youtube_local_import_action"),
                icon="download_for_offline",
                on_click=import_from_youtube,
            ).classes("mt-2")
        else:
            with ui.element("aside").classes("sy-inline-empty w-full mt-3").props("role=status"):
                ui.icon("download_for_offline").classes("sy-inline-empty-icon").props("aria-hidden=true")
                ui.label(t("youtube_local_import_unavailable")).classes("sy-inline-empty-copy")

        custom_tracks = library.all_custom_tracks()
        if custom_tracks:
            ui.separator().classes("my-5")
            ui.label(t("custom_music_items")).classes("font-semibold")
            with ui.column().classes("w-full gap-2 mt-2"):
                for track in custom_tracks:
                    _render_removable_music_item(
                        title=music_track_label(track),
                        context=track.contexts[0],
                        remove=lambda track_id=track.id: library.remove_local_audio(track_id),
                        page_context=page_context,
                    )
        else:
            with ui.element("aside").classes("sy-inline-empty w-full mt-5").props(
                f'role=status aria-label="{attr(t("music_no_custom_tracks_title"))}"'
            ):
                ui.icon("queue_music").classes("sy-inline-empty-icon").props("aria-hidden=true")
                with ui.column().classes("gap-0 min-w-0"):
                    ui.label(t("music_no_custom_tracks_title")).classes("sy-inline-empty-title")
                    ui.label(t("music_no_custom_tracks_body")).classes("sy-inline-empty-copy")


def render_guest_music_settings() -> None:
    """Expose session-only playback preferences without any guest file or URL input."""

    with ui.card().classes(
        "sy-surface sy-settings-section sy-settings-preference "
        "sy-audio-settings sy-operations-panel w-full p-6"
    ).props(
        "data-testid=guest-audio-settings"
    ):
        with ui.row().classes("w-full items-start justify-between gap-4 flex-wrap"):
            with ui.column().classes("gap-1 max-w-2xl"):
                ui.label(t("audio_preferences")).classes("text-lg font-semibold")
                ui.label(t("access_guest_mode_body")).classes(
                    "text-sm leading-6 text-[var(--sy-muted)]"
                )
            ui.icon("headphones").classes("sy-settings-section-icon").props("aria-hidden=true")

        render_sound_preferences()
        autoplay_switch = ui.switch(
            t("music_autoplay"),
            value=music_autoplay_enabled(),
        ).props("name=guest-music-autoplay data-testid=guest-music-autoplay").classes(
            "sy-tactile-toggle"
        )
        profile_select = ui.select(
            label=t("music_profile"),
            options={
                "auto": t("music_profile_auto"),
                "bright": t("music_profile_bright"),
                "quiet": t("music_profile_quiet"),
            },
            value=str(preference_get("music_profile", "auto")),
        ).props("name=guest-music-profile autocomplete=off").classes("w-full max-w-md")

        def change_profile(event: events.ValueChangeEventArguments) -> None:
            value = str(event.value)
            if value in MUSIC_PROFILE_PREFERENCES:
                preference_set("music_profile", value)

        _register_music_preference(autoplay_switch, 'autoplay')
        profile_select.on_value_change(change_profile)
        ui.label(t("access_restricted_body")).classes(
            "text-xs leading-5 text-[var(--sy-muted)] mt-2"
        )


def _render_removable_music_item(*, title: str, context: str, remove, page_context: PageContext) -> None:  # type: ignore[no-untyped-def]
    with ui.row().classes("sy-music-library-item w-full items-center justify-between gap-3"):
        with ui.column().classes("gap-0 min-w-0"):
            ui.label(title).classes("font-medium")
            ui.label(music_context_label(context)).classes("text-xs text-[var(--sy-muted)]")
        with ui.dialog() as confirm_dialog, ui.card().classes("sy-surface w-full max-w-sm p-6"):
            ui.label(t("remove_music_item")).classes("text-lg font-semibold")
            ui.label(t("remove_music_item_notice")).classes("text-sm leading-6 text-[var(--sy-muted)] mt-2")

            def confirm_remove() -> None:
                try:
                    _require_media_callback(page_context)
                    remove()
                except MusicLibraryError as error:
                    ui.notify(t(f"music_error_{error.code}"), type="negative")
                    return
                confirm_dialog.close()
                ui.notify(t("music_item_removed"), type="positive")
                ui.navigate.reload()

            with ui.row().classes("sy-mobile-actions w-full justify-end gap-3 mt-5"):
                ui.button(t("cancel"), on_click=confirm_dialog.close).props("flat")
                ui.button(t("remove"), icon="delete_outline", on_click=confirm_remove).props("color=negative")
        ui.button(icon="delete_outline", on_click=confirm_dialog.open).props(
            f'flat round color=negative aria-label="{attr(t("remove_music_item"))}"'
        )
