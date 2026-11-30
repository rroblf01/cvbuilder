import asyncio
import copy
import functools
import json
import logging
import re
from dataclasses import asdict

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError
from django.db.models import F
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import aget_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.http import require_GET, require_POST
from pydantic import ValidationError

from cvbuilder.asyncutils import arender

from . import ai, checks, fixes, importer, keywords, photos
from .models import CV
from .render import plain_text
from .schema import normalize
from .structures import STRUCTURES, editor_catalog
from .textutils import cv_plain_text, fold

MAX_CVS_PER_USER = 50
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
            return JsonResponse({"error": "not_found",
                                 "detail": "Este CV ya no existe: puede que se haya eliminado desde otra pestaña."},
                                status=404)
    return wrapper


def _photo_url(cv: CV) -> str:
    # The version busts browser caches after a change.
    return f"{reverse('cvs:photo', args=[cv.pk])}?v={cv.updated_at.timestamp():.0f}" if cv.has_photo else ""


async def _get_cv(request, pk: int) -> CV:
    user = await request.auser()
    return await aget_object_or_404(CV, pk=pk, owner=user)


def _json_body(request) -> dict:
    try:
        body = json.loads(request.body or b"{}")
    except (ValueError, UnicodeDecodeError):
        return {}
    return body if isinstance(body, dict) else {}


@login_required
@require_GET
async def cv_list(request):
    user = await request.auser()
    cvs = [cv async for cv in CV.objects.filter(owner=user).only("id", "title", "structure", "language",
                                                                  "updated_at", "data", "is_public",
                                                                  "public_slug")]
    rows = [{"cv": cv, "score": checks.review(cv.data, cv.language)["score"],
             "name": cv.data.get("personal", {}).get("full_name", "")} for cv in cvs]
    return await arender(request, "cvs/list.html", {"rows": rows, "structures": STRUCTURES})


@login_required
@require_POST
async def cv_create(request):
    user = await request.auser()
    if await CV.objects.filter(owner=user).acount() >= MAX_CVS_PER_USER:
        messages.error(request, f"Has alcanzado el máximo de {MAX_CVS_PER_USER} CVs.")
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
    await cv.asave()
    return redirect("cvs:edit", pk=cv.pk)


@login_required
@require_POST
async def cv_duplicate(request, pk: int):
    cv = await _get_cv(request, pk)
    user = await request.auser()
    if await CV.objects.filter(owner=user).acount() >= MAX_CVS_PER_USER:
        messages.error(request, f"Has alcanzado el máximo de {MAX_CVS_PER_USER} CVs.")
        return redirect("cvs:list")
    source_photo = await CV.objects.defer(None).only("photo", "photo_type").aget(pk=cv.pk)
    clone = CV(owner=user, title=f"{cv.title} (copia)"[:120], structure=cv.structure, language=cv.language,
               data=copy.deepcopy(cv.data), photo=source_photo.photo, photo_type=source_photo.photo_type)
    await clone.asave()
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
    return await arender(request, "cvs/editor.html", {
        "cv": cv,
        "catalog": editor_catalog(),
        "initial": {"id": cv.pk, "title": cv.title, "language": cv.language, "version": cv.version,
                    "data": cv.data, "review": checks.review(cv.data, cv.language),
                    "photo_url": _photo_url(cv),
                    "share": {"public": cv.is_public, "slug": cv.public_slug or _suggest_slug(cv),
                              "url": _public_url(request, cv) if cv.is_public else "",
                              "base": request.build_absolute_uri(reverse("public_preview", args=["x"]))[:-2]}},
        "ai_enabled": settings.AI_ENABLED,
    })


@login_required
@require_POST
@json_errors
async def cv_save(request, pk: int):
    """Autosave endpoint. Uses optimistic locking through ``version``."""
    user = await request.auser()
    body = _json_body(request)
    try:
        version = int(body.get("version"))
        data = normalize(body.get("data") or {})
    except (TypeError, ValueError, ValidationError) as exc:
        logger.warning("Rejected CV save for %s: %s", pk, str(exc)[:500])
        return JsonResponse({"error": "invalid", "detail": "Algún dato no es válido y no se ha guardado. Recarga la "
                                                          "página; si se repite, revisa el último cambio."},
                            status=400)
    title = str(body.get("title") or "").strip()[:120] or "CV sin título"
    language = body.get("language") if body.get("language") in ("es", "en") else "es"

    updated = await CV.objects.filter(pk=pk, owner=user, version=version).aupdate(
        data=data, title=title, language=language, version=F("version") + 1, updated_at=timezone.now())
    if not updated:
        if not await CV.objects.filter(pk=pk, owner=user).aexists():
            raise Http404
        return JsonResponse({"error": "conflict",
                             "detail": "Este CV se ha modificado en otra pestaña. Recarga para ver la última versión."},
                            status=409)
    return JsonResponse({"version": version + 1, "saved_at": timezone.localtime().strftime("%H:%M:%S"),
                         "review": checks.review(data, language)})


@login_required
@require_GET
async def cv_preview(request, pk: int):
    cv = await _get_cv(request, pk)
    show = cv.has_photo and cv.data.get("personal", {}).get("show_photo", True)
    return await arender(request, "cvs/preview.html", {"cv": cv, "data": cv.data, "lang": cv.language,
                                                      "photo_url": _photo_url(cv) if show else ""})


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
    result = await ai.review_cv(cv.data, cv.language)
    return JsonResponse({"checked": result.checked, "error": result.error,
                         "findings": [asdict(f) for f in result.findings]})


