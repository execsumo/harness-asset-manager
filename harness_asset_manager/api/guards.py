"""Request guards for the local, unauthenticated mutation API.

The server binds to loopback and carries no credentials, which is the right
default for a local-first tool — but only if browsers cannot be tricked into
calling it. Two browser-side attacks are in scope:

- **DNS rebinding**: a malicious page rebinds its origin to 127.0.0.1, making
  the browser send requests with the *attacker's* ``Host`` header. Rejecting
  non-loopback ``Host`` values closes this.
- **Cross-site "simple request" CSRF**: HTML forms and ``fetch`` can send
  POSTs cross-origin without a CORS preflight, but they always carry an
  ``Origin`` header naming the attacking site. Rejecting mutations whose
  ``Origin`` is not loopback closes this. Non-browser local clients (curl,
  scripts) send no ``Origin`` and keep working, matching the long-standing
  trust level for same-user local processes.

Both checks are disabled when the operator explicitly launches with
``--allow-remote`` to bind a non-loopback interface. Prefer ``--trusted-host``,
which names one additional hostname (a reverse proxy such as ``tailscale serve``)
while leaving both checks active.

``ApiTokenMiddleware`` sits inside this one and authenticates the request itself:
a local client, a Tailscale Serve identity, or a bearer token. Same-user local
processes are deliberately trusted — they can read the token file, the process
environment, and anything the browser can — so the boundary this enforces is the
remote one.
"""

from __future__ import annotations

import ipaddress
import json
import secrets
from urllib.parse import urlsplit

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_MUTATION_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_LOOPBACK_HOSTNAMES = frozenset({"localhost", "localhost."})
_MAX_PROJECT_EFFECT_BODY = 8 * 1024
# A UTF-8 byte may use six bytes when expressed as a JSON escape.
_MAX_PROJECT_ASSET_EDIT_BODY = 6 * 256 * 1024 + 4096


def _extract_hostname(host: str) -> str:
    normalized = host.strip().lower()
    if not normalized:
        return ""
    if normalized.startswith("["):
        return normalized[1:].split("]", 1)[0]
    if normalized.count(":") == 1:
        return normalized.rsplit(":", 1)[0]
    return normalized


def is_loopback_host(host: str) -> bool:
    """True when a ``Host`` header value (optional port) names this machine."""
    candidate = _extract_hostname(host)
    if not candidate:
        return False
    if candidate in _LOOPBACK_HOSTNAMES:
        return True
    try:
        return ipaddress.ip_address(candidate).is_loopback
    except ValueError:
        return False


def is_loopback_client(client: tuple[str, int] | list[object] | None) -> bool:
    """True when an ASGI connection client tuple originates from loopback."""
    if not client or not client[0]:
        return False
    return is_loopback_host(str(client[0]))


class LoopbackOnlyMiddleware:
    """ASGI middleware enforcing the loopback and trusted Host/Origin policy."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        allow_remote: bool = False,
        trusted_hosts: tuple[str, ...] | frozenset[str] = (),
    ) -> None:
        self.app = app
        self.allow_remote = allow_remote
        self.trusted_hosts = frozenset(_extract_hostname(h) for h in trusted_hosts if h.strip())

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self.allow_remote:
            await self.app(scope, receive, send)
            return
        headers = {key.decode("latin-1").lower(): value.decode("latin-1") for key, value in scope.get("headers", [])}
        host_header = headers.get("host", "")
        host_candidate = _extract_hostname(host_header)
        if not (is_loopback_host(host_header) or host_candidate in self.trusted_hosts):
            await _reject(send, "forbidden host: harness-asset-manager only accepts loopback requests")
            return
        if scope["method"] in _MUTATION_METHODS:
            origin = headers.get("origin")
            if origin is not None:
                origin_host = (urlsplit(origin).hostname or "").strip().lower()
                if not (is_loopback_host(origin_host) or origin_host in self.trusted_hosts):
                    await _reject(send, "forbidden origin: mutations must originate from the harness-asset-manager app")
                    return
        await self.app(scope, receive, send)


class ApiTokenMiddleware:
    """ASGI middleware enforcing loopback trust, Tailscale identity, or Bearer token authentication."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        api_token: str,
    ) -> None:
        self.app = app
        self.api_token = api_token
        self._expected_bytes = api_token.encode("utf-8")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        # Only guard /api/* endpoints, exempting /api/health
        if not path.startswith("/api/") or path.rstrip("/") == "/api/health":
            await self.app(scope, receive, send)
            return

        headers = {key.decode("latin-1").lower(): value.decode("latin-1") for key, value in scope.get("headers", [])}

        # Rule 1: a genuine local client — loopback peer *and* a loopback ``Host``.
        #
        # The Host check is load-bearing, not belt-and-braces. ``tailscale serve``
        # proxies to 127.0.0.1, so tailnet traffic also arrives with a loopback peer;
        # trusting the peer alone would let every device on the tailnet through
        # unauthenticated and leave rules 2 and 3 unreachable. What separates proxied
        # traffic from a local client is the ``Host`` header the proxy forwards.
        client = scope.get("client")
        if is_loopback_client(client) and is_loopback_host(headers.get("host", "")):
            await self.app(scope, receive, send)
            return

        # Rule 2: Tailscale-User-Login present (non-empty)
        tailscale_login = headers.get("tailscale-user-login", "").strip()
        if tailscale_login:
            await self.app(scope, receive, send)
            return

        # Rule 3: Authorization: Bearer <token> valid
        auth_header = headers.get("authorization", "")
        if auth_header.startswith("Bearer "):
            token_candidate = auth_header[7:].strip()
            if token_candidate:
                try:
                    candidate_bytes = token_candidate.encode("utf-8")
                    if secrets.compare_digest(candidate_bytes, self._expected_bytes):
                        await self.app(scope, receive, send)
                        return
                except Exception:
                    pass

        # Everything else -> 401
        await _reject_unauthorized(send, "unauthorized: request requires loopback peer, tailscale identity, or valid bearer token")


