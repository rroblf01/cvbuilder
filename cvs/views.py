import asyncio
import copy
import functools
import json
import logging
import re
from dataclasses import asdict
from datetime import datetime, timedelta

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError
from django.db.models import F, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import aget_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.http import require_GET, require_POST

from cvbuilder.asyncutils import arender

from . import ai, checks, fixes, importer, keywords, letters, offers, photos
from .models import CV, CompanyLogo
from .render import plain_text
from .schema import LimitError, normalize
from .structures import STRUCTURES, editor_catalog
from .textutils import cv_plain_text, fold

logger = logging.getLogger(__name__)


SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{1,48}[a-z0-9])$")


def _public_url(request, cv: CV) -> str:
    return request.build_absolute_uri(reverse("public_preview", args=[cv.public_slug])) if cv.public_slug else ""


def _suggest_slug(cv: CV) -> str:
    return slugify(cv.data.get("personal", {}).get("full_name", ""))[:40].strip("-") or f"cv-{cv.pk}"


def json_errors(view):
    """API views (called by the editor's JavaScript) always answer errors as JSON, even with DEBUG on."""

    @functools.wraps(view)
    async def wrapper(request, *args, **kwargs):
        try:
            return await view(request, *args, **kwargs)
        except Http404:
            return JsonResponse(
                {
                    "error": "not_found",
                    "detail": "Este CV ya no existe: puede que se haya eliminado desde otra pestaña.",
                },
                status=404,
            )

    return wrapper


async def _logo_urls(cv: CV, public_slug: str = "") -> dict[str, str]:
    """{item id: logo URL} for the entries of a CV (public URLs when ``public_slug`` is given)."""
    urls = {}
    async for item_id, updated_at in CompanyLogo.objects.filter(cv_id=cv.pk).values_list("item_id", "updated_at"):
        path = (
            reverse("public_logo", args=[public_slug, item_id])
            if public_slug
            else reverse("cvs:logo", args=[cv.pk, item_id])
        )
        urls[item_id] = f"{path}?v={updated_at.timestamp():.0f}"
    return urls


def _item_ids(data: dict) -> set[str]:
    return {item.get("id") for section in data.get("sections", []) for item in section.get("items", [])}


def _photo_url(cv: CV) -> str:
    # The version busts browser caches after a change.
    return f"{reverse('cvs:photo', args=[cv.pk])}?v={cv.updated_at.timestamp():.0f}" if cv.has_photo else ""


VERSION_SESSION_GAP = timedelta(minutes=30)


def _previous_label(saved_at: datetime | None) -> str:
    return timezone.localtime(saved_at).strftime("%d/%m/%Y %H:%M") if saved_at else ""


def _previous_info(saved_at: datetime | None) -> dict | None:
    if not saved_at:
        return None
    return {"saved_at": saved_at.isoformat(), "label": _previous_label(saved_at)}


async def areview(data: dict, lang: str) -> dict:
    """The rule-based review is pure CPU work: keep it off the event loop."""
    return await sync_to_async(checks.review, thread_sensitive=False)(data, lang)


def _too_big(data: dict) -> bool:
    return len(json.dumps(data, ensure_ascii=False).encode()) > settings.CV_MAX_CV_BYTES


def _quota_message() -> str:
    return (
        f"Puedes tener como máximo {settings.CV_MAX_CVS_PER_USER} CVs. Elimina uno para crear otro "
        "(o duplica y edita uno existente)."
    )


async def _at_quota(user) -> bool:
    return await CV.objects.filter(owner=user).acount() >= settings.CV_MAX_CVS_PER_USER


async def _save_within_quota(cv: CV) -> bool:
    """Save a new CV; undo it if concurrent requests pushed the user over the quota."""
    await cv.asave()
    newest = [
        pk
        async for pk in CV.objects.filter(owner_id=cv.owner_id)
        .order_by("created_at", "pk")
        .values_list("pk", flat=True)
    ]
    if cv.pk in newest[settings.CV_MAX_CVS_PER_USER :]:
        await CV.objects.filter(pk=cv.pk).adelete()
        return False
    return True


async def _get_cv(request, pk: int) -> CV:
    user = await request.auser()
    return await aget_object_or_404(CV, pk=pk, owner=user)


def _reject_constant(name: str):
    raise ValueError(f"invalid JSON constant {name}")


