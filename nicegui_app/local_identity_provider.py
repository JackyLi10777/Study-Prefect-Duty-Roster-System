"""Fixed loopback synthetic provider for the admitted local-delivery composition.

This issues existing Member-v3 evidence and, only when explicitly composed,
the existing ADMIN evidence for a separate local synthetic operator.
It supplies no Production identity,
role grant, proxy trust, password input, or fallback for the normal entrypoint.
"""
from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, asdict, replace
import hashlib
import hmac
from http.cookies import SimpleCookie, CookieError
import html
import json
from math import ceil
import os
from pathlib import Path
import re
import secrets
from threading import RLock
import time
from urllib.parse import parse_qsl

from nicegui_app.access_context import session_view_scope
from nicegui_app.gateway_identity import ORIGIN_PRINCIPAL_VERSION, origin_request_binding, verify_origin_principal

ROLES = {
    "head": ("Head Study Prefect", "/members/head"),
    "member": ("成員 A / Member A", "/members"),
    "member_counterpart": ("成員 B / Member B", "/members"),
    "teacher": ("老師 / Teacher", "/members/rosters"),
}
OPERATOR_ROLE = "operator"
MAINTENANCE_PATH = "/local/maintenance"
_RETIRED_ADMIN = "system_administrator"
COOKIE = "sw_local_session"
CHALLENGE = "sw_local_challenge"
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{43}$")
_SID = re.compile(r"^[A-Za-z0-9_-]{22}$")
_HEX = re.compile(r"^[a-f0-9]{64}$")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def derive(secret, purpose):
    return hmac.new(secret, b"service-weave-local-delivery-v1\0" + purpose.encode("ascii"), hashlib.sha256).digest()


