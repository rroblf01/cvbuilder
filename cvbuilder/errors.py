"""
Error handlers (400, 403, 404, 500 and CSRF failures).

* Requests made by the editor's JavaScript (JSON) get a JSON error with a
  readable message; browsers get a friendly HTML page.
* The 404 message depends on what was requested (a public link, a CV, a
  disabled sign-up...). A CV that belongs to someone else gets the same
  answer as one that does not exist, so its existence is never revealed.

Django calls these synchronous handlers through ``sync_to_async`` when it
runs under ASGI, so rendering never blocks the event loop. The pages do not
touch the database (no request context processors), so they also work when
the database is the cause of a 500.
"""

import re

from django.http import HttpResponse, JsonResponse
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme

CV_PATH_RE = re.compile(r"^/\d+/")


def wants_json(request) -> bool:
    accept = request.headers.get("Accept", "")
    return "application/json" in accept or request.content_type == "application/json"


def _respond(request, status: int, title: str, message: str, actions: list[tuple[str, str]] | None = None):
    if wants_json(request):
        return JsonResponse({"error": title, "detail": message}, status=status)
    content = render_to_string("errors/error.html", {
        "status": status, "title": title, "message": message,
        "actions": actions if actions is not None else [("Ir al inicio", "/")],
    })
    response = HttpResponse(content, status=status)
    response["X-Robots-Tag"] = "noindex"
    return response


def page_not_found(request, exception=None):
    path = request.path
    if path.startswith("/preview/"):
        return _respond(request, 404, "Este CV no está disponible",
                        "El enlace no existe o su dueño lo ha despublicado. Pide a quien te lo envió el enlace "
                        "actualizado.", actions=[])
    if CV_PATH_RE.match(path):
        return _respond(request, 404, "No encontramos este CV",
                        "Puede que se haya eliminado (quizá desde otra pestaña) o que no tengas acceso a él.",
                        actions=[("Ir a mis CVs", reverse("cvs:list"))])
    if path.startswith(reverse("accounts:signup")):
        return _respond(request, 404, "Registro desactivado",
                        "En este servidor no se pueden crear cuentas nuevas. Si ya tienes una, entra con ella.",
                        actions=[("Entrar", reverse("accounts:login"))])
    if path.startswith("/static/"):
        return _respond(request, 404, "Archivo no encontrado", "Este recurso no existe.", actions=[])
    return _respond(request, 404, "Página no encontrada",
                    "La dirección no existe. Puede que el enlace esté mal escrito o que la página se haya movido.",
                    actions=[("Ir a mis CVs", reverse("cvs:list"))])


def bad_request(request, exception=None):
    return _respond(request, 400, "Petición no válida",
                    "No hemos podido procesar la petición. Vuelve a intentarlo desde la página anterior.")


def permission_denied(request, exception=None):
    return _respond(request, 403, "Acceso denegado", "No tienes permiso para ver esta página.")


def server_error(request):
    return _respond(request, 500, "Algo ha fallado",
                    "Ha ocurrido un error inesperado. Ya está registrado; inténtalo de nuevo en unos minutos.")


def _back_url(request) -> str:
    """The page the user came from (same site only), to reload it."""
    referer = request.headers.get("Referer", "")
    if referer and url_has_allowed_host_and_scheme(referer, allowed_hosts={request.get_host()},
                                                   require_https=request.is_secure()):
        return referer
    return "/"


def csrf_failure(request, reason=""):
    return _respond(request, 403, "La sesión ha caducado",
                    "La página llevaba mucho tiempo abierta o las cookies han cambiado. Recarga la página y "
                    "vuelve a intentarlo (los cambios ya guardados no se pierden).",
                    actions=[("Volver a la página", _back_url(request))])