def _json_body(request) -> dict:
    try:
        # Infinity / NaN are not JSON: reject them instead of letting them reach int()/float() code.
        body = json.loads(request.body or b"{}", parse_constant=_reject_constant)
    except ValueError, UnicodeDecodeError:
        return {}
    return body if isinstance(body, dict) else {}


@login_required
@require_GET
async def cv_list(request):
    user = await request.auser()
    cvs = [
        cv
        async for cv in CV.objects.filter(owner=user).only(
            "id", "title", "structure", "language", "updated_at", "data", "is_public", "public_slug"
        )
    ]
    rows = [
        {
            "cv": cv,
            "score": (await areview(cv.data, cv.language))["score"],
            "name": cv.data.get("personal", {}).get("full_name", ""),
        }
        for cv in cvs
    ]
    return await arender(
        request,
        "cvs/list.html",
        {
            "rows": rows,
            "structures": STRUCTURES,
            "max_cvs": settings.CV_MAX_CVS_PER_USER,
            "at_quota": len(rows) >= settings.CV_MAX_CVS_PER_USER,
            "max_pdf_mb": settings.CV_MAX_PDF_BYTES // (1024 * 1024),
        },
    )


@login_required
@require_POST
async def cv_create(request):
    user = await request.auser()
    if await _at_quota(user):
        messages.error(request, _quota_message())
        return redirect("cvs:list")
    structure = request.POST.get("structure", "chronological")
    if structure not in STRUCTURES:
        structure = "chronological"
    language = request.POST.get("language") if request.POST.get("language") in ("es", "en") else "es"
    title = (request.POST.get("title") or "").strip()[:120] or f"CV {STRUCTURES[structure]['label'].lower()}"
    cv = CV.build(user, title, structure, language)
    full_name = user.get_full_name()
    if full_name:
        cv.data["personal"]["full_name"] = full_name
    cv.data["personal"]["email"] = user.email or ""
    if not await _save_within_quota(cv):
        messages.error(request, _quota_message())
        return redirect("cvs:list")
    return redirect("cvs:edit", pk=cv.pk)


@login_required
@require_POST
async def cv_duplicate(request, pk: int):
    cv = await _get_cv(request, pk)
    user = await request.auser()
    if await _at_quota(user):
        messages.error(request, _quota_message())
        return redirect("cvs:list")
    source_photo = await CV.objects.defer(None).only("photo", "photo_type").aget(pk=cv.pk)
    clone = CV(
        owner=user,
        title=f"{cv.title} (copia)"[:120],
        structure=cv.structure,
        language=cv.language,
        data=copy.deepcopy(cv.data),
        photo=source_photo.photo,
        photo_type=source_photo.photo_type,
    )
    if not await _save_within_quota(clone):
        messages.error(request, _quota_message())
        return redirect("cvs:list")
    await CompanyLogo.objects.abulk_create(
        [
            CompanyLogo(cv=clone, item_id=logo.item_id, image=logo.image, content_type=logo.content_type)
            async for logo in CompanyLogo.objects.filter(cv_id=cv.pk)
        ]
    )
    messages.success(request, "CV duplicado. Adáptalo a la nueva oferta.")
    return redirect("cvs:edit", pk=clone.pk)


@login_required
@require_POST
async def cv_delete(request, pk: int):
    cv = await _get_cv(request, pk)
    title = cv.title
    await cv.adelete()
    messages.success(request, f"«{title}» eliminado.")
    return redirect("cvs:list")


@login_required
@require_GET
async def cv_edit(request, pk: int):
    cv = await _get_cv(request, pk)
    return await arender(
        request,
        "cvs/editor.html",
        {
            "cv": cv,
            "catalog": editor_catalog(),
            "initial": {
                "id": cv.pk,
                "title": cv.title,
                "language": cv.language,
                "version": cv.version,
                "data": cv.data,
                "review": await areview(cv.data, cv.language),
                "photo_url": _photo_url(cv),
                "logos": await _logo_urls(cv),
                "previous": _previous_info(cv.previous_saved_at) if cv.previous_data else None,
                "share": {
                    "public": cv.is_public,
                    "slug": cv.public_slug or _suggest_slug(cv),
                    "url": _public_url(request, cv) if cv.is_public else "",
                    "base": request.build_absolute_uri(reverse("public_preview", args=["x"]))[:-2],
                },
            },
            "ai_enabled": settings.AI_ENABLED,
        },
    )


