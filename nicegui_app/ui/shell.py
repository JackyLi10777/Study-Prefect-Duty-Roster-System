"""Shared navigation shell with persistent theme and language preferences."""

from __future__ import annotations

from contextlib import contextmanager
from collections.abc import Iterator
from dataclasses import dataclass
import json
from typing import Any

from nicegui import events, ui

from nicegui_app.access_context import AccessMode, Principal, session_view_scope
from nicegui_app.application_mode import current_application_mode
from nicegui_app.runtime import current_page_context, get_workflow
from nicegui_app.ui.brand import render_service_weave_mark
from nicegui_app.ui.html_safety import attr
from nicegui_app.ui.i18n import current_locale, language_switch_copy, t, toggle_locale
from nicegui_app.ui.navigation import install_route_progress_runtime, navigate_to
from nicegui_app.ui.music import render_page_music_control
from nicegui_app.ui.page_catalog import (
    mobile_navigation_for,
    navigation_groups_for,
    navigation_item_tuples_for,
    page_definition,
    portal_pages_for,
)
from nicegui_app.ui.sound import emit_interface_feedback
from nicegui_app.ui.theme import (
    QUASAR_DARK_PALETTE,
    QUASAR_LIGHT_PALETTE,
    adopt_verified_theme_handoff,
    apply_quasar_palette,
    apply_theme,
    current_theme,
    next_explicit_theme,
    set_system_theme_resolution,
    set_theme_preference,
    sound_feedback_enabled,
    theme_preference,
    toggle_sound_feedback,
)


# Compatibility tuple views remain available to existing tests and extensions,
# but both desktop and mobile navigation now project one PageDefinition catalog.
NAVIGATION_GROUPS = navigation_item_tuples_for(AccessMode.ADMIN)
MOBILE_PRIMARY_NAVIGATION = tuple(
    (page.route, page.title_key, page.icon)
    for page in mobile_navigation_for(AccessMode.ADMIN)
)
DESKTOP_DRAWER_WIDTH_PX = 264


@dataclass(slots=True)
class MobileSettingTile:
    """Stable mobile setting anatomy with separate action and state copy."""

    button: Any
    value_label: Any


def _navigation_context(active_path: str, access_mode: AccessMode) -> tuple[int, str, str]:
    """Return the stable narrative chapter, group key and route icon."""

    active_page = page_definition(active_path)
    if active_page is not None:
        for chapter, (group_key, _pages) in enumerate(
            navigation_groups_for(access_mode), start=1
        ):
            if group_key == active_page.navigation_group:
                return chapter, group_key, active_page.icon
        if active_page in portal_pages_for(access_mode):
            return 7, "nav_trust_resources", active_page.icon
    return 1, "nav_weekly_operations", "space_dashboard"


def _page_slug(active_path: str) -> str:
    """Translate a known route into a CSS-safe, non-translated page identity."""

    return active_path.strip("/").replace("/", "-") or "dashboard"


def _sign_out() -> None:
    """The handler is bound to the authenticated page, never to a later login."""
    ui.run_javascript("""
        (() => {
          if (document.getElementById('sy-auth-exit-state')) return;
          if (window.__syInvalidateAuthSession) window.__syInvalidateAuthSession();
          else window.alert(document.documentElement.lang === 'en'
            ? 'Reload the page to confirm your sign-in before signing out.'
            : '請重新載入確認登入狀態，再按登出。');
        })();
    """)


def _install_guest_snapshot_bridge(access_mode: AccessMode) -> None:
    """Keep the guest demo's signed state in this tab's sessionStorage only."""

    if access_mode is not AccessMode.GUEST:
        return
    ui.run_javascript(
        r"""
        (() => {
          if (document.getElementById('sy-auth-exit-state')) return;
          const STORAGE_KEY = 'sing-yin-guest-workspace-snapshot-v1';
          const MAX_TOKEN_CHARS = 262144;
          window.__syGuestSnapshotBridge?.destroy?.();

          const controller = new AbortController();
          let active = null;
          let retryTimer = 0;
          let restoreGeneration = 0;

          const validText = (value, maximum = 256) =>
            typeof value === 'string' && value.length > 0 && value.length <= maximum;

          const readStored = () => {
            try {
              const parsed = JSON.parse(sessionStorage.getItem(STORAGE_KEY) || 'null');
              if (
                parsed?.version !== 1 ||
                !validText(parsed.workspaceId) ||
                !validText(parsed.tabId) ||
                !Number.isInteger(parsed.revision) ||
                parsed.revision < 0 ||
                !validText(parsed.token, MAX_TOKEN_CHARS)
              ) return null;
              return parsed;
            } catch {
              return null;
            }
          };

          const accept = payload => {
            if (
              !active ||
              payload?.workspaceId !== active.workspaceId ||
              payload?.tabId !== active.tabId ||
              (payload?.nonce && payload.nonce !== active.nonce) ||
              !Number.isInteger(payload?.revision) ||
              payload.revision < 0 ||
              !validText(payload?.token, MAX_TOKEN_CHARS)
            ) return false;
            const previous = readStored();
            if (
              previous?.workspaceId === payload.workspaceId &&
              previous?.tabId === payload.tabId &&
              previous.revision > payload.revision
            ) return false;
            try {
              sessionStorage.setItem(STORAGE_KEY, JSON.stringify({
                version: 1,
                workspaceId: payload.workspaceId,
                tabId: payload.tabId,
                revision: payload.revision,
                token: payload.token,
              }));
              document.body.dataset.syGuestSnapshot = `saved-r${payload.revision}`;
              return true;
            } catch {
              document.body.dataset.syGuestSnapshot = 'storage-unavailable';
              return false;
            }
          };

          const restore = async (binding, attempt = 0) => {
            const generation = ++restoreGeneration;
            const stored = readStored();
            const candidate = stored?.token || binding.token;
            try {
              const response = await fetch('/api/guest/snapshot/restore', {
                method: 'POST',
                credentials: 'same-origin',
                cache: 'no-store',
                signal: controller.signal,
                headers: {
                  'Accept': 'application/json',
                  'Content-Type': 'application/json',
                },
                body: JSON.stringify({
                  workspaceId: binding.workspaceId,
                  tabId: binding.tabId,
                  nonce: binding.nonce,
                  token: candidate,
                }),
              });
              if (generation !== restoreGeneration || active !== binding) return;
              if (!response.ok) throw new Error(`snapshot restore ${response.status}`);
              const result = await response.json();
              if (generation !== restoreGeneration || active !== binding) return;
              if (
                result?.workspaceId !== binding.workspaceId ||
                result?.tabId !== binding.tabId
              ) throw new Error('snapshot restore binding mismatch');
              accept({...result, nonce: binding.nonce});
              document.body.dataset.syGuestSnapshotRestore =
                result.accepted === true ? 'accepted' : 'safe-fixture';
              if (
                result.restored === true &&
                Number(result.revision) !== Number(binding.revision)
              ) {
                window.location.reload();
              }
            } catch (error) {
              if (error?.name === 'AbortError' || generation !== restoreGeneration) return;
              document.body.dataset.syGuestSnapshotRestore = 'temporarily-unavailable';
              if (attempt < 2) {
                clearTimeout(retryTimer);
                retryTimer = window.setTimeout(() => restore(binding, attempt + 1), 350 * (attempt + 1));
              } else if (!stored) {
                accept(binding);
              }
            }
          };

          const bind = payload => {
            if (controller.signal.aborted) return;
            if (
              !validText(payload?.workspaceId) ||
              !validText(payload?.tabId) ||
              !validText(payload?.nonce, 128) ||
              !Number.isInteger(payload?.revision) ||
              payload.revision < 0 ||
              !validText(payload?.token, MAX_TOKEN_CHARS)
            ) return;
            clearTimeout(retryTimer);
            active = payload;
            restore(payload);
          };

          const destroy = () => {
            ++restoreGeneration;
            clearTimeout(retryTimer);
            controller.abort();
            active = null;
          };

          window.__syGuestSnapshotBridge = {accept, bind, destroy};
          const pendingBind = window.__syPendingGuestSnapshotBind;
          const pendingAccept = window.__syPendingGuestSnapshotAccept;
          window.__syPendingGuestSnapshotBind = null;
          window.__syPendingGuestSnapshotAccept = null;
          if (pendingBind) bind(pendingBind);
          if (pendingAccept) accept(pendingAccept);
        })();
        """
    )


