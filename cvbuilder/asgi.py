"""
ASGI config for cvbuilder project.

Static files are served by WhiteSnout, an ASGI-native static file server.
In development (DEBUG) files are resolved through Django's staticfiles
finders, so ``collectstatic`` is only needed for production.
"""

import os
from pathlib import Path
from typing import Any

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "cvbuilder.settings")

django_application = get_asgi_application()

from django.conf import settings  # noqa: E402
from whitesnout.django import get_static_application  # noqa: E402

from cvbuilder.limits import BodySizeLimit  # noqa: E402

options: dict[str, Any] = {"directory": str(Path(settings.STATIC_ROOT).parent)}
if settings.DEBUG:
    options["cache_max_age"] = 0  # development: never cache, so CSS/JS edits show up on reload

static_and_django = get_static_application(
    # Request bodies are size-checked before Django reads them.
    BodySizeLimit(django_application),
    use_finders=settings.DEBUG,
    **options,
)


async def application(scope, receive, send):
    """``/healthz`` answers before Django (no ALLOWED_HOSTS, database or session involved): for container
    health checks, which call it with an internal host name."""
    if scope["type"] == "http" and scope["path"] == "/healthz":
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/plain"), (b"cache-control", b"no-store")],
            }
        )
        await send({"type": "http.response.body", "body": b"ok"})
        return
    await static_and_django(scope, receive, send)