@login_required
@require_POST
@json_errors
async def cv_save(request, pk: int):
    """Autosave endpoint. Uses optimistic locking through ``version``."""
    user = await request.auser()
    body = _json_body(request)
    version = body.get("version")
    if not isinstance(version, int) or isinstance(version, bool):
        return JsonResponse({"error": "invalid", "detail": "Petición no válida: recarga la página."}, status=400)
    try:
        data = normalize(body.get("data") or {})
    except (TypeError, ValueError) as exc:
        logger.warning("Rejected CV save for %s: %s", pk, str(exc)[:500])
        detail = (
            f"{exc} El último cambio no se ha guardado."
            if isinstance(exc, LimitError)
            else (
                "Algún dato no es válido y no se ha guardado. Recarga la página; si se repite, revisa el último cambio."
            )
        )
        return JsonResponse({"error": "invalid", "detail": detail}, status=400)
    if _too_big(data):
        return JsonResponse(
            {
                "error": "too_large",
                "detail": f"El CV supera el tamaño máximo ({settings.CV_MAX_CV_BYTES // 1024} KB de "
                "texto). Acorta alguna sección; el último cambio no se ha guardado.",
            },
            status=413,
        )
    title = str(body.get("title") or "").strip()[:120] or "CV sin título"
    language = "en" if body.get("language") == "en" else "es"

    # Forget dismissed recommendations that no longer exist (deleted entries...), so the list stays small.
    valid_ids = await sync_to_async(checks.all_ids, thread_sensitive=False)(data, language)
    data["dismissed"] = [d for d in data["dismissed"] if d in valid_ids]
    now = timezone.now()
    fields = {"data": data, "title": title, "language": language, "version": F("version") + 1, "updated_at": now}
    current = CV.objects.filter(pk=pk, owner=user, version=version)
    # Version history: the first save after a pause keeps the previous content (copied inside the UPDATE).
    cutoff = now - VERSION_SESSION_GAP
    snapshot = await current.filter(Q(previous_saved_at__isnull=True) | Q(previous_saved_at__lt=cutoff)).aupdate(
        previous_data=F("data"), previous_saved_at=now, **fields
    )
    updated = snapshot or await current.aupdate(**fields)
    if not updated:
        if not await CV.objects.filter(pk=pk, owner=user).aexists():
            raise Http404
        return JsonResponse(
            {
                "error": "conflict",
                "detail": "Este CV se ha modificado en otra pestaña. Recarga para ver la última versión.",
            },
            status=409,
        )
    # Logos of entries that no longer exist are deleted.
    await CompanyLogo.objects.filter(cv_id=pk).exclude(item_id__in=_item_ids(data)).adelete()
    response = {
        "version": version + 1,
        "saved_at": timezone.localtime().strftime("%H:%M:%S"),
        "review": await areview(data, language),
    }
    if snapshot:
        response["previous"] = _previous_info(now)
    return JsonResponse(response)


@login_required
@require_GET
async def cv_preview(request, pk: int):
    cv = await _get_cv(request, pk)
    show = cv.has_photo and cv.data.get("personal", {}).get("show_photo", True)
    return await arender(
        request,
        "cvs/preview.html",
        {
            "cv": cv,
            "data": cv.data,
            "lang": cv.language,
            "photo_url": _photo_url(cv) if show else "",
            "logos": await _logo_urls(cv),
        },
    )


@login_required
@require_GET
async def cv_text(request, pk: int):
    cv = await _get_cv(request, pk)
    return HttpResponse(plain_text(cv.data, cv.language), content_type="text/plain; charset=utf-8")


@login_required
@require_GET
async def cv_export(request, pk: int):
    cv = await _get_cv(request, pk)
    payload = {"title": cv.title, "language": cv.language, "structure": cv.structure, "data": cv.data}
    response = JsonResponse(payload, json_dumps_params={"ensure_ascii": False, "indent": 2})
    response["Content-Disposition"] = f'attachment; filename="cv-{cv.pk}.json"'
    return response


@login_required
@require_POST
@json_errors
async def ai_review(request, pk: int):
    if not settings.AI_ENABLED:
        return JsonResponse({"error": "La IA está desactivada en este servidor."}, status=503)
    cv = await _get_cv(request, pk)
    try:
        async with ai.ai_slot():
            result = await ai.review_cv(cv.data, cv.language)
    except ai.AIBusy:
        return JsonResponse(
            {
                "error": "busy",
                "detail": "La IA está atendiendo muchas peticiones ahora mismo. Inténtalo de nuevo en unos segundos.",
            },
            status=503,
        )
    return JsonResponse(
        {"checked": result.checked, "error": result.error, "findings": [asdict(f) for f in result.findings]}
    )