def _install_auth_status_monitor(principal: Principal) -> None:
    """Use only the verified original page identity to close matching views."""
    scope = session_view_scope(principal)
    if not scope:
        return
    access_mode, expires_at = principal.mode, principal.expires_at
    expiry_epoch = int(expires_at.timestamp()) if expires_at is not None else None
    script = r"""
        (() => {
          if (document.getElementById('sy-auth-exit-state')) return;
          const scope = __EXIT_SCOPE__;
          const headers = {'Accept': 'application/json', 'X-Sing-Yin-View-Scope': scope};
          const expectedMode = __EXPECTED_MODE__;
          const principalExpiresAt = __EXPIRES_AT__;
          window.__syAuthStatusCleanup?.();

          const controller = new AbortController();
          let channel;
          try { channel = new BroadcastChannel('sing-yin-guest-session-v1'); } catch {}
          let pollTimer = 0;
          let initialTimer = 0;
          let expiryTimer = 0;
          let checking = false;
          let invalidating = false;
          let stopped = false;

          const pausePolling = () => {
            clearTimeout(pollTimer);
            clearTimeout(initialTimer);
          };

          const schedulePoll = () => {
            clearTimeout(pollTimer);
            if (!stopped && !invalidating && document.visibilityState === 'visible') {
              if (expectedMode !== 'member') pollTimer = window.setTimeout(check, 45_000);
            }
          };

          const stop = () => {
            stopped = true;
            pausePolling();
            clearTimeout(expiryTimer);
            controller.abort();
            document.removeEventListener('visibilitychange', onVisibility);
            window.removeEventListener('focus', check);
            window.removeEventListener('pageshow', onPageShow);
            window.removeEventListener('pagehide', onPageHide);
            channel?.close();
            if (window.__syAuthStatusCleanup === stop) {
              window.__syAuthStatusCleanup = null;
            }
            if (window.__syInvalidateAuthSession === invalidate) {
              window.__syInvalidateAuthSession = null;
            }
          };

          const closeView = (active = false) => {
            if (invalidating || stopped) return;
            invalidating = true;
            if (active) {
              try { window.SingYinInterfaceSound?.accountExit(); } catch {}
              // Lock matching views immediately. This is not a revocation receipt.
              try { channel?.postMessage({type: 'close-session-view', scope}); } catch {}
            }
            stop();
            try { window.__syMemberPresentation?.invalidate(active ? 'LOGOUT' : 'SESSION_ENDED'); } catch {}
            try { window.dispatchEvent(new Event('sy-member-session-invalidated')); } catch {}
            window.__syGuestSnapshotBridge?.destroy?.();
            try { window.SingYinInterfaceSound?.dispose(); } catch {}
            document.querySelectorAll('audio, video').forEach(media => {
              try {
                media.pause();
                media.removeAttribute('src');
                media.removeAttribute('data-sy-track-src');
                media.load();
              } catch {}
            });
            try { sessionStorage.clear(); } catch {}
            // Quasar must unmount its anchors while their targets still exist.
            try {
              window.socket?.off?.('disconnect');
              window.socket?.disconnect?.();
              if (typeof app !== 'undefined') app?.unmount?.();
            } catch (error) {
              console.error('Could not fully disconnect the closing view', error);
            }
            document.title = 'Service Weave';
            document.body.hidden = false;
            if (active) signOut();
            else showExit('closed');
          };

          const showExit = phase => {
            document.body.dataset.syLogout = phase;
            document.body.dataset.syAuthStatus = 'closed';
            const state = document.createElement('section');
            state.id = 'sy-auth-exit-state';
            state.setAttribute('role', 'alert');
            state.setAttribute('tabindex', '-1');
            const retry = phase === 'retry-required';
            const en = document.documentElement?.lang === 'en';
            const message = retry
              ? (en ? '<h1>Sign-out was not confirmed</h1><p>Retry before handing over this device.</p>'
                    : '<h1>登出尚未安全完成</h1><p>請重試，確認登出後才交出裝置。</p>')
              : phase === 'pending'
                ? (en ? '<h1>Confirming sign-out…</h1>' : '<h1>正在確認登出…</h1>')
                : (en ? '<h1>This page is closed</h1><p>Check that you have signed out before sharing this device.</p>'
                      : '<h1>此頁已關閉</h1><p>交出裝置前，請先確認已登出。</p>');
            const action = expectedMode === 'member' ? 'member-sign-out' : 'retry-sign-out';
            state.innerHTML = '<div class="sy-guest-capacity-card">' + message + (retry
              ? '<div class="sy-guest-capacity-actions"><button id="sy-auth-exit-retry" type="button" data-testid="' +
                action + '">' + (en ? 'Retry sign-out' : '重試登出') + '</button></div>' : '') + '</div>';
            // Remove headers, dialogs and portals too. Retry must never restore them.
            document.body.replaceChildren(state);
            const button = retry ? document.getElementById('sy-auth-exit-retry') : null;
            button?.addEventListener('click', () => signOut(true), {once: true});
            (button || state).focus();
          };

          const signOut = async (retry = false) => {
            showExit('pending');
            let destination = '/';
            const attempt = new AbortController();
            const timeout = window.setTimeout(() => attempt.abort(), 15_000);
            try {
              if (retry && expectedMode !== 'member') {
                // A changed mode or expiry rules out a retry. A match alone
                // cannot prove identity or protect a concurrent cookie change.
                const current = await fetch('/auth/status', {
                  credentials: 'same-origin', cache: 'no-store', redirect: 'error',
                  headers, signal: attempt.signal,
                });
                if ([403, 409].includes(current.status)) return showExit('closed');
                if (current.status === 401) {
                  // The matching session may already be revoked with cookie cleanup still pending.
                  const state = await current.json().catch(() => null);
                  if (state?.error !== 'session_revoked' || state.authenticated !== false) return showExit('closed');
                } else {
                  if (!current.ok) throw new Error('Status unavailable');
                  const status = await current.json();
                  if (status?.authenticated === false) return showExit('closed');
                  if (status?.authenticated !== true || !Number.isFinite(status.expiresAt)) {
                    throw new Error('Invalid status');
                  }
                  if (status.mode !== expectedMode || status.expiresAt !== principalExpiresAt) {
                    return showExit('closed');
                  }
                }
              }
              if (Number.isFinite(principalExpiresAt) && principalExpiresAt * 1000 <= Date.now()) {
                return showExit('closed');
              }
              const response = await fetch('/auth/logout', {
                method: 'POST',
                credentials: 'same-origin',
                cache: 'no-store',
                redirect: 'error',
                keepalive: true,
                headers, signal: attempt.signal,
              });
              if (response.status === 409) return showExit('closed');
              const result = response.ok ? await response.json() : null;
              if (result?.authenticated !== false) {
                throw new Error('Sign-out not confirmed');
              }
              if (result.redirect !== undefined && result.redirect !== '/') {
                if (!['/local/signed-out', '/auth/signed-out'].includes(result.redirect)) return showExit('closed');
                destination = result.redirect;
              }
            } catch {
              showExit('retry-required');
              return;
            } finally {
              clearTimeout(timeout);
            }
            window.location.replace(destination);
          };

          const invalidate = () => closeView(true);

          const scheduleExpiry = expiresAt => {
            if (!Number.isFinite(expiresAt)) return;
            clearTimeout(expiryTimer);
            // A different login's status cannot extend this page's lifetime.
            const deadline = Number.isFinite(principalExpiresAt)
              ? Math.min(expiresAt, principalExpiresAt) : expiresAt;
            expiryTimer = window.setTimeout(() => closeView(), Math.max(0, deadline * 1000 - Date.now()));
          };

          async function check() {
            if (stopped || checking || invalidating || document.visibilityState !== 'visible') return;
            pausePolling();
            checking = true;
            try {
              const response = await fetch('/auth/status', {
                // A language change can reload WebKit while this read is in flight.
                keepalive: true,
                method: 'GET',
                credentials: 'same-origin',
                cache: 'no-store',
                headers, redirect: 'error',
                signal: controller.signal,
              });
              if (stopped || invalidating) return;
              if ([401, 403, 409].includes(response.status)) {
                closeView();
                return;
              }
              let status = null;
              try { status = await response.json(); } catch {}
              if (stopped || invalidating) return;
              if (!response.ok || !status) return;
              const expiresAt = Number(status.expiresAt);
              const expired = Number.isFinite(expiresAt) && expiresAt <= Math.floor(Date.now() / 1000);
              if (status.authenticated !== true || status.mode !== expectedMode || expired) {
                closeView();
                return;
              }
              scheduleExpiry(expiresAt);
              document.body.dataset.syAuthStatus = 'verified';
              document.body.dataset.syAuthMode = expectedMode;
            } catch (error) {
              if (!stopped && !invalidating && error?.name !== 'AbortError') {
                document.body.dataset.syAuthStatus = 'temporarily-unavailable';
              }
            } finally {
              checking = false;
              schedulePoll();
            }
          }

          function onVisibility() {
            if (document.visibilityState === 'visible') {
              check();
            } else {
              // Keep the expiry timer and logout channel alive while idle.
              pausePolling();
            }
          }

          // A cached document may have missed a sign-out or a change of user.
          function onPageHide(event) {
            if (event.persisted) document.body.hidden = true;
          }
          function onPageShow(event) {
            if (!event.persisted) return;
            if (document.body.hidden) window.location.reload();
            else check();
          }

          channel?.addEventListener('message', event => {
            if (event.data?.type === 'close-session-view' && event.data.scope === scope) {
              closeView();
            } else if (event.data?.type === 'session-ended') {
              // Legacy senders lack a binding. Only recheck our own status.
              check();
            }
          });
          document.addEventListener('visibilitychange', onVisibility);
          window.addEventListener('focus', check);
          window.addEventListener('pagehide', onPageHide);
          window.addEventListener('pageshow', onPageShow);
          if (document.visibilityState === 'visible') {
            if (expectedMode !== 'member') initialTimer = window.setTimeout(check, 1_200);
          }
          scheduleExpiry(principalExpiresAt);
          window.__syAuthStatusCleanup = stop;
          window.__syInvalidateAuthSession = invalidate;
        })();
    """
    script = script.replace("__EXIT_SCOPE__", json.dumps(scope))
    script = script.replace("__EXPECTED_MODE__", json.dumps(access_mode.value))
    script = script.replace("__EXPIRES_AT__", json.dumps(expiry_epoch))
    ui.run_javascript(script)


def _install_mobile_select_focus() -> None:
    """Restore a mobile picker only when Quasar lost the original field."""
    # A selected QSelect can end in a hidden native select. Quasar's
    # last-child refocus lookup then misses its combobox on dialog close.
    ui.add_head_html("""<script>
        document.addEventListener('focusin', event => {
          const field = event.target;
          if (!field.matches?.('.q-select__dialog [role="combobox"][id]')) return;
          const dialog = field.closest('[id^="q-portal--dialog--"]');
          if (!dialog || dialog.dataset.syReturnFocus) return;
          const id = field.id;
          dialog.dataset.syReturnFocus = 'true';
          const closed = new MutationObserver(() => {
            if (dialog.isConnected) return;
            closed.disconnect();
            if (document.activeElement !== document.body) return;
            const source = document.getElementById(id);
            if (source?.matches('.q-select [role="combobox"]')) source.focus({preventScroll: true});
          });
          closed.observe(dialog.parentElement, {childList: true});
        }, true);
    </script>""", shared=False)