async def _reject(send: Send, message: str) -> None:
    body = json.dumps({"error": message}).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": 403,
            "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode("ascii"))],
        }
    )
    await send({"type": "http.response.body", "body": body})


async def _reject_unauthorized(send: Send, message: str) -> None:
    body = json.dumps({"error": message}).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": 401,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"www-authenticate", b"Bearer"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def is_project_api_path(path: str) -> bool:
    return path == "/api/projects" or path.startswith("/api/projects/")


class ProjectLocalOnlyMiddleware:
    """Apply the local boundary to the whole project namespace, even with remote auth."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not is_project_api_path(scope.get("path", "")):
            await self.app(scope, receive, send)
            return

        hosts: list[str] = []
        origins: list[str] = []
        proxied = False
        for key, value in scope.get("headers", ()):
            if key == b"host":
                hosts.append(value.decode("latin-1"))
            elif key == b"origin":
                origins.append(value.decode("latin-1"))
            elif key in {b"tailscale-user-login", b"forwarded", b"x-forwarded-host", b"x-forwarded-for"}:
                proxied = True
        local_origin = not origins
        if len(origins) == 1:
            try:
                origin = urlsplit(origins[0])
                local_origin = origin.scheme in {"http", "https"} and is_loopback_host(origin.hostname or "")
            except ValueError:
                pass
        if (
            proxied or not is_loopback_client(scope.get("client"))
            or len(hosts) != 1 or not is_loopback_host(hosts[0]) or not local_origin
        ):
            response = JSONResponse(
                {"code": "forbidden", "error": "Project access requires a local request."},
                status_code=403,
            )
            await response(scope, receive, send)
            return
        parts = scope["path"].rstrip("/").split("/")
        if (
            scope["method"] == "POST" and len(parts) == 6
            and parts[4] in {"import-to-user", "copy-preferences"} and parts[5] in {"preview", "apply"}
        ):
            await _bounded_project_effect(self.app, scope, receive, send, limit=_MAX_PROJECT_EFFECT_BODY)
            return
        if scope["method"] == "PUT" and len(parts) in {7, 8} and parts[4] == "edit":
            limit = _MAX_PROJECT_ASSET_EDIT_BODY if len(parts) == 8 else _MAX_PROJECT_EFFECT_BODY
            await _bounded_project_effect(self.app, scope, receive, send, limit=limit)
            return
        await self.app(scope, receive, send)


async def _bounded_project_effect(
    app: ASGIApp, scope: Scope, receive: Receive, send: Send, *, limit: int,
) -> None:
    body = bytearray()
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return
        chunk = message.get("body", b"")
        if len(body) + len(chunk) > limit:
            response = JSONResponse(
                {"code": "request_too_large", "error": "Project request exceeds the size limit."}, status_code=413,
            )
            await response(scope, receive, send)
            return
        body.extend(chunk)
        if not message.get("more_body", False):
            break

    buffered = True

    async def receive_body() -> Message:
        nonlocal buffered
        if buffered:
            buffered = False
            return {"type": "http.request", "body": bytes(body), "more_body": False}
        return await receive()

    await app(scope, receive_body, send)
