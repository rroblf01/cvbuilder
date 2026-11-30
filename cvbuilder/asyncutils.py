"""
Async helpers that cover the parts of Django which are still synchronous.

Every helper keeps the event loop free: blocking work (template rendering,
form validation that may query the database, password hashing...) runs in a
worker thread through ``asgiref.sync.sync_to_async``.
"""

from asgiref.sync import sync_to_async
from django.contrib.auth import password_validation
from django.contrib.auth.hashers import make_password
from django.core.exceptions import ValidationError
from django.http import HttpResponse
from django.template.loader import render_to_string


async def arender(request, template_name: str, context: dict | None = None, status: int = 200,
                  content_type: str | None = None) -> HttpResponse:
    """Async counterpart of ``django.shortcuts.render``.

    The user is resolved asynchronously beforehand so that the ``auth``
    context processor never triggers a synchronous database query.
    """
    request.user = await request.auser()
    content = await sync_to_async(render_to_string)(template_name, context or {}, request)
    return HttpResponse(content, status=status, content_type=content_type)


async def aform_is_valid(form) -> bool:
    """Validate a form in a thread (clean methods may hit the database)."""
    return await sync_to_async(form.is_valid)()


async def avalidate_password(password: str, user=None) -> list[str]:
    """Run the configured password validators without blocking the loop."""
    try:
        await sync_to_async(password_validation.validate_password, thread_sensitive=False)(password, user)
    except ValidationError as exc:
        return list(exc.messages)
    return []


async def amake_password(password: str) -> str:
    """Hash a password in a worker thread (hashing is CPU intensive)."""
    return await sync_to_async(make_password, thread_sensitive=False)(password)