def _install_dirty_form_guard() -> None:
    """Let preference reloads detect trusted edits on either page surface."""
    # Install with the document, before fields are interactive. A queued socket
    # script can otherwise arrive after the first real input or picker action.
    ui.add_head_html(
        """<script>
        (() => {
          if (window.__syDirtyGuardInstalled) return;
          window.__syDirtyGuardInstalled = true;
          document.addEventListener('compositionstart', event => {
            if(event.isTrusted && event.target?.closest?.('#main-content'))document.body.dataset.syFormComposing='true';
          }, true);
          document.addEventListener('compositionend', event => {
            if(event.isTrusted && event.target?.closest?.('#main-content'))document.body.dataset.syFormComposing='false';
          }, true);
          const browseOnly = target => !!target?.closest?.('[data-sy-browse-only]');
          const markDirty = event => {
            if (event.isTrusted && event.target?.closest?.('#main-content') && !browseOnly(event.target)) {
              document.body.dataset.syFormDirty = 'true';
            }
          };
          document.addEventListener('input', markDirty, true);
          document.addEventListener('change', markDirty, true);
          document.addEventListener('dragstart', markDirty, true);
          // Quasar pickers emit Vue model updates rather than trusted DOM
          // change events. Observe the user's selection, not server renders.
          document.addEventListener('click', event => {
            if (!event.isTrusted || browseOnly(event.target)) return;
            const root = document.getElementById('main-content');
            if (!root) return;
            const toggle = event.target.closest('[role=checkbox],[role=radio],[role=switch],.weave-drag-handle');
            const option = event.target.closest('[role=option]');
            const ownOption = option && [...root.querySelectorAll('[role=combobox][aria-controls]')]
              .some(box => !browseOnly(box) && box.getAttribute('aria-controls').split(/\\s+/)
                .some(id => document.getElementById(id)?.contains(option)));
            if (toggle && root.contains(toggle) || ownOption) {
              document.body.dataset.syFormDirty = 'true';
            }
          }, true);
          document.addEventListener('keydown', event => {
            if (!event.isTrusted || !event.target.closest('#main-content') || browseOnly(event.target)) return;
            const box = event.target.closest('[role=combobox]');
            const toggle = event.target.closest('[role=checkbox],[role=radio],[role=switch]');
            if (box?.getAttribute('aria-expanded') === 'true' && ['Enter','Tab'].includes(event.key)
                || toggle && [' ','Enter','ArrowUp','ArrowDown','ArrowLeft','ArrowRight'].includes(event.key)) {
              document.body.dataset.syFormDirty = 'true';
            }
          }, true);
        })();
        </script>""", shared=False
    )


async def _reload_after_preference_change(change) -> bool:
    from nicegui_app.ui.trial_navigation import confirm_native_page_leave
    if not await confirm_native_page_leave(t('preference_reload_warning'), browser_handles_draft=False):
        return False
    change()
    # history.go(0) can leave WebKit on the same document after an in-page jump.
    ui.run_javascript("window.location.reload()")
    return True


def _navigate_with_sound(path: str) -> None:
    emit_interface_feedback("navigation")
    navigate_to(path)


async def _sync_preference_controls(
    controls, *, icon: str, label: str, pressed: bool
) -> None:  # type: ignore[no-untyped-def]
    await ui.run_javascript(
        "document.querySelectorAll('[data-sy-sound-toggle]').forEach(button => "
        f"window.__syIconMotion?.setPersistentGlyph(button, {json.dumps(icon)}, {{animate:true}}));"
    )
    for control in controls:
        button, show_label, tooltip = control[:3]
        state_label = control[3] if len(control) > 3 else None
        if state_label is None:
            button.set_text(label if show_label else "")
        else:
            state_label.set_text(t("mobile_setting_on") if pressed else t("mobile_setting_off"))
        button.props(
            f'icon={icon} aria-label="{attr(label)}" title="{attr(label)}" '
            f'aria-pressed={"true" if pressed else "false"}'
        )
        if tooltip is not None:
            tooltip.set_text(label)
        button.update()


async def _toggle_sound_feedback_with_preview(controls) -> None:  # type: ignore[no-untyped-def]
    """Update the preference in place so unfinished forms remain intact."""
    try:
        enabled = (await ui.run_javascript("return window.SingYinInterfaceSound?.read().sound_feedback === true;")) is True
        label = t("disable_sound_feedback") if enabled else t("enable_sound_feedback")
        await _sync_preference_controls(
            controls,
            icon="volume_up" if enabled else "volume_off",
            label=label,
            pressed=enabled,
        )
        if enabled:
            ui.notify(t("sound_feedback_on"), type="positive", timeout=2_500)
        else:
            ui.notify(t("sound_feedback_off"), type="info", timeout=2_500)
        ui.run_javascript("window.SingYinInterfaceSound?.syncControls();")
    except Exception:
        pass  # The native preference owner already acted; no form depends on this cosmetic sync.


def _current_theme_control(resolved_theme: str | None = None) -> tuple[str, str, bool]:
    """Describe current appearance while naming the button's next action."""

    resolved = resolved_theme if resolved_theme in {"light", "dark"} else current_theme()
    is_dark = resolved == "dark"
    return (
        "dark_mode" if is_dark else "light_mode",
        t("theme_switch_to_light") if is_dark else t("theme_switch_to_dark"),
        is_dark,
    )


def _mobile_theme_status() -> str:
    """Describe the stored appearance and its current system resolution."""

    resolved = current_theme()
    if theme_preference() == "system":
        return t("mobile_theme_auto_dark" if resolved == "dark" else "mobile_theme_auto_light")
    return t("mobile_theme_dark" if resolved == "dark" else "mobile_theme_light")


async def _sync_theme_controls(controls) -> None:  # type: ignore[no-untyped-def]
    icon, label, is_dark = _current_theme_control()
    await ui.run_javascript(
        "document.querySelectorAll('[data-sy-theme-toggle]').forEach(button => "
        f"window.__syIconMotion?.setPersistentGlyph(button, {json.dumps(icon)}, {{animate:true}}));"
    )
    for control in controls["buttons"]:
        button, show_label, tooltip = control[:3]
        state_label = control[3] if len(control) > 3 else None
        if state_label is None:
            button.set_text(label if show_label else "")
        else:
            state_label.set_text(_mobile_theme_status())
        button.props(
            f'icon={icon} aria-label="{attr(label)}" title="{attr(label)}" '
            f'data-theme-preference={theme_preference()} data-theme-resolved={"dark" if is_dark else "light"}'
        )
        if state_label is None:
            button.props(f'aria-pressed={"true" if is_dark else "false"}')
        else:
            button.props(remove="aria-pressed")
        if tooltip is not None:
            tooltip.set_text(label)
        button.update()


def _remember_system_theme_resolution(value: str) -> None:
    """Accept a browser media-query result only while the preference is unset."""

    if theme_preference() != "system" or value not in {"light", "dark"}:
        return
    if current_theme() == value:
        return
    set_system_theme_resolution(value)


def _render_system_theme_resolver() -> None:
    """Expose a hidden, validated bridge from browser resolution to Python."""

    if theme_preference() != "system":
        return
    with ui.element("div").classes("hidden").props(
        f"aria-hidden=true data-sy-theme-resolver data-server-resolved={current_theme()}"
    ):
        for value in ("light", "dark"):
            ui.button(
                on_click=lambda resolved=value: _remember_system_theme_resolution(resolved)
            ).props(
                f"tabindex=-1 aria-hidden=true data-sy-theme-resolve={value}"
            )


async def _toggle_theme_in_place(dark_mode, controls) -> None:  # type: ignore[no-untyped-def]
    """Persist the opposite of the browser-resolved appearance in one click."""

    if controls["busy"]:
        return
    controls["busy"] = True
    try:
        try:
            resolved = await ui.run_javascript(
                "window.__syThemeControls?.resolved?.() || "
                "(document.body.classList.contains('body--dark') || "
                "matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light')"
            )
        except Exception:  # pragma: no cover - browser disconnect fallback
            resolved = current_theme()
        if resolved not in {"light", "dark"}:
            resolved = current_theme()
        target = next_explicit_theme(str(resolved))
        set_theme_preference(target)
        is_dark = target == "dark"
        dark_mode.set_value(is_dark)
        apply_quasar_palette(is_dark)
        await _sync_theme_controls(controls)
        ui.run_javascript(
            f"window.__syThemeControls?.applyExplicit?.({json.dumps(target)}, "
            "{animate:true,broadcast:true});"
        )
    finally:
        controls["busy"] = False


def _install_theme_control_runtime() -> None:
    """Synchronise system resolution, state semantics and open browser tabs."""

    script = """
        (() => {
          window.__syThemeControlsCleanup?.();
          const controller = new AbortController();
          const signal = controller.signal;
          const media = matchMedia('(prefers-color-scheme: dark)');
          const palettes = {
            light: __QUASAR_LIGHT_PALETTE__,
            dark: __QUASAR_DARK_PALETTE__,
          };
          const applyQuasarPalette = theme => {
            document.documentElement.dataset.syResolvedTheme = theme;
            const palette = palettes[theme];
            if (!palette) return;
            for (const [name, value] of Object.entries(palette)) {
              const cssName = name.replaceAll('_', '-');
              if (typeof window.Quasar?.setCssVar === 'function') {
                window.Quasar.setCssVar(cssName, value, document.body);
              } else {
                document.body.style.setProperty(`--q-${cssName}`, value);
              }
            }
          };
          const channel = typeof BroadcastChannel === 'function'
            ? new BroadcastChannel('sing-yin:appearance:v1') : null;
          const buttons = () => [...document.querySelectorAll('[data-sy-theme-toggle]')];
          const resolver = () => document.querySelector('[data-sy-theme-resolver]');
          const explicitPreference = () => {
            // The persistent header remains authoritative when drawer controls
            // are mounted later with an older server-rendered preference.
            const value = (document.querySelector('[data-testid="theme-control"]') || buttons()[0])?.dataset.themePreference;
            return value === 'light' || value === 'dark' ? value : 'system';
          };
          const resolved = () => {
            const preference = explicitPreference();
            if (preference === 'light' || preference === 'dark') return preference;
            return media.matches ? 'dark' : 'light';
          };
          const sync = ({animate = false} = {}) => {
            const preference = explicitPreference();
            const current = resolved();
            const isDark = current === 'dark';
            document.documentElement.dataset.syResolvedTheme = current;
            for (const button of buttons()) {
              button.dataset.themePreference = preference;
              const label = (isDark ? button.dataset.actionLight : button.dataset.actionDark) || '';
              button.dataset.themeResolved = current;
              if (button.dataset.syThemePressed === 'true') {
                button.setAttribute('aria-pressed', String(isDark));
              } else {
                button.removeAttribute('aria-pressed');
              }
              button.setAttribute('aria-label', label);
              button.title = label;
              const nextIcon = isDark ? 'dark_mode' : 'light_mode';
              if (!window.__syIconMotion?.setPersistentGlyph(button, nextIcon, {animate})) {
                const icon = button.querySelector('.q-icon');
                if (icon) icon.textContent = nextIcon;
              }
              const content = button.dataset.syThemeShowLabel === 'true'
                ? button.querySelector('.q-btn__content') : null;
              const text = content?.querySelector('[data-sy-theme-label], span:not(.q-icon)');
              if (text) text.textContent = label;
              else if (content) {
                const textNode = [...content.childNodes].find(node =>
                  node.nodeType === Node.TEXT_NODE && node.textContent.trim());
                if (textNode) textNode.textContent = label;
              }
              const state = button.querySelector('[data-sy-theme-state]');
              if (state) {
                const stateKey = preference === 'system'
                  ? (isDark ? 'stateAutoDark' : 'stateAutoLight')
                  : (isDark ? 'stateDark' : 'stateLight');
                state.textContent = button.dataset[stateKey] || '';
              }
            }
          };
          const reconcileSystemResolution = () => {
            const host = resolver();
            if (!host || explicitPreference() !== 'system' || host.dataset.resolving === 'true') return;
            const browserResolved = media.matches ? 'dark' : 'light';
            if (host.dataset.serverResolved === browserResolved) return;
            applyQuasarPalette(browserResolved);
            if (window.Quasar?.Dark) window.Quasar.Dark.set(browserResolved === 'dark');
            host.dataset.serverResolved = browserResolved;
            sync({animate: false});
            const trigger = host.querySelector(`[data-sy-theme-resolve="${browserResolved}"]`);
            if (!trigger) return;
            host.dataset.resolving = 'true';
            trigger.click();
          };
          const applyExplicit = (theme, {animate = true, broadcast = false} = {}) => {
            if (theme !== 'light' && theme !== 'dark') return;
            for (const button of buttons()) button.dataset.themePreference = theme;
            applyQuasarPalette(theme);
            if (window.Quasar?.Dark) window.Quasar.Dark.set(theme === 'dark');
            sync({animate});
            if (broadcast) channel?.postMessage({type: 'appearance', theme});
          };
          let themeSyncFrame = 0;
          const scheduleThemeSync = () => {
            if (themeSyncFrame) return;
            themeSyncFrame = requestAnimationFrame(() => {
              themeSyncFrame = 0;
              sync();
            });
          };
          const observer = new MutationObserver(scheduleThemeSync);
          observer.observe(document.body, {attributes: true, attributeFilter: ['class']});
          media.addEventListener('change', () => {
            if (explicitPreference() === 'system') {
              sync();
              reconcileSystemResolution();
            }
          }, {signal});
          channel?.addEventListener('message', event => {
            if (event.data?.type === 'appearance') {
              applyExplicit(event.data.theme, {animate: true, broadcast: false});
            }
          }, {signal});
          window.__syThemeControls = {resolved, sync, applyExplicit, reconcileSystemResolution};
          window.__syThemeControlsCleanup = () => {
            if (themeSyncFrame) cancelAnimationFrame(themeSyncFrame);
            themeSyncFrame = 0;
            observer.disconnect();
            controller.abort();
            channel?.close();
            delete window.__syThemeControls;
          };
          sync({animate: false});
          reconcileSystemResolution();
        })();
        """
    script = script.replace(
        "__QUASAR_LIGHT_PALETTE__", json.dumps(QUASAR_LIGHT_PALETTE)
    ).replace("__QUASAR_DARK_PALETTE__", json.dumps(QUASAR_DARK_PALETTE))
    ui.run_javascript(script)


