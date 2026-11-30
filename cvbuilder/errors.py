"""
Error handling.

404 policy (the same with DEBUG on or off):

* ``/preview/...`` (public links): a dedicated "CV not available" page with a
  404 status. Visitors usually have no account, so they are not redirected.
* Requests made by the editor's JavaScript (JSON): a JSON 404.
* Static files and photos: a plain 404 (redirecting an image to a page makes
  no sense).
* Everything else: redirect to the home page (the CV list, or the login page)
  with a message explaining what happened. A CV that belongs to someone else
  is treated exactly like one that does not exist.

Unknown URLs reach ``fallback`` through a catch-all route, and ``Http404``
raised inside views is converted by ``NotFoundMiddleware``; ``handler404``
stays as a safety net. The other handlers (400, 403, 500, CSRF) render a
friendly page that does not touch the database. Django runs these sync
handlers through ``sync_to_async`` under ASGI, so they never block the loop.
"""

import contextlib
import re

from asgiref.sync import markcoroutinefunction, sync_to_async
from django.conf import settings
from django.contrib import messages
from django.http import Http404, HttpResponse, HttpResponseRedirect, JsonResponse
from django.template.loader import render_to_string
from django.urls import Resolver404, resolve, reverse
from django.utils.http import url_has_allowed_host_and_scheme

CV_PATH_RE = re.compile(r"^/\d+/")


def wants_json(request) -> bool:
    accept = request.headers.get("Accept", "")
    return "application/json" in accept or request.content_type == "application/json"


def _page(request, status: int, title: str, message: str, actions: list[tuple[str, str]] | None = None):
    if wants_json(request):
        return JsonResponse({"error": title, "detail": message}, status=status)
    content = render_to_string(
        "errors/error.html",
        {
            "status": status,
            "title": title,
            "message": message,
            "actions": actions if actions is not None else [("Ir al inicio", "/")],
        },
    )
    response = HttpResponse(content, status=status)
    response["X-Robots-Tag"] = "noindex"
    return response


def _redirect_home(request, text: str, to: str = "/") -> HttpResponse:
    with contextlib.suppress(messages.MessageFailure):  # messages middleware not available for this request
        messages.warning(request, text)
    return HttpResponseRedirect(to)


def public_not_found_response(request) -> HttpResponse:
    return _page(
        request,
        404,
        "Este CV no está disponible",
        "El enlace no existe o su dueño lo ha despublicado. Pide a quien te lo envió el enlace actualizado.",
        actions=[],
    )


def not_found_response(request) -> HttpResponse:
    """Decide how to answer a 404 (see the module docstring)."""
    path = request.path
    if path.startswith("/preview/"):
        return public_not_found_response(request)
    if wants_json(request):
        return JsonResponse({"error": "not_found", "detail": "No existe o no tienes acceso."}, status=404)
    if path.startswith(
        settings.STATIC_URL if settings.STATIC_URL.startswith("/") else f"/{settings.STATIC_URL}"
    ) or re.search(r"/(foto|logo/[\w-]+)/?$", path):
        return HttpResponse("Not found", status=404, content_type="text/plain; charset=utf-8")
    if path.startswith(reverse("accounts:signup")):
        return _redirect_home(
            request, "El registro de cuentas está desactivado en este servidor.", to=reverse("accounts:login")
        )
    if CV_PATH_RE.match(path):
        return _redirect_home(request, "No encontramos ese CV: puede que se haya eliminado o que no tengas acceso.")
    return _redirect_home(request, "La página que buscabas no existe. Te hemos traído al inicio.")


# --- Views ------------------------------------------------------------------------------------


async def public_not_found(request, *args, **kwargs):
    """Any /preview/... URL that does not match a published CV."""
    return await sync_to_async(public_not_found_response)(request)


async def fallback(request, *args, **kwargs):
    """Catch-all route for unknown URLs."""
    path = request.path
    # Keep APPEND_SLASH working: "/cuenta/login" -> "/cuenta/login/" (the catch-all would hide it).
    if settings.APPEND_SLASH and not path.endswith("/"):
        try:
            match = resolve(path + "/")
        except Resolver404:
            match = None
        if match and match.func is not fallback:
            query = request.META.get("QUERY_STRING", "")
            return HttpResponseRedirect(path + "/" + (f"?{query}" if query else ""), status=308)
    return await sync_to_async(not_found_response)(request)


class NotFoundMiddleware:
    """Apply the 404 policy to ``Http404`` raised inside views (Django skips handler404 when DEBUG is on)."""

    async_capable = True
    sync_capable = False

    def __init__(self, get_response):
        self.get_response = get_response
        # ty cannot match ``Self`` against asgiref's callable TypeVar; the call is correct at runtime.
        markcoroutinefunction(self)  # ty: ignore[invalid-argument-type]  # tells Django this middleware instance is async

    async def __call__(self, request):
        return await self.get_response(request)

    async def process_exception(self, request, exception):
        if isinstance(exception, Http404):
            return await sync_to_async(not_found_response)(request)
        return None


# --- Handlers (configured in urls.py) ----------------------------------------------------------


def page_not_found(request, exception=None):
    return not_found_response(request)


def bad_request(request, exception=None):
    return _page(
        request,
        400,
        "Petición no válida",
        "No hemos podido procesar la petición. Vuelve a intentarlo desde la página anterior.",
    )


def permission_denied(request, exception=None):
    return _page(request, 403, "Acceso denegado", "No tienes permiso para ver esta página.")


def server_error(request):
    return _page(
        request,
        500,
        "Algo ha fallado",
        "Ha ocurrido un error inesperado. Ya está registrado; inténtalo de nuevo en unos minutos.",
    )


def _back_url(request) -> str:
    """The page the user came from (same site only), to reload it."""
    referer = request.headers.get("Referer", "")
    if referer and url_has_allowed_host_and_scheme(
        referer, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return referer
    return "/"


def csrf_failure(request, reason=""):
    return _page(
        request,
        403,
        "La sesión ha caducado",
        "La página llevaba mucho tiempo abierta o las cookies han cambiado. Recarga la página y "
        "vuelve a intentarlo (los cambios ya guardados no se pierden).",
        actions=[("Volver a la página", _back_url(request))],
    )