def _b64(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate evidence field.")
        result[key] = value
    return result


def plain_file(path):
    path = Path(path)
    for parent in (path, *path.parents):
        info = parent.lstat()
        if parent.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("Local state has an unsupported reparse point.")
    info = path.stat()
    if not path.is_file() or info.st_nlink != 1:
        raise ValueError("Local state must be a single-link ordinary file.")
    return path


def read_sealed(path, key):
    path = plain_file(path)
    if path.stat().st_size > 65536:
        raise ValueError("Local evidence exceeds its bound.")
    record = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique,
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Invalid number.")))
    if (type(record) is not dict or set(record) != {"value", "mac"}
            or type(record["mac"]) is not str or _HEX.fullmatch(record["mac"]) is None):
        raise ValueError("Local evidence shape is invalid.")
    expected = hmac.new(key, canonical(record["value"]), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, record["mac"]):
        raise ValueError("Local evidence authentication failed.")
    return record["value"]


def write_sealed(path, key, value, *, create=False):
    path = Path(path)
    for parent in path.parents:
        info = parent.lstat()
        if parent.is_symlink() or not parent.is_dir() or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("Local state parent is not an ordinary directory.")
    if not create:
        plain_file(path)
    payload = canonical({"value": value, "mac": hmac.new(key, canonical(value), hashlib.sha256).hexdigest()})
    if len(payload) > 65536:
        raise ValueError("Local evidence exceeds its bound.")
    temporary = path if create else path.with_name(path.name + ".pending-" + secrets.token_hex(8))
    # Directory ACL comes from the qualified installer, not a Python mode claim.
    with temporary.open("xb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    plain_file(temporary)
    if not create:
        os.replace(temporary, path)


@dataclass(frozen=True)
class Session:
    role: str
    sid: str
    issued: int
    expires: int
    boot: str
    ended: bool = False


class _SessionChanged(Exception):
    """The view cannot be matched to the request cookie."""


class LocalIdentityProvider:
    """Opaque bounded sessions; all positive authority comes from current domain checks."""
    def __init__(self, *, secret, directory, templates, host, authorize, revoke, stopped=None,
                 operator_authorize=None):
        if type(secret) is not bytes or len(secret) != 64 or set(templates) != set(ROLES):
            raise ValueError("The fixed synthetic provider is not prepared.")
        if not re.fullmatch(r"127\.0\.0\.1:808[1-9]", host):
            raise ValueError("Use the fixed admitted loopback port.")
        if operator_authorize is not None and not callable(operator_authorize):
            raise ValueError("The optional operator requires its own current-authority check.")
        self.host, self.origin = host, "http://" + host
        self.templates = templates
        self.authorize, self.revoke = authorize, revoke
        self.operator_authorize = operator_authorize
        self.roles = dict(ROLES)
        self.operator_subject = templates["head"]["subject"]
        self.stopped = stopped or (lambda _: None)
        self.boot = secrets.token_hex(16)
        self.signing = derive(secret, "origin-signing").hex()
        self.key = derive(secret, "provider-sessions")
        self.owner_key = derive(secret, "demo-owner")
        self.environment = {"ORIGIN_PRINCIPAL_SECRET": self.signing, "MEMBER_ACCESS_ENABLED": "1",
            "AUTH_EPOCH": "1", "ORIGIN_PRINCIPAL_KID": "local-delivery-v1"}
        self.path = Path(directory) / "local-sessions.json"
        self.lock = RLock()
        self.challenges = {}
        self.rows = {}
        if self.path.exists():
            self.rows = self._read()
        else:
            write_sealed(self.path, self.key, {"schemaVersion": 1, "sessions": {}}, create=True)

    def _read(self):
        value = read_sealed(self.path, self.key)
        if (type(value) is not dict or set(value) != {"schemaVersion", "sessions"}
                or type(value["schemaVersion"]) is not int or value["schemaVersion"] != 1):
            raise ValueError("Session evidence version is invalid.")
        rows = value["sessions"]
        if type(rows) is not dict or len(rows) > 128:
            raise ValueError("Session evidence exceeds its bound.")
        result = {}
        for digest, row in rows.items():
            if not _HEX.fullmatch(digest) or type(row) is not dict or set(row) != {"role", "sid", "issued", "expires", "boot", "ended"}:
                raise ValueError("Session evidence is invalid.")
            # A disabled optional operator may remain in authenticated history.
            # It can be retired, but active()/login()/token() must not admit it.
            if (type(row["role"]) is not str or row["role"] not in {*ROLES, OPERATOR_ROLE, _RETIRED_ADMIN} or type(row["sid"]) is not str
                    or not _SID.fullmatch(row["sid"])
                    or not re.fullmatch(r"[a-f0-9]{32}", str(row["boot"]))
                    or type(row["ended"]) is not bool or type(row["issued"]) is not int or type(row["expires"]) is not int
                    or not 0 < row["expires"] - row["issued"] <= 3600):
                raise ValueError("Session evidence is invalid.")
            result[digest] = Session(**row)
        return result

    def _save(self):
        write_sealed(self.path, self.key, {"schemaVersion": 1,
            "sessions": {digest: asdict(row) for digest, row in self.rows.items()}})

    def _digest(self, cookie):
        if type(cookie) is not str or _TOKEN.fullmatch(cookie) is None:
            return None
        return hmac.new(self.key, cookie.encode("ascii"), hashlib.sha256).hexdigest()

    def _known(self, cookie):
        digest = self._digest(cookie)
        # Authenticated metadata is re-read, so disk tampering never becomes RAM authority.
        with self.lock:
            self.rows = self._read()
            return digest, self.rows.get(digest)

    def token(self, row, method, target):
        if row.role not in self.roles and not (row.role == OPERATOR_ROLE and self.operator_authorize is not None):
            raise PermissionError("This local identity is not enabled in the current composition.")
        return self._signed_token(row, method, target)

    def _signed_token(self, row, method, target):
        """Encode a known session; disabled-operator use is confined to retirement."""
        now = int(time.time())
        operator = row.role == OPERATOR_ROLE
        template = None if operator else self.templates[row.role]
        payload = {"v": ORIGIN_PRINCIPAL_VERSION if operator else 3, "aud": "sing-yin-roster-origin", "mode": "admin" if operator else "member",
            "subject": self.operator_subject if operator else template["subject"], "sid": row.sid, "iat": now, "exp": row.expires,
            "auth_epoch": 1, "kid": "local-delivery-v1",
            "request_binding": origin_request_binding(method=method, public_host=self.host, path_and_query=target)}
        if not operator:
            payload["login"] = {"issuer": template["issuer"], "subject": template["providerSubject"],
                "mailbox": template["mailbox"], "issuedAt": row.issued}
        segment = _b64(canonical(payload))
        return segment + "." + _b64(hmac.new(self.signing.encode("ascii"), segment.encode("ascii"), hashlib.sha256).digest())

    def principal(self, row, method="GET", target="/auth/status"):
        return verify_origin_principal(self.token(row, method, target), expected_binding=origin_request_binding(
            method=method, public_host=self.host, path_and_query=target), environment=self.environment)

    def active(self, cookie):
        _, row = self._known(cookie)
        if row is None or row.ended or row.boot != self.boot or row.expires <= int(time.time()):
            raise PermissionError("The local session is unavailable. Choose the synthetic role again.")
        principal = self.principal(row)
        self._authorize(row, principal)
        return row

    def maintenance_identity(self, principal):
        """Re-open the issued Head session for a retained operator callback."""
        if self.operator_authorize is None or principal.subject != self.operator_subject or principal.mode.value != "admin":
            raise PermissionError("Head maintenance is not available.")
        with self.lock:
            sessions = self._read()
        row = next((item for item in sessions.values() if item.sid == principal.session_id and
                    item.boot == self.boot and not item.ended and item.role == OPERATOR_ROLE), None)
        if row is None or row.expires <= int(time.time()):
            raise PermissionError("This maintenance session has ended.")
        return self.principal(replace(row, role="head"))

    def _authorize(self, row, principal):
        if row.role == OPERATOR_ROLE:
            if self.operator_authorize is None:
                raise PermissionError("The local synthetic operator is not enabled.")
            self.authorize("head", self.principal(replace(row, role="head")))
            self.operator_authorize(principal)
        else:
            self.authorize(row.role, principal)

    def demo_owner(self, row):
        return hmac.new(self.owner_key, row.sid.encode("ascii"), hashlib.sha256).hexdigest()

    def require_demo_owner(self, owner):
        if type(owner) is not str or _HEX.fullmatch(owner) is None:
            raise PermissionError("The local Demo owner is unavailable.")
        with self.lock:
            self.rows = self._read()
            matches = [row for row in self.rows.values() if row.boot == self.boot and not row.ended
                and hmac.compare_digest(self.demo_owner(row), owner)]
        if len(matches) != 1 or matches[0].expires <= int(time.time()):
            raise PermissionError("The local Demo owner is unavailable.")
        row = matches[0]
        self._authorize(row, self.principal(row))

    def end(self, cookie, *, view_scope=None, switching=False):
        digest, row = self._known(cookie)
        now = int(time.time())
        if view_scope is not None and (row is None or row.expires <= now):
            raise _SessionChanged
        if row is None:
            if cookie:
                raise PermissionError("The issued local session cannot be established; sign-out is not acknowledged.")
            return
        if row.expires > now:
            # Commit the existing durable denial before cookie removal. A known
            # sealed operator can be retired after its composition was disabled;
            # that proof is never returned as current request authority.
            if row.role == _RETIRED_ADMIN:
                # An older sealed row is never admissible in this boot. Its
                # provider subject is no longer in the current chooser.
                if view_scope is not None:
                    raise _SessionChanged
            elif row.role == OPERATOR_ROLE and self.operator_authorize is None:
                target = "/auth/status"
                principal = verify_origin_principal(self._signed_token(row, "GET", target),
                    expected_binding=origin_request_binding(method="GET", public_host=self.host, path_and_query=target),
                    environment=self.environment)
            else:
                principal = self.principal(row)
            if row.role != _RETIRED_ADMIN:
                if view_scope is not None and view_scope != session_view_scope(principal):
                    raise _SessionChanged
                self.revoke(principal)
        # Never hold the provider lock while stopping owner-bound Demo work.
        # Retain the issued SID if cleanup fails, so explicit retry can finish it.
        cleanup = self.stopped(self.demo_owner(row))
        if cleanup is not None and (type(cleanup) is not dict or cleanup.get("cleanupComplete") is not True):
            raise RuntimeError("Owned Demo cleanup is incomplete; retain the session identity for explicit retry.")
        with self.lock:
            self.rows = self._read()
            if switching and (self.rows.get(digest) != row or row.ended):
                raise _SessionChanged
            self.rows[digest] = replace(row, ended=True)
            self._save()

    def login(self, role, old_cookie):
        if role not in self.roles:
            raise PermissionError("Choose one of the fixed synthetic roles.")
        now = int(time.time())
        row = Session(role, secrets.token_urlsafe(16), now, now + 3600, self.boot)
        return self._issue(row, old_cookie)

    def switch_maintenance(self, current, view_scope):
        if self.operator_authorize is None:
            raise PermissionError("Local maintenance is disabled.")
        old = self.active(current)
        if old.role not in {"head", OPERATOR_ROLE}:
            raise PermissionError("Only a current Head may use maintenance.")
        if not hmac.compare_digest(session_view_scope(self.principal(old)), view_scope):
            raise _SessionChanged
        mode = OPERATOR_ROLE if old.role == "head" else "head"
        # No new login or extension of the original credential lifetime.
        return self._issue(replace(old, role=mode, sid=secrets.token_urlsafe(16)), current, view_scope=view_scope)

    def _issue(self, row, old_cookie, *, view_scope=None):
        self._authorize(row, self.principal(row))
        self.end(old_cookie, view_scope=view_scope, switching=view_scope is not None)
        now = int(time.time())
        cookie = secrets.token_urlsafe(32)
        with self.lock:
            self.rows = self._read()
            self.rows = {key: value for key, value in self.rows.items() if value.expires > now}
            active_count = sum(value.boot == self.boot and not value.ended for value in self.rows.values())
            if active_count >= 32 or len(self.rows) >= 128:
                raise PermissionError("The bounded local session/history capacity is full. Sign out or wait for expiry.")
            self.rows[self._digest(cookie)] = row
            self._save()
        return cookie, row

    def challenge(self, current_cookie, *, previous_challenge=None):
        now = time.monotonic()
        with self.lock:
            self.challenges = {key: value for key, value in self.challenges.items() if value[0] > now}
            digest = self._digest(current_cookie)
            previous = self.challenges.get(previous_challenge) if (
                type(previous_challenge) is str and _TOKEN.fullmatch(previous_challenge)) else None
            replacing = previous is not None and previous[2] == digest
            if len(self.challenges) - int(replacing) >= 32:
                retry_after = max(1, ceil(min(value[0] for value in self.challenges.values()) - now))
                raise LocalChallengeCapacityError(retry_after)
            cookie, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            # Replace only the browser's exact previous form and matching
            # session binding. Other browsers retain their pending challenges.
            if replacing:
                del self.challenges[previous_challenge]
            self.challenges[cookie] = (now + 300, nonce, digest)
            return cookie, nonce

    def consume(self, challenge, nonce, current_cookie):
        with self.lock:
            value = self.challenges.pop(challenge, None)
        if (value is None or value[0] <= time.monotonic() or type(nonce) is not str
                or not hmac.compare_digest(value[1], nonce) or value[2] != self._digest(current_cookie)):
            raise PermissionError("This local sign-in form expired. Open the role chooser again.")


def _cookies(headers):
    raw = headers.get("cookie", "")
    if len(raw) > 8192:
        raise PermissionError("Cookie input exceeds the local bound.")
    # Reject duplicate security-cookie names, including independent Cookie headers.
    names = [part.split("=", 1)[0].strip() for part in raw.split(";") if "=" in part]
    if any(names.count(name) > 1 for name in (COOKIE, CHALLENGE)):
        raise PermissionError("Ambiguous local cookie.")
    try:
        result = SimpleCookie(raw)
    except CookieError as error:
        raise PermissionError("Invalid local cookie.") from error
    return {key: value.value for key, value in result.items()}


async def _reply(send, status, body, *, headers=(), content_type="application/json"):
    payload = body.encode("utf-8") if isinstance(body, str) else canonical(body)
    await send({"type": "http.response.start", "status": status, "headers": [
        (b"content-type", content_type.encode("ascii")), (b"cache-control", b"no-store"),
        (b"x-content-type-options", b"nosniff"), *headers]})
    await send({"type": "http.response.body", "body": payload})


def _cookie(name, value, *, clear=False):
    return (b"set-cookie", (name + "=" + value + "; Path=/; HttpOnly; SameSite=Strict; Max-Age="
        + ("0" if clear else ("300" if name == CHALLENGE else "3600"))).encode("ascii"))


class LocalChallengeCapacityError(PermissionError):
    """Bounded pending sign-in capacity, without exposing a challenge or nonce."""

    def __init__(self, retry_after_seconds):
        super().__init__("Too many pending local sign-in forms.")
        self.retry_after_seconds = retry_after_seconds


class LocalSessionDenied(PermissionError):
    """An established socket lost provider authority; distinct from product errors."""


class LocalHTTPAccessEnded(RuntimeError):
    """Terminate an already-started stream without forwarding late private bytes."""


class LocalIdentityMiddleware:
    """Exact loopback boundary; the normal signed-principal consumer is unchanged."""
    def __init__(self, app, *, provider, demo_enabled=True):
        self.app, self.provider = app, provider
        self.demo_enabled = demo_enabled

    async def __call__(self, scope, receive, send):
        if scope["type"] not in {"http", "websocket"}:
            return await self.app(scope, receive, send)
        websocket = scope["type"] == "websocket"
        dispatched = False
        try:
            pairs = [(key.decode("latin1").lower(), value.decode("latin1")) for key, value in scope.get("headers", ())]
            if any(sum(item[0] == name for item in pairs) > 1 for name in ("host", "origin", "sec-fetch-site", "content-type")):
                raise PermissionError("Ambiguous loopback host.")
            if any(key in {"forwarded", "x-real-ip", "x-sing-yin-origin-principal"}
                    or key.startswith(("x-forwarded-", "cf-")) for key, _ in pairs):
                raise PermissionError("Proxy or caller-supplied identity evidence is not accepted.")
            headers = dict(pairs)
            if sum(key == "cookie" for key, _ in pairs) > 1:
                raise PermissionError("Ambiguous local cookie header.")
            method = scope.get("method", "GET").upper()
            if (scope.get("client", (None,))[0] != "127.0.0.1" or headers.get("host") != self.provider.host
                    or headers.get("sec-fetch-site") not in {None, "none", "same-origin"}
                    or headers.get("origin") not in {None, self.provider.origin}
                    or (websocket or method not in {"GET", "HEAD", "OPTIONS"}) and headers.get("origin") != self.provider.origin):
                raise PermissionError("Use the fixed local loopback address and same-origin actions.")
            if (not websocket and method == "GET" and not scope.get("query_string")
                    and scope.get("path") in {"/healthz", "/readyz", "/favicon.ico"}):
                # Existing data-free installation probes retain their actual
                # readiness semantics; this grants no business principal.
                dispatched = True
                return await self.app(scope, receive, send)
            cookies = _cookies(headers)
            current = cookies.get(COOKIE, "")
            target = scope.get("path", "/") + ("?" + scope["query_string"].decode("ascii") if scope.get("query_string") else "")
            if not websocket and scope.get("path") in {"/auth/member/help", "/local/signed-out"} and method == "GET":
                from nicegui_app.login_presentation import trial_sign_in_document
                # Never issue a challenge on a late logout. Another tab may be signing in.
                page = trial_sign_in_document(self.provider.roles, help=scope["path"] == "/auth/member/help",
                    signed_out=scope["path"] == "/local/signed-out")
                return await _reply(send, 200, page,
                    content_type="text/html; charset=utf-8", headers=[(b"content-security-policy",
                        b"default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")])
            if not websocket and scope.get("path") == "/auth/member":
                return await _reply(send, 303, "", headers=[(b"location", b"/local")])
            if not websocket and scope.get("path") == "/":
                try:
                    root_row = await asyncio.to_thread(self.provider.active, current)
                except PermissionError:
                    return await _reply(send, 303, "", headers=[(b"location", b"/local")])
                if self.provider.principal(root_row).mode.value != "admin":
                    return await _reply(send, 303, "", headers=[(b"location", self.provider.roles[root_row.role][1].encode("ascii"))])
            if not websocket and scope.get("path") == "/local" and method == "GET":
                challenge, nonce = self.provider.challenge(current, previous_challenge=cookies.get(CHALLENGE))
                from nicegui_app.login_presentation import trial_sign_in_document
                show_demo = False
                if self.demo_enabled and current:
                    try:
                        await asyncio.to_thread(self.provider.active, current)
                    except PermissionError:
                        pass  # An expired session may still choose a new trial role.
                    else:
                        show_demo = True
                page = trial_sign_in_document(self.provider.roles, nonce, demo_enabled=show_demo)
                return await _reply(send, 200, page, content_type="text/html; charset=utf-8",
                    headers=[_cookie(CHALLENGE, challenge), (b"content-security-policy", b"default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")])
            if not websocket and scope.get("path") in {"/local/login", MAINTENANCE_PATH} and method == "POST":
                if headers.get("content-type", "").split(";", 1)[0] != "application/x-www-form-urlencoded":
                    raise PermissionError("Use the fixed local role form.")
                body = bytearray()
                async with asyncio.timeout(5):
                    while True:
                        message = await receive()
                        if message["type"] != "http.request":
                            raise PermissionError("Incomplete local role form.")
                        body.extend(message.get("body", b""))
                        if len(body) > 1024:
                            raise PermissionError("Local role input exceeds its bound.")
                        if not message.get("more_body", False):
                            break
                fields = _unique(parse_qsl(body.decode("ascii"), strict_parsing=True, max_num_fields=2))
                if scope["path"] == MAINTENANCE_PATH:
                    if self.demo_enabled or set(fields) != {"view"} or not _HEX.fullmatch(fields["view"]):
                        raise PermissionError("Use the Head workspace to change mode.")
                    cookie, row = await asyncio.to_thread(self.provider.switch_maintenance, current, fields["view"])
                    destination = "/" if row.role == OPERATOR_ROLE else ROLES["head"][1]
                    return await _reply(send, 200, {"destination": destination},
                        headers=[_cookie(COOKIE, cookie), _cookie(CHALLENGE, "", clear=True)])
                if set(fields) != {"role", "csrf"}:
                    raise PermissionError("Use only the fixed role and CSRF fields.")
                self.provider.consume(cookies.get(CHALLENGE, ""), fields["csrf"], current)
                cookie, row = await asyncio.to_thread(self.provider.login, fields["role"], current)
                return await _reply(send, 303, "", headers=[(b"location", self.provider.roles[row.role][1].encode("ascii")),
                    _cookie(COOKIE, cookie), _cookie(CHALLENGE, "", clear=True)])
            view_scope = headers.get("x-sing-yin-view-scope")
            if view_scope is not None and not websocket and scope.get("path") in {"/auth/logout", "/auth/status"}:
                if not _HEX.fullmatch(view_scope) or sum(key == "x-sing-yin-view-scope" for key, _ in pairs) != 1:
                    raise _SessionChanged
            if not websocket and scope.get("path") == "/auth/logout" and method == "POST":
                await asyncio.to_thread(self.provider.end, current, view_scope=view_scope)
                # The sealed row is already ended. A late response must not delete a newer login.
                if view_scope is not None:
                    return await _reply(send, 200, {"authenticated": False, "redirect": "/local/signed-out"})
                return await _reply(send, 200, {"authenticated": False}, headers=[_cookie(COOKIE, "", clear=True)])
            try:
                row = await asyncio.to_thread(self.provider.active, current)
            except PermissionError:
                if websocket:
                    return await send({"type": "websocket.close", "code": 4401})
                if scope.get("path") == "/auth/status" or scope.get("path", "").startswith("/api/"):
                    return await _reply(send, 401, {"authenticated": False})
                return await _reply(send, 303, "", headers=[(b"location", b"/local")])
            if not websocket and scope.get("path") == "/auth/status":
                principal = self.provider.principal(row)
                if view_scope is not None and view_scope != session_view_scope(principal):
                    raise _SessionChanged
                return await _reply(send, 200, {"authenticated": True,
                    "mode": principal.mode.value, "expiresAt": row.expires})
            if not websocket:
                from nicegui_app.ui.page_catalog import PAGE_DEFINITIONS
                path = scope.get("path", "/")
                # These existing aliases resolve to the same canonical domains.
                path = {"/dashboard": "/", "/adjustments": "/rosters", "/audit": "/prefects"}.get(path, path)
                owners = [page for page in PAGE_DEFINITIONS if path == page.route
                    or page.route != "/" and path.startswith(page.route + "/")]
                page = max(owners, key=lambda item: len(item.route), default=None)
                if page is not None and not page.is_accessible_to(self.provider.principal(row).mode):
                    # The original domain guard still owns every operation. Fail
                    # before rendering an admin page rather than surfacing its
                    # PermissionError as an HTTP 500 to a valid Member session.
                    return await _reply(send, 403, {"error": "This workbench page is unavailable to the current identity."})
            inner = dict(scope)
            inner["headers"] = [*scope.get("headers", ()), (b"x-sing-yin-origin-principal",
                self.provider.token(row, method, target).encode("ascii"))]
            inner["state"] = {**scope.get("state", {}), "service_weave_local_demo_owner": self.provider.demo_owner(row)}
            if not self.demo_enabled:
                inner["state"].update(service_weave_trial_role=row.role,
                    service_weave_trial_maintenance=self.provider.operator_authorize is not None and row.role in {"head", OPERATOR_ROLE},
                    service_weave_trial_navigation_key=hashlib.sha256((self.provider.boot + row.sid).encode()).hexdigest())
            if websocket:
                async def guarded_receive():
                    message = await receive()
                    if message["type"] != "websocket.disconnect":
                        try:
                            await asyncio.to_thread(self.provider.active, current)
                        except PermissionError as error:
                            raise LocalSessionDenied("The local socket session was denied.") from error
                    return message
                async def guarded_send(message):
                    if message["type"] in {"websocket.accept", "websocket.send"}:
                        try:
                            await asyncio.to_thread(self.provider.active, current)
                        except PermissionError as error:
                            raise LocalSessionDenied("The local socket session was denied.") from error
                    await send(message)
                dispatched = True
                return await self.app(inner, guarded_receive, guarded_send)
            rejected_response = False
            headers_sent = False
            async def guarded_http_send(message):
                nonlocal rejected_response, headers_sent
                if rejected_response:
                    return
                if message["type"] in {"http.response.start", "http.response.body"}:
                    try:
                        await asyncio.to_thread(self.provider.active, current)
                    except PermissionError as error:
                        rejected_response = True
                        if headers_sent:
                            raise LocalHTTPAccessEnded("Local access ended during the response; the original action may have committed.") from error
                        return await _reply(send, 401, {"authenticated": False,
                            "error": "Access ended while this response was prepared. Recheck the original action after sign-in."})
                    except (OSError, ValueError, RuntimeError) as error:
                        rejected_response = True
                        if headers_sent:
                            raise LocalHTTPAccessEnded("Current access could not be rechecked during the response; the original action may have committed.") from error
                        return await _reply(send, 503, {"error": "Current access could not be rechecked. The original action may have committed."})
                if message["type"] == "http.response.start":
                    headers_sent = True
                await send(message)
            dispatched = True
            return await self.app(inner, receive, guarded_http_send)
        except _SessionChanged:
            return await _reply(send, 409, {"error": "session_changed"})
        except LocalChallengeCapacityError as error:
            if dispatched:
                raise
            if websocket:
                return await send({"type": "websocket.close", "code": 1013})
            return await _reply(send, 429, {"error": "Too many pending local sign-in forms. Retry after the indicated interval.",
                "reason": "LOCAL_SIGN_IN_CAPACITY", "retryAfterSeconds": error.retry_after_seconds},
                headers=[(b"retry-after", str(error.retry_after_seconds).encode("ascii"))])
        except LocalSessionDenied:
            return await send({"type": "websocket.close", "code": 4401})
        except PermissionError:
            if dispatched:
                raise
            if websocket:
                return await send({"type": "websocket.close", "code": 4401})
            return await _reply(send, 403, {"error": "Local access is unavailable. Reopen the role chooser or retry the original action."})
        except (OSError, ValueError, RuntimeError, asyncio.TimeoutError):
            if dispatched:
                raise
            if websocket:
                return await send({"type": "websocket.close", "code": 1011})
            return await _reply(send, 503, {"error": "Local identity evidence is unavailable. No sign-out or role change has been acknowledged."})