@login_required
@require_POST
@json_errors
async def ai_offer(request, pk: int):
    cv = await _get_cv(request, pk)
    offer = cv.data.get("target", {}).get("offer", "").strip()
    if len(offer) < 40:
        return JsonResponse({"error": "Pega primero el texto de la oferta (al menos un par de frases)."}, status=400)
    ai_keywords = []
    if settings.AI_ENABLED:
        try:
            async with ai.ai_slot():
                ai_keywords = await ai.extract_keywords(offer)
        except ai.AIBusy:
            pass  # the rule-based keywords still work
    merged = keywords.merge_keywords(ai_keywords, offer)
    result = keywords.match(cv_plain_text(cv.data), merged)
    headline = cv.data.get("personal", {}).get("headline", "")
    result["headline_in_offer"] = bool(headline) and any(
        len(w) > 3 and fold(w) in fold(offer) for w in headline.split()
    )
    result["ai_used"] = bool(ai_keywords)
    return JsonResponse(result)


def _read_upload(request) -> tuple[bytes | None, str]:
    """Blocking: parses the multipart body and reads the uploaded file (may be a temp file on disk)."""
    upload = request.FILES.get("file")
    if upload is None:
        return None, ""
    if upload.size > settings.CV_MAX_PDF_BYTES:
        return b"", upload.name
    return upload.read(), upload.name


@login_required
@require_POST
async def cv_import(request):
    """Create a CV from an uploaded PDF."""
    user = await request.auser()
    if await _at_quota(user):
        messages.error(request, _quota_message())
        return redirect("cvs:list")
    data, filename = await sync_to_async(_read_upload, thread_sensitive=False)(request)
    if data is None:
        messages.error(request, "Selecciona un archivo PDF.")
        return redirect("cvs:list")
    language = request.POST.get("language") if request.POST.get("language") in ("es", "en") else "es"
    try:
        if not data:
            raise importer.ImportError_(f"El PDF ocupa más de {settings.CV_MAX_PDF_BYTES // (1024 * 1024)} MB.")
        cv_data, report = await importer.import_pdf(data, language)
        cv_data = normalize(cv_data)
    except importer.ImportError_ as exc:
        messages.error(request, str(exc))
        return redirect("cvs:list")
    except ValueError as exc:  # safety net (includes pydantic errors): the importer clamps data to the schema
        logger.warning("Imported CV rejected by the schema: %s", str(exc)[:500])
        messages.error(request, "No hemos podido convertir este PDF en un CV. Prueba a crearlo desde cero.")
        return redirect("cvs:list")

    stem = filename.rsplit(".", 1)[0].strip() or "CV"
    cv = CV(owner=user, title=f"Importado: {stem}"[:120], structure="chronological", language=language, data=cv_data)
    if report.photo:
        cv.photo, cv.photo_type = report.photo
    if _too_big(cv_data):
        messages.error(request, "El CV del PDF es demasiado largo para importarlo.")
        return redirect("cvs:list")
    if not await _save_within_quota(cv):
        messages.error(request, _quota_message())
        return redirect("cvs:list")
    logos = [
        CompanyLogo(cv=cv, item_id=item_id, image=image, content_type=content_type)
        for item_id, (image, content_type) in report.logos.items()
        if item_id in _item_ids(cv_data)
        and photos.validate_photo(image, _logo_limit("LOGO_MAX_BYTES"), _logo_limit("LOGO_MAX_SIDE"))[0]
    ][: _logo_limit("LOGOS_PER_CV")]
    await CompanyLogo.objects.abulk_create(logos)

    labels = {
        "experience": ("experiencia", "experiencias"),
        "education": ("formación", "formaciones"),
        "certifications": ("certificación", "certificaciones"),
        "projects": ("proyecto", "proyectos"),
        "languages": ("idioma", "idiomas"),
        "custom": ("otro", "otros"),
    }
    found = [f"{n} {labels[k][n != 1]}" for k, n in report.sections.items() if k in labels and n]
    if report.photo:
        found.append("foto")
    if logos:
        found.append(f"{len(logos)} logo{'s' if len(logos) != 1 else ''}")
    summary = ", ".join(found) if found else "pocos datos"
    messages.success(
        request,
        f"CV importado ({summary}{', con ayuda de la IA' if report.ai_used else ''}). "
        "Revisa cada sección: la importación automática puede equivocarse.",
    )
    for warning in report.warnings:
        messages.warning(request, warning)
    return redirect("cvs:edit", pk=cv.pk)


