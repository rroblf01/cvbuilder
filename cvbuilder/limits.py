"""
Abuse protection.

* ``BodySizeLimit``: an ASGI middleware placed *before* Django. Under ASGI
  Django reads the whole request body (spilling to disk) before any view or
  middleware runs, so big uploads must be stopped here: requests whose
  ``Content-Length`` is too large get a 413 without reading the body, and
  bodies without a length are counted while streaming.
* ``RateLimitMiddleware``: fixed-window counters (Django cache, async API)
  per IP or per user for the sensitive endpoints, answering 429.
* ``rate_limited``: the same counters, usable from views (e.g. per username
  on login).

The cache is per process by default (LocMemCache). With several worker
processes configure a shared cache (e.g. Redis) so limits are global.
Behind a reverse proxy run Daphne with ``--proxy-headers`` so the client IP
is the real one.
"""

import json
import re
from dataclasses import dataclass

from asgiref.sync import markcoroutinefunction, sync_to_async
from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse, JsonResponse
from django.template.loader import render_to_string

# --- Request body size (ASGI) ---------------------------------------------------------------------

MULTIPART_OVERHEAD = 64 * 1024


def body_limit_for(path: str) -> int:
    if path == "/importar/":
        return settings.CV_MAX_PDF_BYTES + MULTIPART_OVERHEAD
    if re.fullmatch(r"/\d+/foto/subir/", path):
        return settings.CV_MAX_PHOTO_BYTES + MULTIPART_OVERHEAD
    return settings.CV_MAX_REQUEST_BYTES


class BodySizeLimit:
    """ASGI middleware rejecting request bodies above the limit of their path with 413."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit = body_limit_for(scope["path"])
        headers = dict(scope.get("headers") or [])
        length = headers.get(b"content-length")
        if length is not None:
            try:
                declared = int(length)
            except ValueError:
                return await _send_413(scope, send, limit)
            if declared > limit:
                return await _send_413(scope, send, limit)

        received = 0
        exceeded = False
        response_started = False

        async def limited_receive():
            nonlocal received, exceeded
            if exceeded:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    exceeded = True  # Django sees a disconnect and stops reading
                    return {"type": "http.disconnect"}
            return message

        async def tracked_send(message):
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        await self.app(scope, limited_receive, tracked_send)
        if exceeded and not response_started:
            await _send_413(scope, send, limit)


async def _send_413(scope, send, limit: int):
    megabytes = max(1, round(limit / (1024 * 1024)))
    detail = (
        f"La petición es demasiado grande (máximo {megabytes} MB)."
        if limit >= 1024 * 1024
        else "La petición es demasiado grande."
    )
    accept = dict(scope.get("headers") or []).get(b"accept", b"").decode("latin-1")
    if "application/json" in accept:
        body = json.dumps({"error": "too_large", "detail": detail}).encode()
        content_type = b"application/json"
    else:
        body = (
            await sync_to_async(render_to_string)(
                "errors/error.html",
                {"status": 413, "title": "Archivo demasiado grande", "message": detail, "actions": [("Volver", "/")]},
            )
        ).encode()
        content_type = b"text/html; charset=utf-8"
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", content_type),
                (b"content-length", str(len(body)).encode()),
                (b"connection", b"close"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


# --- Rate limiting --------------------------------------------------------------------------------


def client_ip(request) -> str:
    return request.META.get("REMOTE_ADDR") or "unknown"


async def rate_limited(scope: str, ident: str, limit: int, window: int) -> bool:
    """True when ``ident`` has used up ``limit`` hits of ``scope`` in the current window."""
    key = f"rl:{scope}:{ident}"
    await cache.aadd(key, 0, timeout=window)
    try:
        hits = await cache.aincr(key)
    except ValueError:  # expired between add and incr
        await cache.aset(key, 1, timeout=window)
        hits = 1
    return hits > limit


async def hits(scope: str, ident: str) -> int:
    """Current count of a counter, without incrementing it."""
    return await cache.aget(f"rl:{scope}:{ident}", 0)


async def add_hit(scope: str, ident: str, window: int) -> None:
    await rate_limited(scope, ident, 0, window)


@dataclass(frozen=True)
class Rule:
    scope: str
    method: str
    path: re.Pattern
    per: str  # "ip" or "user" (falls back to IP for anonymous users)
    limit: int
    window: int  # seconds


RULES = [
    Rule("login", "POST", re.compile(r"^/cuenta/login/$"), "ip", 20, 15 * 60),
    Rule("admin-login", "POST", re.compile(r"^/admin/login/$"), "ip", 10, 15 * 60),
    Rule("signup", "POST", re.compile(r"^/cuenta/registro/$"), "ip", 5, 60 * 60),
    Rule("ai", "POST", re.compile(r"^/\d+/ia/"), "user", 60, 60 * 60),
    Rule("import", "POST", re.compile(r"^/importar/$"), "user", 10, 60 * 60),
    Rule("create", "POST", re.compile(r"^/(nuevo|\d+/duplicar)/$"), "user", 30, 60 * 60),
    Rule("save", "POST", re.compile(r"^/\d+/guardar/$"), "user", 600, 10 * 60),
    Rule("photo", "POST", re.compile(r"^/\d+/foto/(subir|quitar)/$"), "user", 30, 60 * 60),
    Rule("share", "POST", re.compile(r"^/\d+/compartir/$"), "user", 30, 60 * 60),
    Rule("public", "GET", re.compile(r"^/preview/"), "ip", 120, 60),
    Rule("version", "POST", re.compile(r"^/\d+/version/"), "user", 60, 60 * 60),
    Rule("account-delete", "POST", re.compile(r"^/cuenta/borrar/$"), "user", 5, 15 * 60),
    Rule("account-export", "GET", re.compile(r"^/cuenta/exportar/$"), "user", 10, 60 * 60),
]


def too_many_requests(request, message: str = "") -> HttpResponse:
    message = message or "Has hecho demasiadas peticiones seguidas. Espera unos minutos y vuelve a intentarlo."
    accept = request.headers.get("Accept", "")
    if "application/json" in accept or request.content_type == "application/json":
        return JsonResponse({"error": "rate_limited", "detail": message}, status=429)
    content = render_to_string(
        "errors/error.html",
        {"status": 429, "title": "Demasiadas peticiones", "message": message, "actions": [("Volver", "/")]},
    )
    return HttpResponse(content, status=429)


class RateLimitMiddleware:
    async_capable = True
    sync_capable = False

    def __init__(self, get_response):
        self.get_response = get_response
        # ty cannot match ``Self`` against asgiref's callable TypeVar; the call is correct at runtime.
        markcoroutinefunction(self)  # ty: ignore[invalid-argument-type]

    async def __call__(self, request):
        if settings.CV_RATE_LIMITS:
            for rule in RULES:
                if request.method == rule.method and rule.path.match(request.path):
                    ident = client_ip(request)
                    if rule.per == "user":
                        user = await request.auser()
                        ident = f"u{user.pk}" if user.is_authenticated else ident
                    if await rate_limited(rule.scope, ident, rule.limit, rule.window):
                        return await sync_to_async(too_many_requests)(request)
                    break
        return await self.get_response(request)