@login_required
@require_POST
@json_errors
async def ai_offer(request, pk: int):
    cv = await _get_cv(request, pk)
    offer = cv.data.get("target", {}).get("offer", "").strip()
    if len(offer) < 40:
        return JsonResponse({"error": "Pega primero el texto de la oferta (al menos un par de frases)."}, status=400)
    ai_keywords = await ai.extract_keywords(offer) if settings.AI_ENABLED else []
    merged = keywords.merge_keywords(ai_keywords, offer)
    result = keywords.match(cv_plain_text(cv.data), merged)
    headline = cv.data.get("personal", {}).get("headline", "")
    result["headline_in_offer"] = bool(headline) and any(
        len(w) > 3 and fold(w) in fold(offer) for w in headline.split())
    result["ai_used"] = bool(ai_keywords)
    return JsonResponse(result)


def _read_upload(request) -> tuple[bytes | None, str]:
    """Blocking: parses the multipart body and reads the uploaded file (may be a temp file on disk)."""
    upload = request.FILES.get("file")
    if upload is None:
        return None, ""
    if upload.size > importer.MAX_PDF_BYTES:
        return b"", upload.name
    return upload.read(), upload.name


@login_required
@require_POST
async def cv_import(request):
    """Create a CV from an uploaded PDF."""
    user = await request.auser()
    if await CV.objects.filter(owner=user).acount() >= MAX_CVS_PER_USER:
        messages.error(request, f"Has alcanzado el máximo de {MAX_CVS_PER_USER} CVs.")
        return redirect("cvs:list")
    data, filename = await sync_to_async(_read_upload, thread_sensitive=False)(request)
    if data is None:
        messages.error(request, "Selecciona un archivo PDF.")
        return redirect("cvs:list")
    language = request.POST.get("language") if request.POST.get("language") in ("es", "en") else "es"
    try:
        if not data:
            raise importer.ImportError_("El PDF ocupa más de 5 MB.")
        cv_data, report = await importer.import_pdf(data, language)
        cv_data = normalize(cv_data)
    except importer.ImportError_ as exc:
        messages.error(request, str(exc))
        return redirect("cvs:list")

    stem = filename.rsplit(".", 1)[0].strip() or "CV"
    cv = CV(owner=user, title=f"Importado: {stem}"[:120], structure="chronological", language=language,
            data=cv_data)
    if report.photo:
        cv.photo, cv.photo_type = report.photo
    await cv.asave()

    labels = {"experience": ("experiencia", "experiencias"), "education": ("formación", "formaciones"),
              "certifications": ("certificación", "certificaciones"), "projects": ("proyecto", "proyectos"),
              "languages": ("idioma", "idiomas"), "custom": ("otro", "otros")}
    found = [f"{n} {labels[k][n != 1]}" for k, n in report.sections.items() if k in labels and n]
    if report.photo:
        found.append("foto")
    summary = ", ".join(found) if found else "pocos datos"
    messages.success(request, f"CV importado ({summary}{', con ayuda de la IA' if report.ai_used else ''}). "
                              "Revisa cada sección: la importación automática puede equivocarse.")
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
    if upload is None or upload.size > photos.MAX_PHOTO_BYTES:
        return None
    return upload.read()


@login_required
@require_POST
@json_errors
async def cv_photo_upload(request, pk: int):
    cv = await _get_cv(request, pk)
    data = await sync_to_async(_read_photo_upload, thread_sensitive=False)(request)
    content_type = photos.sniff(data or b"")
    if not data or content_type is None:
        return JsonResponse({"error": "Sube una imagen JPG, PNG o WebP de menos de 2 MB."}, status=400)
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
            return JsonResponse({"error": "Usa entre 3 y 50 caracteres: letras minúsculas sin tildes, números y "
                                          "guiones (sin guion al principio ni al final)."}, status=400)
        if await CV.objects.filter(public_slug=slug).exclude(pk=cv.pk).aexists():
            return JsonResponse({"error": "Ese nombre ya está en uso. Prueba con otro."}, status=409)
    try:
        await CV.objects.filter(pk=cv.pk).aupdate(public_slug=slug or None, is_public=public and bool(slug))
    except IntegrityError:  # taken concurrently
        return JsonResponse({"error": "Ese nombre ya está en uso. Prueba con otro."}, status=409)
    cv.public_slug, cv.is_public = slug or None, public and bool(slug)
    return JsonResponse({"public": cv.is_public, "slug": cv.public_slug or "",
                         "url": _public_url(request, cv) if cv.is_public else ""})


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
    photo_url = (f"{reverse('public_photo', args=[slug])}?v={cv.updated_at.timestamp():.0f}" if show else "")
    response = await arender(request, "cvs/preview.html", {"cv": cv, "data": cv.data, "lang": cv.language,
                                                           "photo_url": photo_url, "public": True})
    return _no_index(response)


@require_GET
async def public_photo(request, slug: str):
    cv = await _get_public_cv(slug, "photo", "photo_type", "data")
    if not cv.photo or not cv.data.get("personal", {}).get("show_photo", True) \
            or cv.photo_type not in ("image/jpeg", "image/png", "image/webp"):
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
        return JsonResponse({"changes": [], "ai_used": False,
                             "note": "Este punto necesita información que solo tú conoces."})
    try:
        async with asyncio.timeout(settings.AI_TIMEOUT):
            proposal = await fixes.propose(asdict(finding), cv.data, cv.language)
    except TimeoutError:
        return JsonResponse({"error": "timeout", "detail": "La IA ha tardado demasiado. Inténtalo de nuevo."},
                            status=504)
    return JsonResponse(proposal.as_dict())