@login_required
@require_GET
async def cv_photo(request, pk: int):
    """Serve the photo only to the owner of the CV."""
    user = await request.auser()
    cv = await aget_object_or_404(CV.objects.defer(None).only("photo", "photo_type"), pk=pk, owner=user)
    if not cv.photo or cv.photo_type not in ("image/jpeg", "image/png", "image/webp"):
        raise Http404
    response = HttpResponse(bytes(cv.photo), content_type=cv.photo_type)
    response["Cache-Control"] = "private, max-age=86400"
    response["Content-Security-Policy"] = "default-src 'none'"
    return response


def _read_photo_upload(request) -> bytes | None:
    """Blocking: parse the multipart body and read the file."""
    upload = request.FILES.get("photo")
    if upload is None or upload.size > settings.CV_MAX_PHOTO_BYTES:
        return None
    return upload.read()


@login_required
@require_POST
@json_errors
async def cv_photo_upload(request, pk: int):
    cv = await _get_cv(request, pk)
    data = await sync_to_async(_read_photo_upload, thread_sensitive=False)(request)
    content_type, error = photos.validate_photo(data or b"", settings.CV_MAX_PHOTO_BYTES, settings.CV_MAX_PHOTO_SIDE)
    if content_type is None:
        return JsonResponse({"error": "invalid_photo", "detail": error}, status=400)
    now = timezone.now()
    await CV.objects.filter(pk=cv.pk).aupdate(photo=data, photo_type=content_type, updated_at=now)
    cv.photo_type, cv.updated_at = content_type, now
    return JsonResponse({"url": _photo_url(cv)})


@login_required
@require_POST
@json_errors
async def cv_photo_delete(request, pk: int):
    cv = await _get_cv(request, pk)
    await CV.objects.filter(pk=cv.pk).aupdate(photo=None, photo_type="", updated_at=timezone.now())
    return JsonResponse({"url": ""})


@login_required
@require_POST
@json_errors
async def cv_share(request, pk: int):
    """Publish / unpublish the public link and choose its name."""
    cv = await _get_cv(request, pk)
    body = _json_body(request)
    public = bool(body.get("public"))
    slug = str(body.get("slug") or "").strip().lower()
    if public or slug:
        if not SLUG_RE.match(slug):
            return JsonResponse(
                {
                    "error": "Usa entre 3 y 50 caracteres: letras minúsculas sin tildes, números y "
                    "guiones (sin guion al principio ni al final)."
                },
                status=400,
            )
        if await CV.objects.filter(public_slug=slug).exclude(pk=cv.pk).aexists():
            return JsonResponse({"error": "Ese nombre ya está en uso. Prueba con otro."}, status=409)
    try:
        await CV.objects.filter(pk=cv.pk).aupdate(public_slug=slug or None, is_public=public and bool(slug))
    except IntegrityError:  # taken concurrently
        return JsonResponse({"error": "Ese nombre ya está en uso. Prueba con otro."}, status=409)
    cv.public_slug, cv.is_public = slug or None, public and bool(slug)
    return JsonResponse(
        {"public": cv.is_public, "slug": cv.public_slug or "", "url": _public_url(request, cv) if cv.is_public else ""}
    )


async def _get_public_cv(slug: str, *fields: str) -> CV:
    queryset = CV.objects.defer(None).only(*fields) if fields else CV.objects
    return await aget_object_or_404(queryset, public_slug=slug, is_public=True)


def _no_index(response: HttpResponse) -> HttpResponse:
    response["X-Robots-Tag"] = "noindex, nofollow"
    response["Cache-Control"] = "no-cache"
    return response


