import base64
import json

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import aauthenticate, alogin, alogout, get_user_model
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError
from django.http import Http404, HttpResponse
from django.shortcuts import redirect
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from cvbuilder.asyncutils import amake_password, arender, avalidate_password
from cvbuilder.limits import add_hit, client_ip, hits, too_many_requests

from .forms import LoginForm, SignupForm


def _safe_next(request) -> str:
    target = request.POST.get("next") or request.GET.get("next") or ""
    if target and url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return target
    return settings.LOGIN_REDIRECT_URL


@require_http_methods(["GET", "POST"])
async def login_view(request):
    user = await request.auser()
    if user.is_authenticated:
        return redirect(_safe_next(request))

    error = None
    form = LoginForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        username = form.cleaned_data["username"].lower()
        # Only failed attempts count, per username + IP (a stranger cannot lock someone out from their IP),
        # plus a much higher per-username ceiling against guessing spread over many IPs.
        # The middleware also limits all login attempts per IP.
        user_ip = f"{username}|{client_ip(request)}"
        if settings.CV_RATE_LIMITS and (
            await hits("login-fail", user_ip) >= 10 or await hits("login-fail-user", username) >= 50
        ):
            return too_many_requests(request, "Demasiados intentos fallidos. Espera unos minutos.")
        user = await aauthenticate(
            request, username=form.cleaned_data["username"], password=form.cleaned_data["password"]
        )
        if user is None and settings.CV_RATE_LIMITS:
            await add_hit("login-fail", user_ip, 15 * 60)
            await add_hit("login-fail-user", username, 60 * 60)
        if user is not None:
            await alogin(request, user)
            return redirect(_safe_next(request))
        error = "Usuario o contraseña incorrectos."

    return await arender(
        request,
        "accounts/login.html",
        {"form": form, "error": error, "next": request.GET.get("next", "")},
        status=400 if error else 200,
    )


@require_http_methods(["GET", "POST"])
async def signup_view(request):
    if not settings.ALLOW_SIGNUP:
        raise Http404
    user = await request.auser()
    if user.is_authenticated:
        return redirect(settings.LOGIN_REDIRECT_URL)

    form = SignupForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        User = get_user_model()
        new_user = form.build_unsaved_user()
        if await User.objects.filter(username__iexact=new_user.username).aexists():
            form.add_error("username", "Ese nombre de usuario ya existe.")
        else:
            password = form.cleaned_data["password1"]
            for message in await avalidate_password(password, new_user):
                form.add_error("password1", message)
        if not form.errors:
            new_user.password = await amake_password(password)
            try:
                await new_user.asave()
            except IntegrityError:  # same username registered concurrently
                form.add_error("username", "Ese nombre de usuario ya existe.")
            else:
                await alogin(request, new_user, backend="django.contrib.auth.backends.ModelBackend")
                return redirect(settings.LOGIN_REDIRECT_URL)

    return await arender(request, "accounts/signup.html", {"form": form})


@require_POST
async def logout_view(request):
    await alogout(request)
    return redirect(settings.LOGOUT_REDIRECT_URL)


@login_required
@require_GET
async def account_view(request):
    from cvs.models import CV

    user = await request.auser()
    count = await CV.objects.filter(owner=user).acount()
    public = await CV.objects.filter(owner=user, is_public=True).acount()
    return await arender(request, "accounts/account.html", {"cv_count": count, "public_count": public})


@login_required
@require_GET
async def export_view(request):
    """Every piece of data stored about the user (GDPR access / portability)."""
    from cvs.models import CV

    user = await request.auser()
    cvs = []
    async for cv in CV.objects.defer(None).filter(owner=user).order_by("created_at"):
        cvs.append(
            {
                "title": cv.title,
                "structure": cv.structure,
                "language": cv.language,
                "created_at": cv.created_at.isoformat(),
                "updated_at": cv.updated_at.isoformat(),
                "public_link": {"slug": cv.public_slug, "published": cv.is_public},
                "data": cv.data,
                "previous_version": cv.previous_data,
                "logos": [
                    {
                        "item_id": logo.item_id,
                        "content_type": logo.content_type,
                        "base64": base64.b64encode(bytes(logo.image)).decode(),
                    }
                    async for logo in cv.logos.all()
                ],
                "photo": {"content_type": cv.photo_type, "base64": base64.b64encode(bytes(cv.photo)).decode()}
                if cv.photo
                else None,
            }
        )
    payload = {
        "exported_at": timezone.now().isoformat(),
        "account": {
            "username": user.get_username(),
            "email": user.email,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "date_joined": user.date_joined.isoformat(),
            "last_login": user.last_login.isoformat() if user.last_login else None,
        },
        "cvs": cvs,
    }
    response = HttpResponse(
        json.dumps(payload, ensure_ascii=False, indent=2), content_type="application/json; charset=utf-8"
    )
    response["Content-Disposition"] = f'attachment; filename="cvbuilder-{user.get_username()}.json"'
    response["Cache-Control"] = "no-store"
    return response


@login_required
@require_POST
async def delete_account_view(request):
    """Delete the account and everything in it (CVs, photos, public links). Requires the password."""
    user = await request.auser()
    if request.POST.get("confirm", "").strip().upper() != "BORRAR":
        messages.error(request, "Escribe BORRAR para confirmar.")
        return redirect("accounts:account")
    if not await user.acheck_password(request.POST.get("password", "")):
        messages.error(request, "La contraseña no es correcta.")
        return redirect("accounts:account")
    await alogout(request)
    await user.adelete()  # CVs are deleted in cascade
    messages.success(request, "Tu cuenta y todos tus datos se han borrado.")
    return redirect(settings.LOGIN_URL)