def _header_control_classes(kind: str) -> str:
    """Return one shared visual anatomy plus a restrained semantic variant."""

    return f"sy-header-control sy-header-control--{kind}"


def _render_mobile_setting_tile(
    *,
    kind: str,
    icon: str,
    title_key: str,
    value: str,
    action_label: str,
    test_id_prop: str,
    on_click,
    extra_props: str = "",
    pressed: bool | None = None,
) -> MobileSettingTile:  # type: ignore[no-untyped-def]
    """Render one state-first mobile control without desktop header anatomy."""

    pressed_prop = "" if pressed is None else f' aria-pressed={"true" if pressed else "false"}'
    button = ui.button(icon=icon, on_click=on_click).props(
        f'flat no-caps aria-label="{attr(action_label)}" title="{attr(action_label)}" '
        f'{test_id_prop}{pressed_prop} {extra_props}'.strip()
    ).classes(f"sy-mobile-setting-tile sy-mobile-setting-tile--{kind}")
    with button:
        with ui.element("span").classes("sy-mobile-setting-tile-copy"):
            ui.label(t(title_key)).classes("sy-mobile-setting-tile-title")
            value_label = ui.label(value).classes("sy-mobile-setting-tile-value")
    return MobileSettingTile(button=button, value_label=value_label)


def _render_mobile_drawer_tools(
    dark_mode,
    theme_controls,
    sound_controls,
) -> None:  # type: ignore[no-untyped-def]
    """Create only the disclosure; preferences are read on its first expansion."""
    with ui.element("section").classes("sy-mobile-drawer-tools").props(
        f'aria-label="{attr(t("mobile_quick_settings"))}" data-testid=mobile-drawer-tools'
    ):
        with ui.expansion(t("mobile_quick_settings"), value=False).classes(
            "sy-mobile-preferences w-full"
        ).props("data-testid=mobile-preferences") as preferences:
            # The expansion aligns children at their intrinsic width. Keep
            # shorter explicit-theme labels from shrinking every setting tile.
            content = ui.element("div").classes("w-full").props("data-testid=mobile-preferences-content")
        mounted = False

        def mount_preferences(event: events.ValueChangeEventArguments) -> None:
            nonlocal mounted
            if not event.value or mounted:
                return
            with content:
                _render_mobile_preference_controls(
                    current_page_context().principal.mode, dark_mode, theme_controls, sound_controls,
                )
            mounted = True
            # Browser appearance may have changed before these controls existed.
            ui.run_javascript("window.__syThemeControls?.sync({animate:false});")

        preferences.on_value_change(mount_preferences)
        preferences.on("before-hide", js_handler=f"""() => {{
            const root = document.getElementById('c{preferences.id}');
            const content = root?.querySelector('[data-testid="mobile-preferences-content"]');
            if (content?.contains(document.activeElement)) {{
                root.querySelector('.q-expansion-item__container > .q-item')?.focus({{preventScroll:true}});
            }}
        }}""")


def _render_maintenance_navigation(access_mode: AccessMode, active_path: str) -> None:
    """Keep technical destinations discoverable without mounting them on work pages."""
    pages = portal_pages_for(access_mode)
    if not pages:
        return
    technical = tuple(page for page in pages if page.route != "/platform")

    def render_link(page) -> None:
        button = ui.button(
            t(page.title_key), icon=page.icon,
            on_click=lambda: _navigate_with_sound(page.route),
        ).props("flat align=left").classes(
            "sy-nav-control sy-nav-portal w-full justify-start"
        ).style("color: var(--sy-nav-ink) !important")
        if page.route == active_path:
            button.classes("sy-nav-active").props("aria-current=page")

    def return_focus_on_collapse(expansion) -> None:
        expansion.on("before-hide", js_handler=f"""() => {{
            const root = document.getElementById('c{expansion.id}');
            const content = root?.querySelector('.q-expansion-item__content');
            if (content?.contains(document.activeElement)) {{
                root.querySelector('.q-expansion-item__container > .q-item')?.focus({{preventScroll:true}});
            }}
        }}""")

    with ui.element("section").classes("sy-sidebar-portals w-full").props(
        f'aria-label="{attr(t("nav_about_maintenance"))}" data-testid=sidebar-portals'
    ):
        with ui.expansion(
            t("nav_about_maintenance"), icon="info_outline",
            value=any(page.route == active_path for page in pages),
        ).classes("w-full").props("data-testid=maintenance-navigation") as about:
            content = ui.element("div").classes("w-full")
        mounted = False

        def mount_about() -> None:
            nonlocal mounted
            if mounted:
                return
            with content:
                for page in pages:
                    if page not in technical:
                        render_link(page)
                if technical:
                    with ui.expansion(
                        t("nav_technical_resources"),
                        value=any(page.route == active_path for page in technical),
                    ).classes("w-full").props("data-testid=technical-navigation") as details:
                        links = ui.element("div").classes("w-full")
                    details_mounted = False

                    def mount_details() -> None:
                        nonlocal details_mounted
                        if details_mounted:
                            return
                        with links:
                            for page in technical:
                                render_link(page)
                        details_mounted = True

                    details.on_value_change(lambda event: mount_details() if event.value else None)
                    return_focus_on_collapse(details)
                    if details.value:
                        mount_details()
            mounted = True

        about.on_value_change(lambda event: mount_about() if event.value else None)
        return_focus_on_collapse(about)
        if about.value:
            mount_about()


def _render_mobile_preference_controls(
    access_mode: AccessMode,
    dark_mode,
    theme_controls,
    sound_controls,
) -> None:  # type: ignore[no-untyped-def]
    """Mount current preference values once; retain controls while collapsed."""
    with ui.element("div").classes("sy-mobile-drawer-tools-grid"):
        _language_text, language_action = language_switch_copy(compact=False)
        _render_mobile_setting_tile(
            kind="language",
            icon="translate",
            title_key="mobile_setting_language",
            value=t(
                "mobile_setting_value_chinese"
                if current_locale() == "zh-HK"
                else "mobile_setting_value_english"
            ),
            action_label=language_action,
            test_id_prop="data-testid=mobile-language-control",
            on_click=lambda: _reload_after_preference_change(toggle_locale),
            extra_props=(
                "data-sy-icon-motion-role=toggle data-sy-icon-story-category=preview "
                "data-sy-icon-story-to=language"
            ),
        )
        sound_enabled = sound_feedback_enabled()
        sound_label = t("disable_sound_feedback") if sound_enabled else t("enable_sound_feedback")
        sound_tile = _render_mobile_setting_tile(
            kind="sound",
            icon="volume_up" if sound_enabled else "volume_off",
            title_key="mobile_setting_sound",
            value=t("mobile_setting_on" if sound_enabled else "mobile_setting_off"),
            action_label=sound_label,
            test_id_prop="data-testid=mobile-sound-control",
            on_click=lambda: _toggle_sound_feedback_with_preview(sound_controls),
            pressed=sound_enabled,
            extra_props=(
                f'data-sy-sound-toggle data-sy-sound-on="{attr(t("enable_sound_feedback"))}" '
                f'data-sy-sound-off="{attr(t("disable_sound_feedback"))}" data-sy-icon-motion-role=toggle '
                "data-sy-icon-story-category=persistent"
            ),
        )
        sound_controls.append((sound_tile.button, False, None, sound_tile.value_label))
        theme_icon, theme_label, _is_dark = _current_theme_control()
        theme_tile = _render_mobile_setting_tile(
            kind="theme",
            icon=theme_icon,
            title_key="mobile_setting_appearance",
            value=_mobile_theme_status(),
            action_label=theme_label,
            test_id_prop="data-testid=mobile-theme-control",
            on_click=lambda: _toggle_theme_in_place(dark_mode, theme_controls),
            extra_props=(
                f'data-sy-theme-toggle data-theme-preference={theme_preference()} '
                "data-sy-icon-motion-role=toggle data-sy-icon-motion-mode=persistent-rotary "
                "data-sy-icon-story-category=persistent "
                f'data-action-light="{attr(t("theme_switch_to_light"))}" '
                f'data-action-dark="{attr(t("theme_switch_to_dark"))}" '
                f'data-state-auto-light="{attr(t("mobile_theme_auto_light"))}" '
                f'data-state-auto-dark="{attr(t("mobile_theme_auto_dark"))}" '
                f'data-state-light="{attr(t("mobile_theme_light"))}" '
                f'data-state-dark="{attr(t("mobile_theme_dark"))}"'
            ),
        )
        theme_tile.value_label.props("data-sy-theme-state")
        theme_controls["buttons"].append(
            (theme_tile.button, False, None, theme_tile.value_label)
        )
        if access_mode in {AccessMode.ADMIN, AccessMode.GUEST}:
            _render_mobile_setting_tile(
                kind="account",
                icon="logout",
                title_key="mobile_setting_account",
                value=t(
                    "mobile_setting_account_guest"
                    if access_mode is AccessMode.GUEST
                    else "mobile_setting_account_admin"
                ),
                action_label=t("access_admin_logout"),
                test_id_prop="data-testid=mobile-administrator-logout",
                on_click=_sign_out,
            )