@require_GET
async def public_preview(request, slug: str):
    """The shared CV: same HTML as the printable version, readable without an account."""
    cv = await _get_public_cv(slug)
    show = cv.has_photo and cv.data.get("personal", {}).get("show_photo", True)
    photo_url = f"{reverse('public_photo', args=[slug])}?v={cv.updated_at.timestamp():.0f}" if show else ""
    response = await arender(
        request,
        "cvs/preview.html",
        {
            "cv": cv,
            "data": cv.data,
            "lang": cv.language,
            "photo_url": photo_url,
            "public": True,
            "logos": await _logo_urls(cv, public_slug=slug),
        },
    )
    return _no_index(response)


@require_GET
async def public_photo(request, slug: str):
    cv = await _get_public_cv(slug, "photo", "photo_type", "data")
    if (
        not cv.photo
        or not cv.data.get("personal", {}).get("show_photo", True)
        or cv.photo_type not in ("image/jpeg", "image/png", "image/webp")
    ):
        raise Http404
    response = HttpResponse(bytes(cv.photo), content_type=cv.photo_type)
    response["Content-Security-Policy"] = "default-src 'none'"
    return _no_index(response)


@login_required
@require_POST
@json_errors
async def ai_fix(request, pk: int):
    """Proposed changes to solve one recommendation. Nothing is applied: the user reviews each change."""
    cv = await _get_cv(request, pk)
    finding_id = str(_json_body(request).get("finding") or "")[:120]
    finding = next((f for f in checks.run_checks(cv.data, cv.language) if f.id == finding_id), None)
    if finding is None:
        return JsonResponse({"changes": [], "note": "Este punto ya está resuelto.", "ai_used": False})
    if not fixes.is_fixable(finding.id):
        return JsonResponse(
            {"changes": [], "ai_used": False, "note": "Este punto necesita información que solo tú conoces."}
        )
    try:
        async with ai.ai_slot(), asyncio.timeout(settings.AI_TIMEOUT):
            proposal = await fixes.propose(asdict(finding), cv.data, cv.language)
    except ai.AIBusy:
        return JsonResponse(
            {
                "error": "busy",
                "detail": "La IA está atendiendo muchas peticiones ahora mismo. Inténtalo de nuevo en unos segundos.",
            },
            status=503,
        )
    except TimeoutError:
        return JsonResponse(
            {"error": "timeout", "detail": "La IA ha tardado demasiado. Inténtalo de nuevo."}, status=504
        )
    return JsonResponse(proposal.as_dict())


@login_required
@require_POST
@json_errors
async def cv_version_save(request, pk: int):
    """Keep the current content as the previous version (before big changes such as applying many fixes)."""
    cv = await _get_cv(request, pk)
    now = timezone.now()
    await CV.objects.filter(pk=cv.pk).aupdate(previous_data=F("data"), previous_saved_at=now)
    return JsonResponse({"previous": _previous_info(now)})


@login_required
@require_POST
@json_errors
async def cv_version_restore(request, pk: int):
    """Swap current and previous content, so a restore can be undone the same way."""
    cv = await _get_cv(request, pk)
    swapped = await CV.objects.filter(pk=cv.pk, previous_data__isnull=False).aupdate(
        data=F("previous_data"),
        previous_data=F("data"),
        previous_saved_at=timezone.now(),
        version=F("version") + 1,
        updated_at=timezone.now(),
    )
    if not swapped:
        return JsonResponse({"error": "no_version", "detail": "No hay ninguna versión anterior guardada."}, status=400)
    return JsonResponse({"ok": True})


@login_required
@require_GET
async def cv_version_preview(request, pk: int):
    cv = await _get_cv(request, pk)
    if not cv.previous_data:
        raise Http404
    data = cv.previous_data
    show = cv.has_photo and data.get("personal", {}).get("show_photo", True)
    return await arender(
        request,
        "cvs/preview.html",
        {
            "cv": cv,
            "data": data,
            "lang": cv.language,
            "photo_url": _photo_url(cv) if show else "",
            "previous_label": _previous_label(cv.previous_saved_at),
            "logos": await _logo_urls(cv),
        },
    )


async def _analyze_saved_offer(cv: CV):
    """(OfferInfo, error response). Uses the AI if a slot is free, the rules otherwise."""
    offer = cv.data.get("target", {}).get("offer", "").strip()
    if len(offer) < 40:
        return None, JsonResponse(
            {"error": "no_offer", "detail": "Pega primero el texto de la oferta (al menos un par de frases)."},
            status=400,
        )
    try:
        async with ai.ai_slot(), asyncio.timeout(settings.AI_TIMEOUT):
            return await offers.analyze_offer(offer, cv.data), None
    except ai.AIBusy, TimeoutError:
        return await offers.analyze_offer(offer, cv.data, use_ai=False), None


