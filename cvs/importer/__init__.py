"""
Import a CV from a PDF file.

Pipeline:

1. ``worker.aextract_pdf`` runs ``pdftext.extract_pdf``, which reads the text with pypdf in *layout* mode (it keeps the
   horizontal position of the text) and collects the links stored in the PDF
   annotations. Two-column layouts are detected and linearised column by
   column, so a sidebar does not get mixed with the main content.
2. ``parsing.parse_lines`` is a deterministic parser: section titles, date ranges
   (which mark the entries of experience, education...), lists of skills,
   languages with levels, contact data.
3. ``builder`` (with ``entries``) uses the small model only for what rules cannot decide
   (which header line is the job title, the degree, the name and headline),
   with the same grounded-extraction technique as the AI review: the model
   copies words from the text and the answer is discarded if they are not
   there. Every model failure leaves the heuristic result in place.
4. ``review`` checks that the result makes sense and asks again, entry by
   entry, for the fields that are still missing.

The result is a draft. The user is told to review it in the editor.
"""

import asyncio

from asgiref.sync import sync_to_async
from django.conf import settings

from .. import ai
from ..pdftext import ImportError_, PdfContent, PlacedLogo, linearize_page
from . import tasks  # noqa: F401  (registers the extraction tasks)
from .builder import assemble, clamp_to_schema, prepare
from .parsing import ROLE_WORDS, ParsedCV, heading_kind, named_dates, parse_lines, parse_month, strip_page_furniture
from .review import apply_repairs, audit
from .state import ImportReport, Prepared
from .worker import aextract_pdf

__all__ = [
    "ROLE_WORDS",
    "ImportError_",
    "ImportReport",
    "ParsedCV",
    "PdfContent",
    "PlacedLogo",
    "Prepared",
    "aextract_pdf",
    "apply_repairs",
    "audit",
    "build_cv_data",
    "clamp_to_schema",
    "heading_kind",
    "import_pdf",
    "linearize_page",
    "named_dates",
    "parse_lines",
    "parse_month",
    "strip_page_furniture",
]


async def build_cv_data(parsed: ParsedCV, lang: str, use_ai: bool) -> tuple[dict, ImportReport]:
    """Rules + AI. CPU-bound steps run in worker threads so the event loop never stalls on big PDFs."""
    report = ImportReport()
    prepared = await sync_to_async(prepare, thread_sensitive=False)(parsed)
    # One time budget for both rounds of questions.
    deadline = asyncio.get_running_loop().time() + settings.AI_TIMEOUT
    sem = asyncio.Semaphore(settings.AI_CONCURRENCY)

    async def ask(jobs: list) -> list[str | None]:
        if not (use_ai and jobs):
            return [None] * len(jobs)
        try:
            async with asyncio.timeout_at(deadline):
                answers = await asyncio.gather(*(ai.extract(sem, task, text) for task, _, text in jobs))
        except TimeoutError:
            if "La IA ha tardado demasiado; se han usado solo reglas." not in report.warnings:
                report.warnings.append("La IA ha tardado demasiado; se han usado solo reglas.")
            return [None] * len(jobs)
        report.ai_used = report.ai_used or any(a is not None for a in answers)
        return answers

    # Round 1: the fields the rules cannot tell apart (name, headline, role vs company...).
    jobs = prepared.jobs
    answers = await ask(jobs)
    ai_answer = {(task, id(target)): answer for (task, target, _), answer in zip(jobs, answers, strict=True)}
    data = await sync_to_async(assemble, thread_sensitive=False)(parsed, prepared, ai_answer, report)
    # Round 2: check that what was imported makes sense and ask again, entry by entry, for what is missing.
    repairs = await sync_to_async(audit, thread_sensitive=False)(data, prepared)
    answers = await ask(repairs)
    await sync_to_async(apply_repairs, thread_sensitive=False)(data, repairs, answers, report)
    return data, report


async def import_pdf(data: bytes, lang: str = "es") -> tuple[dict, ImportReport]:
    if len(data) > settings.CV_MAX_PDF_BYTES:
        raise ImportError_(f"El PDF ocupa más de {settings.CV_MAX_PDF_BYTES // (1024 * 1024)} MB.")
    content = await aextract_pdf(data)
    if len(" ".join(content.lines).split()) < 30:
        raise ImportError_(
            "El PDF casi no tiene texto seleccionable. Si es un escaneo o una imagen, no se puede "
            "importar (y tampoco lo leería bien un ATS)."
        )
    try:
        async with asyncio.timeout(20):
            parsed = await sync_to_async(parse_lines, thread_sensitive=False)(content)
    except TimeoutError:
        raise ImportError_("El PDF es demasiado complejo para importarlo.") from None
    built: tuple[dict, ImportReport] | None = None
    if settings.AI_ENABLED:
        try:
            async with ai.ai_slot(wait=2.0):
                built = await build_cv_data(parsed, lang, use_ai=True)
        except ai.AIBusy:
            pass
    if built is None:  # AI disabled or busy: rules only
        built = await build_cv_data(parsed, lang, use_ai=False)
    cv_data, report = built
    clamp_to_schema(cv_data)
    report.photo = content.photo
    return cv_data, report