def _render_mobile_tabbar(
    drawer,
    active_path: str,
    access_mode: AccessMode,
) -> None:  # type: ignore[no-untyped-def]
    """Expose the three weekly destinations while keeping secondary pages in the drawer."""
    mobile_pages = mobile_navigation_for(access_mode)
    primary_paths = {page.route for page in mobile_pages}
    with ui.element("nav").classes("sy-mobile-tabbar").props(
        f'aria-label="{attr(t("mobile_primary_navigation"))}" data-testid=mobile-bottom-navigation'
    ):
        for page in mobile_pages:
            button = ui.button(
                t(page.title_key),
                icon=page.icon,
                on_click=lambda target=page.route: _navigate_with_sound(target),
            ).props(
                f'flat no-caps aria-label="{attr(t(page.title_key))}"'
            ).classes("sy-mobile-tab")
            if active_path == page.route:
                button.classes("sy-mobile-tab--active").props("aria-current=page")
        active_definition = page_definition(active_path)
        more_label = t("mobile_more")
        if active_path not in primary_paths and active_definition is not None:
            more_label = f'{more_label}: {t(active_definition.title_key)}'
        more = ui.button(t("mobile_more"), icon="menu").props(
            f'flat no-caps :ripple=false aria-label="{attr(more_label)}" aria-controls=main-navigation-drawer '
            f'aria-expanded=false data-testid=mobile-more data-sy-drawer-trigger=toggle '
            f'data-sy-drawer-open-label="{attr(more_label)}" '
            f'data-sy-drawer-close-label="{attr(t("close_navigation"))}" '
            'data-sy-icon-motion-role=menu data-sy-icon-story-category=persistent'
        ).classes("sy-mobile-tab")
        if active_path not in primary_paths:
            more.classes("sy-mobile-tab--active")


def _install_mobile_drawer_accessibility(drawer: ui.left_drawer) -> None:
    """Synchronise drawer state, keyboard escape and focus in the rendered browser."""

    ui.run_javascript(
        """
        (() => {
          const button = document.querySelector('[data-testid="mobile-more"]');
          const drawerButtons = () => [...document.querySelectorAll('[aria-controls="main-navigation-drawer"]')];
          const currentDrawer = () => document.getElementById('main-navigation-drawer');
          if (!button || !currentDrawer()) return;
          window.__syDrawerA11yCleanup?.();
          const controller = new AbortController();
          let settleFrame = 0;
          let focusFrame = 0;
          const moveFocus = target => {
            if (focusFrame) cancelAnimationFrame(focusFrame);
            focusFrame = requestAnimationFrame(() => {
              focusFrame = 0;
              if (!controller.signal.aborted && target?.isConnected && !target.closest('[inert]')) target.focus({preventScroll:true});
            });
          };
          let syncFrame = 0;
          let breakpointFrame = 0;
          let requestedOpen = null;
          const isMobile = () => matchMedia('(max-width: 900px)').matches;
          let mobileViewport = isMobile();
          const root = document.documentElement;
          const setMobileDrawerIntent = open => {
            root.classList.toggle('sy-mobile-drawer-intent-open', Boolean(open) && isMobile());
          };
          button.dataset.syDrawerA11y = 'ready';
          window.__syDrawerA11yOwner = button;
          const currentBackdrop = () => document.querySelector('.q-drawer__backdrop');
          const backdropVisible = () => {
            const backdrop = currentBackdrop();
            if (!(backdrop instanceof HTMLElement)) return false;
            const style = getComputedStyle(backdrop);
            return backdrop.getClientRects().length > 0 && style.display !== 'none' &&
              style.visibility !== 'hidden' && Number.parseFloat(style.opacity || '1') > .01;
          };
          const isDrawerVisible = () => {
            const drawer = currentDrawer();
            if (!drawer) return false;
            // CSS makes an unrequested phone drawer non-visible regardless of
            // QDrawer's desktop model. Avoid forcing initial page layout merely
            // to rediscover that invariant during the cold mount.
            if (isMobile() && !root.classList.contains('sy-mobile-drawer-intent-open')) return false;
            const bounds = drawer.getBoundingClientRect();
            const style = getComputedStyle(drawer);
            return style.visibility !== 'hidden' && style.display !== 'none' &&
              bounds.width > 0 && bounds.right > Math.min(44, bounds.width * .25);
          };
          const isOpen = () => isMobile() && isDrawerVisible() && backdropVisible();
          const setAttributeIfChanged = (element, name, value) => {
            if (element.getAttribute(name) !== value) element.setAttribute(name, value);
          };
          const focusable = () => {
            const drawer = currentDrawer();
            if (!drawer) return [];
            return [...drawer.querySelectorAll(
              'a[href], button:not([disabled]), [tabindex]:not([tabindex="-1"])'
            )].filter(element => element.getClientRects().length && getComputedStyle(element).visibility !== 'hidden');
          };
          const backgroundElements = () => [
            document.querySelector('.sy-app-header'),
            document.getElementById('main-content'),
            document.querySelector('.sy-page-footer'),
            document.querySelector('.sy-mobile-tabbar'),
            document.querySelector('.sy-status-stack')
          ].filter(element => element instanceof HTMLElement && !currentDrawer()?.contains(element));
          const setBackgroundInert = inert => {
            backgroundElements().forEach(element => {
              const keyboardOwnsTabbar = element.matches('.sy-mobile-tabbar')
                && document.documentElement.classList.contains('sy-mobile-keyboard-open');
              // Closing/reconciling the drawer must not release a terminal
              // Guest-capacity or sign-out surface's separate main-content lock.
              const terminalOwnsMain = element.id === 'main-content'
                && (document.body.dataset.syGuestCapacity === 'busy'
                  || document.getElementById('sy-auth-exit-state') !== null);
              if (inert || keyboardOwnsTabbar || terminalOwnsMain) {
                if (!element.inert) element.inert = true;
                setAttributeIfChanged(element, 'aria-hidden', 'true');
              } else {
                if (element.inert) element.inert = false;
                if (element.hasAttribute('aria-hidden')) element.removeAttribute('aria-hidden');
              }
            });
          };
          let observedShell = null;
          let observedBackdrop = null;
          const observer = new MutationObserver(() => scheduleSync(false));
          const observeShell = () => {
            const drawer = currentDrawer();
            if (!drawer) return;
            const shell = drawer.closest('.q-drawer');
            const backdrop = currentBackdrop();
            if (!shell || (shell === observedShell && backdrop === observedBackdrop)) return;
            observer.disconnect();
            observedShell = shell;
            observedBackdrop = backdrop;
            observer.observe(shell, {attributes: true, attributeFilter: ['class', 'style', 'aria-hidden']});
            if (backdrop instanceof HTMLElement) {
              observer.observe(backdrop, {attributes: true, attributeFilter: ['class', 'style', 'aria-hidden']});
            }
          };
          const sync = (focusDrawer = false) => {
            observeShell();
            const wasOpen = button.getAttribute('aria-expanded') === 'true';
            const renderedVisible = isDrawerVisible();
            const renderedState = renderedVisible && (!isMobile() || backdropVisible());
            const transitionOpen = typeof requestedOpen === 'boolean'
              ? requestedOpen
              : renderedState;
            const open = renderedState;
            drawerButtons().forEach(trigger => {
              const closeOnly = trigger.matches('[data-sy-drawer-trigger="close"]');
              setAttributeIfChanged(trigger, 'aria-expanded', String(open));
              const openLabel = trigger.dataset.syDrawerOpenLabel;
              const closeLabel = trigger.dataset.syDrawerCloseLabel;
              const accessibleLabel = open ? closeLabel : openLabel;
              if (!closeOnly && accessibleLabel) {
                setAttributeIfChanged(trigger, 'aria-label', accessibleLabel);
                setAttributeIfChanged(trigger, 'title', accessibleLabel);
              }
              const previous = trigger.dataset.syDrawerVisualOpen;
              const glyph = closeOnly || transitionOpen ? 'close' : 'menu';
              const icon = trigger.querySelector('.q-icon');
              if ((previous !== String(transitionOpen) || icon?.textContent !== glyph) && !window.__syIconMotion?.setPersistentGlyph(
                trigger,
                glyph,
                {animate: !closeOnly && previous !== undefined && previous !== String(transitionOpen)}
              )) {
                if (icon && icon.textContent !== glyph) icon.textContent = glyph;
              }
              if (previous !== String(transitionOpen)) {
                trigger.dataset.syDrawerVisualOpen = String(transitionOpen);
              }
            });
            const modalOpen = isMobile() && open;
            // Opening always exposes the dedicated close control. Avoid a
            // geometry scan of every navigation item after writing aria/inert.
            const initialFocus = focusDrawer && modalOpen
              ? currentDrawer()?.querySelector('[data-testid="mobile-drawer-close"]')
              : null;
            setBackgroundInert(modalOpen);
            document.documentElement.classList.toggle('sy-mobile-drawer-open', modalOpen);
            if (focusDrawer && renderedState) {
              const first = initialFocus || focusable()[0];
              // Visibility/ARIA remain based on rendered state. Focus follows
              // those writes in the next frame instead of forcing their layout.
              moveFocus(first);
            }
            if (isMobile() && wasOpen && !open && requestedOpen === null) moveFocus(button);
            return renderedState;
          };
          const scheduleSync = (focusDrawer = false) => {
            // The transition loop already performs one read/write pass per
            // frame. Mutation callbacks must not add a second layout pass.
            if (settleFrame || syncFrame) return;
            syncFrame = requestAnimationFrame(() => {
              syncFrame = 0;
              sync(focusDrawer);
            });
          };
          const settle = (expectedOpen, focusDrawer = false) => {
            if (focusFrame) cancelAnimationFrame(focusFrame);
            focusFrame = 0;
            if (settleFrame) cancelAnimationFrame(settleFrame);
            if (syncFrame) cancelAnimationFrame(syncFrame);
            syncFrame = 0;
            const returnFocusTarget = expectedOpen === false && isMobile() && button.getAttribute('aria-expanded') === 'true'
              ? button
              : null;
            requestedOpen = typeof expectedOpen === 'boolean' ? expectedOpen : null;
            const startedAt = performance.now();
            const tick = () => {
              if (controller.signal.aborted) return;
              const open = sync(focusDrawer && expectedOpen === true);
              if (expectedOpen === undefined || open === expectedOpen || performance.now() - startedAt >= 3000) {
                if (expectedOpen === false || (expectedOpen === true && !open)) {
                  setMobileDrawerIntent(false);
                }
                requestedOpen = null;
                settleFrame = 0;
                scheduleSync(false);
                if (expectedOpen === false && returnFocusTarget?.isConnected) {
                  moveFocus(returnFocusTarget);
                }
                return;
              }
              settleFrame = requestAnimationFrame(tick);
            };
            settleFrame = requestAnimationFrame(tick);
          };
          // QDrawer can recreate its content when crossing the breakpoint.
          // Delegate so the newly rendered close control retains its action.
          document.addEventListener('click', event => {
              const trigger = event.target instanceof Element
                ? event.target.closest('[aria-controls="main-navigation-drawer"]')
                : null;
              if (!(trigger instanceof HTMLElement)) return;
              // A choice made during a breakpoint change supersedes its queued reset.
              mobileViewport = isMobile();
              const currentIntent = typeof requestedOpen === 'boolean'
                ? requestedOpen
                : trigger.getAttribute('aria-expanded') === 'true';
              const expectedOpen = trigger.matches('[data-sy-drawer-trigger="close"]')
                ? false
                : !currentIntent;
              settle(expectedOpen, trigger === button && expectedOpen);
              setMobileDrawerIntent(expectedOpen);
              // QDrawer owns navigation locally; a late WebSocket echo must
              // never replay a toggle or replace the user's newer choice.
              runMethod(__DRAWER_ID__, expectedOpen ? 'show' : 'hide', []);
          }, {signal: controller.signal});
          document.addEventListener('click', event => {
            if (!(event.target instanceof Element) || !event.target.closest('.q-drawer__backdrop')) return;
            settle(false, false);
            setMobileDrawerIntent(false);
          }, {capture: true, signal: controller.signal});
          document.addEventListener('sy:drawer-settled', event => {
            if (event.detail?.id !== __DRAWER_ID__) return;
            if (!event.detail.open) {
              // QDrawer may finish entering mobile mode after an explicit open.
              // Apply that still-pending choice now; Escape/close clear it first.
              if (requestedOpen === true && isMobile()) {
                setMobileDrawerIntent(true);
                runMethod(__DRAWER_ID__, 'show', []);
                return;
              }
              setMobileDrawerIntent(false);
            }
            scheduleSync(false);
          }, {signal: controller.signal});
          document.addEventListener('keydown', event => {
            if (!isOpen() && !(event.key === 'Escape' && requestedOpen === true)) return;
            if (event.key === 'Escape') {
              event.preventDefault();
              const close = document.querySelector('[data-testid="mobile-drawer-close"]');
              if (close instanceof HTMLElement) close.click();
              else button.click();
              return;
            }
            if (event.key !== 'Tab') return;
            const items = focusable();
            if (!items.length) return;
            const drawer = currentDrawer();
            if (!drawer) return;
            const first = items[0]; const last = items[items.length - 1];
            if (event.shiftKey && (document.activeElement === first || !drawer.contains(document.activeElement))) {
              event.preventDefault(); last.focus({preventScroll: true});
            } else if (!event.shiftKey && (document.activeElement === last || !drawer.contains(document.activeElement))) {
              event.preventDefault(); first.focus({preventScroll: true});
            }
          }, {signal: controller.signal});
          const reconcileBreakpoint = () => {
            if (breakpointFrame) cancelAnimationFrame(breakpointFrame);
            breakpointFrame = requestAnimationFrame(() => {
              breakpointFrame = 0;
              const nextMobileViewport = isMobile();
              const viewportChanged = nextMobileViewport !== mobileViewport;
              const enteredMobileViewport = nextMobileViewport && !mobileViewport;
              mobileViewport = nextMobileViewport;
              if (viewportChanged) {
                requestedOpen = null;
                setMobileDrawerIntent(false);
              }
              if (enteredMobileViewport) {
                const close = document.querySelector('[data-testid="mobile-drawer-close"]');
                if (close instanceof HTMLElement) close.click();
                else settle(false, false);
                return;
              }
              scheduleSync(false);
            });
          };
          window.addEventListener('resize', reconcileBreakpoint, {passive: true, signal: controller.signal});
          window.__syDrawerA11yCleanup = () => {
            if (focusFrame) cancelAnimationFrame(focusFrame);
            focusFrame = 0;
            if (settleFrame) cancelAnimationFrame(settleFrame);
            if (syncFrame) cancelAnimationFrame(syncFrame);
            if (breakpointFrame) cancelAnimationFrame(breakpointFrame);
            settleFrame = 0;
            syncFrame = 0;
            breakpointFrame = 0;
            requestedOpen = null;
            setMobileDrawerIntent(false);
            observer.disconnect();
            observedShell = null;
            observedBackdrop = null;
            controller.abort();
            setBackgroundInert(false);
            document.documentElement.classList.remove('sy-mobile-drawer-open');
            if (window.__syDrawerA11yOwner === button) window.__syDrawerA11yOwner = null;
          };
          settle(undefined, false);
        })();
        """.replace("__DRAWER_ID__", str(drawer.id))
    )