@login_required
@require_POST
@json_errors
async def ai_letter(request, pk: int):
    """Cover letter draft for the saved job offer. The user edits it in the editor."""
    cv = await _get_cv(request, pk)
    info, error = await _analyze_saved_offer(cv)
    if error:
        return error
    notes = []
    if info.missing:
        notes.append(
            "La oferta menciona " + ", ".join(info.missing[:6]) + ", que no aparece en tu CV. Si tienes esa "
            "experiencia, menciónala en la carta."
        )
    if not info.job_title:
        notes.append("No hemos encontrado el nombre del puesto en la oferta: complétalo en la carta.")
    return JsonResponse(
        {
            "letter": letters.build_letter(cv.data, info, cv.language),
            "notes": notes,
            "ai_used": info.ai_used,
            "job_title": info.job_title,
            "company": info.company,
        }
    )


@login_required
@require_POST
@json_errors
async def ai_tailor(request, pk: int):
    """Proposed changes to adapt the CV to the saved job offer (reviewed and applied by the user)."""
    cv = await _get_cv(request, pk)
    info, error = await _analyze_saved_offer(cv)
    if error:
        return error
    return JsonResponse(fixes.propose_tailoring(cv.data, info, cv.language).as_dict())


def _logo_limit(name: str) -> int:
    return getattr(settings, f"CV_{name}", getattr(photos, name))


def _image_response(image: bytes, content_type: str) -> HttpResponse:
    if content_type not in ("image/jpeg", "image/png", "image/webp"):
        raise Http404
    response = HttpResponse(bytes(image), content_type=content_type)
    response["Content-Security-Policy"] = "default-src 'none'"
    return response


@login_required
@require_GET
async def cv_logo(request, pk: int, item_id: str):
    cv = await _get_cv(request, pk)
    logo = await aget_object_or_404(CompanyLogo, cv_id=cv.pk, item_id=item_id)
    response = _image_response(logo.image, logo.content_type)
    response["Cache-Control"] = "private, max-age=86400"
    return response


def _read_logo_upload(request) -> bytes | None:
    """Blocking: parse the multipart body and read the file."""
    upload = request.FILES.get("logo")
    if upload is None or upload.size > _logo_limit("LOGO_MAX_BYTES"):
        return None
    return upload.read()


@login_required
@require_POST
@json_errors
async def cv_logo_upload(request, pk: int, item_id: str):
    cv = await _get_cv(request, pk)
    if item_id not in _item_ids(cv.data):
        return JsonResponse(
            {"error": "unknown_item", "detail": "Guarda la entrada antes de añadir el logo."}, status=400
        )
    if not await CompanyLogo.objects.filter(
        cv_id=cv.pk, item_id=item_id
    ).aexists() and await CompanyLogo.objects.filter(cv_id=cv.pk).acount() >= _logo_limit("LOGOS_PER_CV"):
        return JsonResponse({"error": "too_many", "detail": "Has llegado al máximo de logos en este CV."}, status=400)
    data = await sync_to_async(_read_logo_upload, thread_sensitive=False)(request)
    content_type, error = photos.validate_photo(
        data or b"", _logo_limit("LOGO_MAX_BYTES"), _logo_limit("LOGO_MAX_SIDE")
    )
    if content_type is None:
        return JsonResponse({"error": "invalid_logo", "detail": error.replace("foto", "imagen")}, status=400)
    logo, _ = await CompanyLogo.objects.aupdate_or_create(
        cv_id=cv.pk, item_id=item_id, defaults={"image": data, "content_type": content_type}
    )
    return JsonResponse({"url": f"{reverse('cvs:logo', args=[cv.pk, item_id])}?v={logo.updated_at.timestamp():.0f}"})


@login_required
@require_POST
@json_errors
async def cv_logo_delete(request, pk: int, item_id: str):
    cv = await _get_cv(request, pk)
    await CompanyLogo.objects.filter(cv_id=cv.pk, item_id=item_id).adelete()
    return JsonResponse({"url": ""})


@require_GET
async def public_logo(request, slug: str, item_id: str):
    cv = await _get_public_cv(slug)
    logo = await aget_object_or_404(CompanyLogo, cv_id=cv.pk, item_id=item_id)
    return _no_index(_image_response(logo.image, logo.content_type))