def _install_mobile_viewport_accessibility() -> None:
    """Keep focused mobile fields visible above the on-screen keyboard."""

    ui.run_javascript(
        """
        (() => {
          window.__syMobileViewportCleanup?.();
          const visualViewport = window.visualViewport;
          if (!visualViewport) return;
          const controller = new AbortController();
          const root = document.documentElement;
          let revealTimer = 0;
          let viewportFrame = 0;
          let pendingReveal = false;
          const isMobile = () => matchMedia('(max-width: 900px)').matches;
          const activeField = () => {
            const target = document.activeElement;
            return target instanceof HTMLElement && target.matches('input, textarea, select, [contenteditable="true"]')
              ? target
              : null;
          };
          // Browser chrome, zoom and pinch-zoom can make innerHeight exceed the
          // visual viewport even when no software keyboard exists. Only a
          // focused editable control can open keyboard mode.
          const keyboardOpen = () => isMobile()
            && activeField() !== null
            && (window.innerHeight - visualViewport.height) > 132;
          const setTabbarUnavailable = unavailable => {
            const tabbar = document.querySelector('.sy-mobile-tabbar');
            if (!(tabbar instanceof HTMLElement)) return;
            const drawerOwnsTabbar = root.classList.contains('sy-mobile-drawer-open');
            const effectiveUnavailable = unavailable || drawerOwnsTabbar;
            tabbar.inert = effectiveUnavailable;
            if (effectiveUnavailable) tabbar.setAttribute('aria-hidden', 'true');
            else tabbar.removeAttribute('aria-hidden');
          };
          const scheduleReveal = target => {
            window.clearTimeout(revealTimer);
            revealTimer = window.setTimeout(() => {
              if (!keyboardOpen() || !(target instanceof HTMLElement)) return;
              if (!target.isConnected || document.activeElement !== target) return;
              target.scrollIntoView({
                block: 'center',
                inline: 'nearest',
                behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'
              });
            }, 120);
          };
          const sync = (reveal = false) => {
            // Reading VisualViewport after each inherited CSS-variable write
            // forces repeated whole-page layouts. Capture every metric first.
            const metrics = {
              layoutHeight: window.innerHeight,
              height: visualViewport.height,
              top: visualViewport.offsetTop,
              width: visualViewport.width,
              left: visualViewport.offsetLeft,
            };
            const open = isMobile() && activeField() !== null
              && metrics.layoutHeight - metrics.height > 132;
            root.classList.toggle('sy-mobile-keyboard-open', open);
            const variables = {
              '--sy-layout-viewport-height': metrics.layoutHeight,
              '--sy-visual-viewport-height': metrics.height,
              '--sy-visual-viewport-offset-top': metrics.top,
              '--sy-visual-viewport-width': metrics.width,
              '--sy-visual-viewport-offset-left': metrics.left,
              '--sy-visual-viewport-bottom-inset': Math.max(0, metrics.layoutHeight - metrics.height - metrics.top),
            };
            for (const [name, value] of Object.entries(variables)) {
              const pixels = `${Math.round(value)}px`;
              if (root.style.getPropertyValue(name) !== pixels) root.style.setProperty(name, pixels);
            }
            setTabbarUnavailable(open);
            if (open && reveal) scheduleReveal(activeField());
          };
          const scheduleSync = (reveal = false) => {
            pendingReveal ||= reveal;
            if (viewportFrame) return;
            viewportFrame = requestAnimationFrame(() => {
              viewportFrame = 0;
              const revealField = pendingReveal;
              pendingReveal = false;
              sync(revealField);
            });
          };
          const revealFocusedControl = event => {
            const target = event.target;
            if (!(target instanceof HTMLElement)) return;
            if (target.matches('input, textarea, select, [contenteditable="true"]')) {
              scheduleReveal(target);
              return;
            }
            // After a field loses focus the keyboard may still occupy part of
            // the layout viewport. Keep the next action above the bottom bar.
            if (!isMobile() || !target.matches(':focus-visible') || !target.closest('main#main-content') ||
                !target.matches('button, a[href], [role="button"], [role="tab"], [role="checkbox"]')) return;
            const bar = document.querySelector('.sy-mobile-tabbar');
            const bottom = visualViewport.offsetTop + visualViewport.height;
            const limit = bar && !bar.inert ? Math.min(bottom, bar.getBoundingClientRect().top) : bottom;
            const edge = target.getBoundingClientRect().bottom;
            if (limit > 0 && edge > limit) {
              window.scrollBy({top: Math.ceil(edge - limit) + 12, behavior: 'instant'});
            }
          };
          visualViewport.addEventListener('resize', () => scheduleSync(true), {passive: true, signal: controller.signal});
          visualViewport.addEventListener('scroll', () => scheduleSync(false), {passive: true, signal: controller.signal});
          document.addEventListener('focusin', revealFocusedControl, {signal: controller.signal});
          window.addEventListener('orientationchange', () => scheduleSync(true), {passive: true, signal: controller.signal});
          window.__syMobileViewportCleanup = () => {
            controller.abort();
            window.clearTimeout(revealTimer);
            if (viewportFrame) cancelAnimationFrame(viewportFrame);
            viewportFrame = 0;
            pendingReveal = false;
            setTabbarUnavailable(false);
            root.classList.remove('sy-mobile-keyboard-open');
            root.style.removeProperty('--sy-layout-viewport-height');
            root.style.removeProperty('--sy-visual-viewport-height');
            root.style.removeProperty('--sy-visual-viewport-offset-top');
            root.style.removeProperty('--sy-visual-viewport-width');
            root.style.removeProperty('--sy-visual-viewport-offset-left');
            root.style.removeProperty('--sy-visual-viewport-bottom-inset');
          };
          scheduleSync(false);
        })();
        """
    )


def _install_route_focus_management() -> None:
    """Move keyboard and screen-reader context to the new page after navigation."""
    from nicegui_app.ui.navigation import install_route_focus_management
    install_route_focus_management()


def _prefer_domain_page_heading(content, context_heading) -> None:
    """Keep the original page's H1; the shared title is then context only."""
    for element in content.descendants():
        if element is context_heading:
            continue
        if element.tag == 'h1' or (element.props.get('role') == 'heading'
                and str(element.props.get('aria-level')) == '1'):
            context_heading.props(remove='role aria-level')
            if 'trial-operator-heading' in context_heading.classes:
                context_heading.classes('text-sm font-semibold text-[var(--sy-muted)]',
                                        remove='trial-operator-heading')
            return


@contextmanager
def page_shell(active_path: str, *, compact: bool = True, workspace: bool = True) -> Iterator[None]:
    page_context = current_page_context()
    if active_path in {"/", "/rosters"}:
        from nicegui_app.ui.bootstrap_hint import add_quasar_bootstrap_hint
        add_quasar_bootstrap_hint()
    from nicegui_app.ui.preferences import install_browser_audio_preferences
    install_browser_audio_preferences()
    adopt_verified_theme_handoff(page_context)
    dark_mode = apply_theme()
    if workspace:
        from pathlib import Path
        ui.add_css(Path(__file__).with_name("workbench.css").read_text(encoding="utf-8"))
        ui.add_css(Path(__file__).with_name("workbench_controls.css").read_text(encoding="utf-8"))
    document_language = "en" if current_locale() == "en" else "zh-Hant-HK"
    ui.run_javascript(f"document.documentElement.lang = {document_language!r};")
    _install_dirty_form_guard()
    _install_mobile_select_focus()
    application_mode = current_application_mode()
    access_mode = page_context.principal.mode
    active_page = page_definition(active_path)
    if active_page is None:
        raise RuntimeError(f"Page shell route is missing from PageDefinition: {active_path}")
    if not active_page.is_visible_to(access_mode):
        raise PermissionError(f"Page shell route is not visible to {access_mode.value}: {active_path}")
    if active_page.required_capability is not None:
        page_context.require(active_page.required_capability)
    title_key = active_page.title_key
    chapter, navigation_group_key, active_icon = _navigation_context(active_path, access_mode)
    page_kind = active_page.page_kind.value
    resolved_music_context = active_page.music_context
    page_slug = _page_slug(active_path)
    _install_guest_snapshot_bridge(access_mode)
    _install_auth_status_monitor(page_context.principal)
    # The explicit local synthetic operator uses the same role-page shell.
    # Route/capability checks above and the original guarded workflow remain
    # authoritative; this branch changes presentation, never the access mode.
    from nicegui_app.ui.trial_navigation import navigation_context, render as render_role_navigation
    # Every shell below supplies the main landmark inside NiceGUI's QPage.
    ui.context.client.content.parent_slot.parent.props('role=presentation')
    role_navigation = navigation_context() if access_mode is AccessMode.ADMIN else None
    if role_navigation is not None and role_navigation['role'] == 'operator':
        if not workspace:
            from pathlib import Path
            ui.add_css(Path(__file__).with_name("workbench_controls.css").read_text(encoding="utf-8"))
        ui.add_head_html(f"<script>document.documentElement.lang = {document_language!r};</script>", shared=False)
        role_navigation = {**role_navigation, 'musicContext': resolved_music_context}
        maintenance = get_workflow().maintenance_status()
        with ui.column().classes('member-surface workbench-controls trial-operator-shell w-full') as frame:
            render_role_navigation(frame, t(title_key), dark_mode=dark_mode, context=role_navigation)
            with ui.element('main').props('id=main-content tabindex=-1').props(
                f'data-sy-page="{page_slug}" data-sy-page-kind="{page_kind}" '
                f'data-sy-mode="{access_mode.value}" data-sy-workspace="{str(workspace).lower()}"'
            ).classes(
                f'trial-page-content sy-main sy-page-shell sy-page-{page_slug} '
                f'sy-page-kind-{page_kind} sy-page-domain-{chapter:02d} '
                f'sy-mode-{access_mode.value} w-full'
            ) as operator_content:
                context_heading = ui.label(t(title_key)).classes('trial-operator-heading').props(
                    'role=heading aria-level=1 data-testid=operator-page-title')
                if application_mode.is_practice:
                    with ui.element('section').classes('trial-operator-status').props(
                            'role=status data-testid=practice-mode-banner'):
                        ui.label(t('practice_mode_title')).classes('font-semibold')
                        ui.label(t('practice_mode_body'))
                if maintenance.active:
                    with ui.element('section').classes('trial-operator-status').props(
                            'role=alert data-testid=maintenance-mode-banner'):
                        ui.label(t('maintenance_mode_title')).classes('font-semibold')
                        ui.label(t('maintenance_recovery_body') if maintenance.recovery_required
                            else t('maintenance_mode_body'))
                yield
                _prefer_domain_page_heading(operator_content, context_heading)
            with ui.element('footer').classes('trial-page-footer').props(
                    'role=contentinfo data-testid=page-copyright'):
                ui.label(t('copyright_notice'))
        ui.element('div').props(
            f'id=sy-route-progress role=status aria-live=polite aria-hidden=true '
            f'aria-label="{attr(t("route_loading"))}" data-active=false'
        ).classes('sy-route-progress')
        install_route_progress_runtime()
        _install_mobile_viewport_accessibility()
        _install_route_focus_management()
        return
    theme_controls = {"buttons": [], "busy": False}
    sound_controls = []
    drawer = ui.left_drawer(value=False, bordered=False).props(
        f'show-if-above breakpoint=900 :width="Quasar.Screen.width <= 900 ? Math.min(320, Quasar.Screen.width * .88) : {208 if workspace else DESKTOP_DRAWER_WIDTH_PX}" role=navigation '
        f'id=main-navigation-drawer aria-label="{attr(t("main_navigation"))}" '
        ':model-value="null"'
    ).classes("sy-sidebar bg-[var(--sy-surface)]")
    # Null selects QDrawer's own browser state. NiceGUI's mirrored Python value
    # is not authoritative for navigation, so delayed server renders cannot
    # reopen a closed drawer. Use public QDrawer methods and lifecycle events.
    for event_name, opened in (("show", "true"), ("hide", "false")):
        drawer.on(event_name, js_handler=(
            "() => document.dispatchEvent(new CustomEvent('sy:drawer-settled', "
            f"{{detail: {{id: {drawer.id}, open: {opened}}}}}))"
        ))
    with drawer:
        with ui.column().classes("sy-sidebar-body w-full gap-1 p-4"):
            with ui.element("section").classes("sy-sidebar-brand"):
                ui.button(icon="close").props(
                    f'flat round :ripple=false aria-label="{attr(t("close_navigation"))}" '
                    f'title="{attr(t("close_navigation"))}" aria-controls=main-navigation-drawer '
                    'aria-expanded=false data-testid=mobile-drawer-close data-sy-drawer-trigger=close '
                    'data-sy-icon-motion-role=menu data-sy-icon-story-category=static'
                ).classes("sy-icon-control sy-mobile-drawer-close").tooltip(t("close_navigation"))
                with ui.row().classes("sy-brand-lockup items-center gap-3 mb-2"):
                    render_service_weave_mark(context="navigation", test_id="navigation-product-mark")
                    with ui.column().classes("sy-brand-copy gap-0 min-w-0"):
                        ui.label("服事經緯" if workspace else t("service_weave_name")).classes("sy-brand-eyebrow")
                        ui.label("Service Weave" if workspace else t("app_name")).classes("text-base font-bold leading-tight sy-fg-stable")
                if not workspace:
                    ui.label(t("service_principle")).classes("sy-brand-principle text-xs italic text-[var(--sy-muted)] mb-5")
            with ui.element("div").classes("sy-sidebar-navigation"):
                def links(pages):
                    for page in pages:
                        button = ui.button(
                            t(page.title_key),
                            icon=page.icon,
                            on_click=lambda target=page.route: _navigate_with_sound(target),
                        ).props("flat align=left").classes(
                            "sy-nav-control w-full justify-start"
                        ).style("color: var(--sy-nav-ink) !important")
                        if page.route == active_path:
                            button.classes("sy-nav-active").props("aria-current=page")
                if workspace:
                    primary = mobile_navigation_for(access_mode)
                    primary_paths = {page.route for page in primary}
                    links(primary)
                    with ui.expansion("更多功能" if current_locale() != "en" else "More tools",
                            value=active_path not in primary_paths).classes("w-full").props("data-testid=workbench-more-tools") as more_tools:
                        secondary = ui.column().classes("w-full gap-1")
                    mounted = [False]
                    def mount_secondary(event=None):
                        if (event is not None and not event.value) or mounted[0]:
                            return
                        mounted[0] = True
                        primary_paths = {page.route for page in primary}
                        with secondary:
                            for _, pages in navigation_groups_for(access_mode):
                                links(tuple(page for page in pages if page.route not in primary_paths))
                            _render_maintenance_navigation(access_mode, active_path)
                    more_tools.on_value_change(mount_secondary)
                    if more_tools.value:
                        mount_secondary()
                else:
                    for group_index, (group_key, pages) in enumerate(navigation_groups_for(access_mode), start=1):
                        ui.label(t(group_key)).classes("sy-nav-section").props(f'data-sy-section="{group_index:02d}"')
                        links(pages)
                    _render_maintenance_navigation(access_mode, active_path)
                _render_mobile_drawer_tools(dark_mode, theme_controls, sound_controls)
            with ui.element("div").classes("sy-sidebar-footer"):
                ui.label(t("copyright_notice")).classes("sy-sidebar-footer-copy")
    with ui.header(elevated=False).classes("sy-app-header bg-[var(--sy-surface)] border-b border-[var(--sy-line)]"):
        skip_link = ui.link(t("skip_to_content"), "#main-content").classes("sy-skip-link")
        skip_link.on(
            "click",
            lambda: ui.run_javascript(
                "const main=document.getElementById('main-content'); if(main){main.focus({preventScroll:true}); main.scrollIntoView();}"
            ),
        )
        with ui.row().classes("sy-header-bar w-full items-center justify-between"):
            with ui.row().classes("sy-header-leading items-center gap-2"):
                ui.button(icon="menu").props(
                    f'flat round aria-label="{attr(t("open_navigation"))}" aria-controls=main-navigation-drawer '
                    f'aria-expanded=true data-testid=desktop-drawer-trigger data-sy-drawer-trigger=toggle '
                    f'data-sy-drawer-open-label="{attr(t("open_navigation"))}" '
                    f'data-sy-drawer-close-label="{attr(t("close_navigation"))}" '
                    'data-sy-icon-motion-role=menu data-sy-icon-story-category=persistent'
                ).classes("sy-icon-control sy-desktop-drawer-trigger").style("color: var(--sy-nav-ink) !important")
                with ui.column().classes("sy-header-context gap-0 min-w-0"):
                    context_heading = ui.label(t(title_key)).classes("sy-header-title text-lg font-semibold").props("role=heading aria-level=1")
            with ui.row().classes("sy-header-tools items-center gap-1"):
                if resolved_music_context:
                    render_page_music_control(resolved_music_context)
                from nicegui_app.ui.site_appearance import render_site_appearance
                render_site_appearance()
                with ui.row().classes("sy-desktop-header-controls items-center gap-1"):
                    if access_mode is AccessMode.ADMIN:
                        ui.badge(t("access_admin_signed_in"), color="positive").props(
                            f'outline aria-label="{attr(t("access_admin_mode"))}" data-testid=administrator-mode'
                        ).classes("sy-status-badge")
                        ui.button(
                            icon="logout",
                            on_click=_sign_out,
                        ).props(
                            f'flat round aria-label="{attr(t("access_admin_logout"))}" '
                            f'title="{attr(t("access_admin_logout"))}" data-testid=administrator-logout'
                        ).classes(_header_control_classes("logout")).tooltip(t("access_admin_logout"))
                    elif access_mode is AccessMode.GUEST:
                        ui.badge(t("access_guest_signed_in"), color="warning").props(
                            f'outline aria-label="{attr(t("access_guest_mode"))}" data-testid=guest-mode'
                        ).classes("sy-status-badge")
                        ui.button(
                            icon="logout",
                            on_click=_sign_out,
                        ).props(
                            f'flat round aria-label="{attr(t("access_admin_logout"))}" '
                            f'title="{attr(t("access_admin_logout"))}" data-testid=guest-logout'
                        ).classes(_header_control_classes("logout")).tooltip(t("access_admin_logout"))
                    language_text, language_action = language_switch_copy(compact=True)
                    ui.button(
                        language_text,
                        icon="translate",
                        on_click=lambda: _reload_after_preference_change(toggle_locale),
                    ).props(
                        f'flat dense no-caps data-testid=language-control aria-label="{attr(language_action)}" '
                        f'title="{attr(language_action)}" data-sy-icon-motion-role=toggle '
                        'data-sy-icon-story-category=preview data-sy-icon-story-to=language'
                    ).classes(_header_control_classes("language"))
                    sound_icon = "volume_up" if sound_feedback_enabled() else "volume_off"
                    sound_tooltip = (
                        t("disable_sound_feedback")
                        if sound_feedback_enabled()
                        else t("enable_sound_feedback")
                    )
                    sound_button = ui.button(
                        icon=sound_icon,
                        on_click=lambda: _toggle_sound_feedback_with_preview(sound_controls),
                    ).props(
                        f'flat round aria-label="{attr(sound_tooltip)}" title="{attr(sound_tooltip)}" '
                        f'aria-pressed={"true" if sound_feedback_enabled() else "false"} data-testid=sound-control '
                        f'data-sy-sound-toggle data-sy-sound-on="{attr(t("enable_sound_feedback"))}" '
                        f'data-sy-sound-off="{attr(t("disable_sound_feedback"))}" '
                        'data-sy-icon-motion-role=toggle data-sy-icon-story-category=persistent'
                    ).classes(_header_control_classes("sound"))
                    with sound_button:
                        sound_tooltip_element = ui.tooltip(sound_tooltip)
                    sound_controls.append((sound_button, False, sound_tooltip_element))
                    theme_icon, tooltip, is_dark = _current_theme_control()
                    theme_button = ui.button(
                        icon=theme_icon,
                        on_click=lambda: _toggle_theme_in_place(dark_mode, theme_controls),
                    ).props(
                        f'flat round aria-label="{attr(tooltip)}" title="{attr(tooltip)}" '
                        f'aria-pressed={"true" if is_dark else "false"} data-testid=theme-control '
                        f'data-sy-theme-toggle data-sy-theme-pressed=true '
                        f'data-theme-preference={theme_preference()} '
                        'data-sy-icon-motion-role=toggle data-sy-icon-motion-mode=persistent-rotary '
                        'data-sy-icon-story-category=persistent '
                        f'data-action-light="{attr(t("theme_switch_to_light"))}" '
                        f'data-action-dark="{attr(t("theme_switch_to_dark"))}"'
                    ).classes(_header_control_classes("theme"))
                    theme_controls["buttons"].append((theme_button, False, None))
    ui.element("div").props(
        f'id=sy-route-progress role=status aria-live=polite aria-hidden=true '
        f'aria-label="{attr(t("route_loading"))}" data-active=false'
    ).classes("sy-route-progress")
    install_route_progress_runtime()
    _render_system_theme_resolver()
    _install_theme_control_runtime()
    maintenance = get_workflow().maintenance_status()
    if application_mode.is_practice or access_mode is AccessMode.GUEST or maintenance.active:
        with ui.element("div").classes("sy-status-stack").props(
            f'role=region aria-label="{attr(t("system_status"))}" data-testid=system-status-stack'
        ):
            if application_mode.is_practice:
                with ui.element("section").props(
                    "data-testid=practice-mode-banner role=status aria-live=polite"
                ).classes("sy-practice-banner"):
                    ui.icon("science").classes("sy-practice-banner-icon").props("aria-hidden=true")
                    with ui.column().classes("gap-0 min-w-0"):
                        ui.label(t("practice_mode_title")).classes("sy-practice-banner-title")
                        ui.label(t("practice_mode_body")).classes("sy-practice-banner-copy")
            if access_mode is AccessMode.GUEST:
                with ui.element("section").props(
                    "data-testid=guest-mode-banner role=status aria-live=polite"
                ).classes("sy-practice-banner sy-guest-banner"):
                    ui.icon("science").classes("sy-practice-banner-icon").props("aria-hidden=true")
                    with ui.column().classes("gap-0 min-w-0"):
                        ui.label(t("access_guest_mode")).classes("sy-practice-banner-title")
                        ui.label(t("access_guest_mode_body")).classes("sy-practice-banner-copy")
            if maintenance.active:
                with ui.element("section").props(
                    "data-testid=maintenance-mode-banner role=alert aria-live=assertive"
                ).classes("sy-maintenance-banner"):
                    ui.icon("engineering").classes("sy-practice-banner-icon").props("aria-hidden=true")
                    with ui.column().classes("gap-0 min-w-0"):
                        ui.label(t("maintenance_mode_title")).classes("sy-practice-banner-title")
                        ui.label(
                            t("maintenance_recovery_body")
                            if maintenance.recovery_required
                            else t("maintenance_mode_body")
                        ).classes("sy-practice-banner-copy")
    with ui.element("main").props("id=main-content tabindex=-1").props(
        f'data-sy-page="{page_slug}" data-sy-page-kind="{page_kind}" '
        f'data-sy-mode="{access_mode.value}" data-sy-workspace="{str(workspace).lower()}"'
    ).classes(
        f"sy-main sy-page-shell sy-page-{page_slug} "
        f"sy-page-kind-{page_kind} sy-page-domain-{chapter:02d} "
        f"sy-mode-{access_mode.value} w-full gap-6"
    ) as content:
        if not compact:
            with ui.element("div").classes("sy-page-context").props("aria-hidden=true"):
                ui.label(f"{chapter:02d}").classes("sy-page-context-index")
                ui.icon(active_icon).classes("sy-page-context-icon")
                ui.label(t(navigation_group_key)).classes("sy-page-context-label")
                ui.element("span").classes("sy-page-context-line")
        if not compact and active_page.atmosphere_presentation == "shell":
            with ui.element("div").classes(
                "sy-page-atmosphere"
            ).props(
                f'aria-hidden=true data-sy-atmosphere-slot="{active_page.atmosphere_slot}" '
                'data-sy-atmosphere-presentation=shell'
            ).style(
                f"--sy-page-atmosphere-image: var(--sy-image-{active_page.atmosphere_slot})"
            ):
                with ui.row().classes("sy-page-atmosphere-copy items-center gap-3 no-wrap"):
                    ui.icon(active_icon).classes("sy-page-atmosphere-icon")
                    with ui.column().classes("gap-0 min-w-0"):
                        ui.label(t(navigation_group_key)).classes("sy-page-atmosphere-kicker")
                        ui.label(t(title_key)).classes("sy-page-atmosphere-title")
        yield
    _prefer_domain_page_heading(content, context_heading)
    with ui.element("footer").props("role=contentinfo data-testid=page-copyright").classes("sy-page-footer"):
        if not compact:
            ui.link(t("devotional"), "/devotional").classes("min-h-11 inline-flex items-center").props("data-testid=optional-reading")
        ui.label(t("copyright_notice")).classes("sy-page-footer-copyright")
    _render_mobile_tabbar(drawer, active_path, access_mode)
    _install_mobile_drawer_accessibility(drawer)
    _install_mobile_viewport_accessibility()
    _install_route_focus_management()
