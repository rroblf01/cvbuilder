"""
Import a CV from a PDF file.

Pipeline:

1. ``extract_pdf`` reads the text with pypdf in *layout* mode (it keeps the
   horizontal position of the text) and collects the links stored in the PDF
   annotations. Two-column layouts are detected and linearised column by
   column, so a sidebar does not get mixed with the main content.
2. ``parse_lines`` is a deterministic parser: section titles, date ranges
   (which mark the entries of experience, education...), lists of skills,
   languages with levels, contact data.
3. ``ai_assist`` uses the small model only for what rules cannot decide
   (which header line is the job title, the degree, the name and headline),
   with the same grounded-extraction technique as the AI review: the model
   copies words from the text and the answer is discarded if they are not
   there. Every model failure leaves the heuristic result in place.

The result is a draft. The user is told to review it in the editor.
"""

import asyncio
import concurrent.futures
import io
import logging
import multiprocessing
import re
import threading
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from asgiref.sync import sync_to_async
from django.conf import settings

from . import ai
from .photos import extract_photo
from .structures import DEFAULT_DESIGN, SECTION_TYPES, empty_item, new_section
from .textutils import EMAIL_RE, fold, words

logger = logging.getLogger(__name__)

MAX_PAGES = 10


class ImportError_(Exception):
    """Error shown to the user."""


# --- 1. PDF to lines -------------------------------------------------------------------------


@dataclass
class PdfContent:
    lines: list[str]
    links: list[str] = field(default_factory=list)
    photo: tuple[bytes, str] | None = None


GAP_RE = re.compile(r" {3,}")


def _find_column(lines: list[str]) -> int | None:
    """Character position where a right column starts, if the page has two columns."""
    content = [ln for ln in lines if ln.strip()]
    if len(content) < 8:
        return None
    width = max(len(ln) for ln in content)
    both: dict[int, int] = {}
    for line in content:
        for match in GAP_RE.finditer(line):
            x = match.end()
            if x < len(line) and line[: match.start()].strip():
                both[x] = both.get(x, 0) + 1
    best = None
    for x in both:
        if not 0.2 * width <= x <= 0.75 * width:
            continue
        # Count neighbours too: layout output jitters by a character or two.
        total = sum(both.get(x + d, 0) for d in (-2, -1, 0, 1, 2))
        right_only = sum(1 for ln in content if abs((len(ln) - len(ln.lstrip())) - x) <= 2)
        if total >= max(4, 0.12 * len(content)) and right_only >= 3 and (best is None or total > best[1]):
            best = (x, total)
    return best[0] if best else None


def _split_at(line: str, column: int) -> tuple[str, str] | None:
    """(left, right) if the line has text in the right column, else None."""
    indent = len(line) - len(line.lstrip())
    if line.strip() and abs(indent - column) <= 2:
        return "", line.strip()
    for match in GAP_RE.finditer(line):
        if abs(match.end() - column) <= 2 and line[: match.start()].strip():
            return line[: match.start()], line[match.end() :]
    return None


def linearize_page(text: str) -> list[str]:
    """Page text (layout mode) to reading-order lines, splitting a two-column region."""
    raw = text.splitlines()
    column = _find_column(raw)
    if column is None:
        return raw
    splits = [_split_at(ln, column) for ln in raw]
    last_right = max(i for i, s in enumerate(splits) if s is not None)
    left, right = [], []
    for line, split in zip(raw[: last_right + 1], splits[: last_right + 1], strict=True):
        if split is None:
            left.append(line)
        else:
            left.append(split[0])
            right.append(split[1])
    return left + right + raw[last_right + 1 :]


def _clean_line(line: str) -> str:
    # NFKC turns ligatures such as "ﬁ" and non-breaking spaces into plain characters.
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", line)).strip()


def _cells(line: str) -> list[str]:
    """Parts of a layout line separated by wide gaps ("Inglés      INTERMEDIO")."""
    return [_clean_line(c) for c in GAP_RE.split(line) if c.strip()]


def extract_pdf(data: bytes) -> PdfContent:
    """Blocking: run it in a thread (see ``aextract_pdf``)."""
    from pypdf import PdfReader, apply_configuration

    if not data.startswith(b"%PDF"):
        raise ImportError_("El archivo no es un PDF.")
    with apply_configuration(**PYPDF_LIMITS):
        return _extract_pdf(data, PdfReader)


# Much stricter than pypdf's defaults (75 MB per stream): a CV never needs more, and it stops
# decompression bombs early.
PYPDF_LIMITS: dict[str, Any] = {
    "maximum_declared_stream_length": 20_000_000,
    "zlib_maximum_output_length": 30_000_000,
    "lzw_maximum_output_length": 30_000_000,
    "run_length_maximum_output_length": 30_000_000,
    "jbig2_maximum_output_length": 30_000_000,
    "brotli_maximum_output_length": 30_000_000,
    "array_based_stream_maximum_output_length": 30_000_000,
    "image_maximum_buffer_size": 30_000_000,
    "stream_decoding_work_maximum_length": 100_000_000,
    "page_tree_maximum_page_entries": 1_000,
    "embedded_files_maximum_count": 0,
}


def _extract_pdf(data: bytes, PdfReader) -> PdfContent:
    from pypdf.errors import LimitReachedError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception:
                raise ImportError_("El PDF está protegido con contraseña.") from None
        if len(reader.pages) > MAX_PAGES:
            raise ImportError_(f"El PDF tiene más de {MAX_PAGES} páginas; no parece un CV.")
        lines: list[str] = []
        links: list[str] = []
        for page in reader.pages:
            try:
                text = page.extract_text(extraction_mode="layout") or ""
            except Exception:  # some fonts break layout mode; plain mode is more tolerant
                text = page.extract_text() or ""
            lines += [line[:MAX_LINE_CHARS] for line in linearize_page(text)]
            if sum(len(line) for line in lines) > MAX_TEXT_CHARS:
                break
            for annot in page.get("/Annots") or []:
                try:
                    uri = annot.get_object().get("/A", {}).get("/URI")
                except Exception:
                    uri = None
                if isinstance(uri, str) and uri not in links:
                    links.append(uri)
        photo = extract_photo(reader)
    except ImportError_:
        raise
    except LimitReachedError as exc:  # decompression bombs and other oversized structures
        logger.warning("PDF rejected by resource limits: %s", exc)
        raise ImportError_("El PDF es demasiado complejo o pesado para importarlo.") from exc
    except Exception as exc:  # a malformed PDF must never become a server error
        logger.info("Unreadable PDF: %s: %s", type(exc).__name__, exc)
        raise ImportError_("No se ha podido leer el PDF. ¿Está dañado?") from exc
    return PdfContent(lines=lines, links=links, photo=photo)


# PDF parsing runs in separate processes: pypdf holds the GIL during long operations, so a thread would
# still stall the event loop, and a stuck parse can only be stopped by killing its process.
_pool: concurrent.futures.ProcessPoolExecutor | None = None
_pool_lock = threading.Lock()
PDF_WORKERS = 2
PDF_TIMEOUT = 30


def _get_pool() -> concurrent.futures.ProcessPoolExecutor:
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = concurrent.futures.ProcessPoolExecutor(
                max_workers=PDF_WORKERS, mp_context=multiprocessing.get_context("forkserver")
            )
        return _pool


def _kill_pool() -> None:
    """Terminate the worker processes (a hostile PDF is still being parsed) and start fresh next time."""
    global _pool
    with _pool_lock:
        pool, _pool = _pool, None
    if pool is not None:
        for process in list(getattr(pool, "_processes", {}).values()):
            process.kill()
        pool.shutdown(wait=False, cancel_futures=True)


async def aextract_pdf(data: bytes) -> PdfContent:
    """Parse the PDF in a worker process with a hard time limit."""
    loop = asyncio.get_running_loop()
    try:
        future = loop.run_in_executor(_get_pool(), extract_pdf, data)
        async with asyncio.timeout(PDF_TIMEOUT):
            return await future
    except TimeoutError:
        _kill_pool()
        raise ImportError_("El PDF es demasiado complejo para importarlo.") from None
    except concurrent.futures.process.BrokenProcessPool:
        _kill_pool()
        raise ImportError_("No se ha podido leer el PDF. ¿Está dañado?") from None


# --- 2. Deterministic parser -------------------------------------------------------------------

HEADINGS = {
    "summary": [
        "presentacion",
        "perfil",
        "perfil profesional",
        "sobre mi",
        "acerca de mi",
        "resumen",
        "resumen profesional",
        "extracto",
        "objetivo",
        "objetivo profesional",
        "summary",
        "profile",
        "about",
        "about me",
        "professional summary",
        "objective",
    ],
    "experience": [
        "experiencia",
        "experiencia profesional",
        "experiencia laboral",
        "carrera",
        "trayectoria",
        "trayectoria profesional",
        "historial laboral",
        "experience",
        "work experience",
        "professional experience",
        "employment",
        "employment history",
        "work history",
    ],
    "education": [
        "educacion",
        "formacion",
        "formacion academica",
        "estudios",
        "grados",
        "titulaciones",
        "education",
        "academic background",
        "studies",
    ],
    "skills": [
        "habilidades",
        "competencias",
        "aptitudes",
        "conocimientos",
        "conocimientos tecnicos",
        "habilidades tecnicas",
        "competencias tecnicas",
        "tecnologias",
        "tecnologias y herramientas",
        "herramientas",
        "stack",
        "skills",
        "technical skills",
        "tools",
        "technologies",
        "informatica",
    ],
    "languages": ["idiomas", "lenguas", "languages"],
    "certifications": [
        "certificados",
        "certificaciones",
        "certificaciones y cursos",
        "cursos",
        "formacion complementaria",
        "licencias y certificaciones",
        "certifications",
        "courses",
        "licenses",
        "licenses & certifications",
    ],
    "projects": ["proyectos", "proyectos personales", "projects", "side projects", "portfolio"],
    "custom": [
        "voluntariado",
        "publicaciones",
        "premios",
        "logros",
        "reconocimientos",
        "intereses",
        "aficiones",
        "volunteering",
        "publications",
        "awards",
        "achievements",
        "interests",
        "hobbies",
    ],
    "contact": [
        "contacto",
        "datos personales",
        "datos de contacto",
        "mis enlaces",
        "enlaces",
        "redes",
        "contact",
        "links",
        "personal details",
    ],
}
HEADING_LOOKUP = {h: kind for kind, names in HEADINGS.items() for h in names}
# Sub-headings that, inside an entry, introduce a list of tools instead of a new section.
INLINE_SKILL_HEADINGS = {
    "tecnologias",
    "tecnologias y herramientas",
    "herramientas",
    "stack",
    "tools",
    "technologies",
    "tech stack",
}

MONTHS = {
    "ene": 1,
    "enero": 1,
    "jan": 1,
    "january": 1,
    "feb": 2,
    "febrero": 2,
    "february": 2,
    "mar": 3,
    "marzo": 3,
    "march": 3,
    "abr": 4,
    "abril": 4,
    "apr": 4,
    "april": 4,
    "may": 5,
    "mayo": 5,
    "jun": 6,
    "junio": 6,
    "june": 6,
    "jul": 7,
    "julio": 7,
    "july": 7,
    "ago": 8,
    "agosto": 8,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "septiembre": 9,
    "setiembre": 9,
    "september": 9,
    "oct": 10,
    "octubre": 10,
    "october": 10,
    "nov": 11,
    "noviembre": 11,
    "november": 11,
    "dic": 12,
    "diciembre": 12,
    "dec": 12,
    "december": 12,
}
_MONTH_NAMES = "|".join(sorted(MONTHS, key=len, reverse=True))
DATE = rf"(?:(?:{_MONTH_NAMES})\.?(?:\s+de)?\s+\d{{4}}|\d{{1,2}}[/.-]\d{{4}}|\d{{4}}[/.-]\d{{1,2}}|\d{{4}})"
PRESENT = r"(?:hoy|actualidad|actual|presente|la actualidad|now|present|current|today)"
RANGE_RE = re.compile(rf"(?P<start>{DATE})\s*(?:[-–—]|a|al|to|hasta)\s*(?P<end>{DATE}|{PRESENT})", re.IGNORECASE)
SINGLE_DATE_RE = re.compile(rf"^(?:{DATE})(?:\s*\(.*\))?$", re.IGNORECASE)
# Every repetition is bounded so the regexes stay linear on hostile text (no catastrophic backtracking).
PHONE_RE = re.compile(r"(?<![\w/])\+?\d[\d\s().-]{7,20}\d(?![\w/])")
URL_RE = re.compile(
    r"(?<![\w.@-])(?:https?://)?(?:www\.)?[\w-]{1,63}(?:\.[\w-]{1,63}){0,4}\."
    r"(?:com|es|io|dev|net|org|me|red|app|eu|info|co|tech|ai|page|site|xyz|cat|gal|eus|pt|fr|de|uk|us)"
    r"\b(?:/[\w./?=&%#-]{0,200})?",
    re.IGNORECASE,
)
EMAIL_FIND_RE = re.compile(r"(?<![\w.+-])[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63}){1,4}")
MAX_TEXT_CHARS = 200_000  # far more than any CV; caps the work done on hostile PDFs
MAX_LINE_CHARS = 2_000
BULLET_RE = re.compile(r"^[•\-–—*·▪◦●►✓]\s*")
ISSUER_RE = re.compile(r"^(?:emitido por|expedido por|entidad|issued by|issuer)\s*:?\s*", re.IGNORECASE)
LEVEL_WORDS = [
    "nativo",
    "nativa",
    "lengua materna",
    "bilingue",
    "bilingüe",
    "avanzado",
    "intermedio",
    "basico",
    "básico",
    "alto",
    "medio",
    "bajo",
    "fluido",
    "profesional",
    "native",
    "bilingual",
    "fluent",
    "advanced",
    "intermediate",
    "upper intermediate",
    "basic",
    "beginner",
    "elementary",
    "proficient",
    "professional working",
    "limited working",
    "full professional",
]
LEVEL_RE = re.compile(r"\b(?:[abc][12]\+?)\b|" + "|".join(re.escape(w) for w in LEVEL_WORDS), re.IGNORECASE)
ROLE_WORDS = re.compile(
    r"\b(desarrollador|desarrolladora|developer|programador|programadora|ingenier[oa]|engineer|analista|analyst|"
    r"consultor|consultora|consultant|t[eé]cnic[oa]|technician|director|directora|jef[ea]|manager|gerente|"
    r"responsable|coordinador|coordinadora|coordinator|lead|l[ií]der|arquitect[oa]|architect|dise[nñ]ador|"
    r"dise[nñ]adora|designer|profesor|profesora|teacher|docente|becari[oa]|intern|trainee|pr[aá]cticas|"
    r"asistente|assistant|auxiliar|administrativ[oa]|comercial|vendedor|vendedora|dependient[ea]|camarer[oa]|"
    r"enfermer[oa]|nurse|m[eé]dic[oa]|abogad[oa]|lawyer|contable|accountant|especialista|specialist|"
    r"cient[ií]fic[oa]|scientist|investigador|investigadora|researcher|full[- ]?stack|backend|frontend|"
    r"devops|sre|qa|tester|scrum master|product owner|cto|ceo|cfo|founder|fundador|fundadora|freelance|"
    r"aut[oó]nom[oa]|operari[oa]|recepcionista|cociner[oa]|conductor|conductora|electricista|mec[aá]nic[oa])\b",
    re.IGNORECASE,
)
INSTITUTION_WORDS = re.compile(
    r"\b(universidad|university|universitat|escuela|school|college|instituto|institute|"
    r"ies|colegio|academia|academy|centro|campus|uned|politecnica|polytechnic)\b",
    re.IGNORECASE,
)


def heading_kind(line: str) -> str | None:
    stripped = line.strip()
    # Wrapped sentence endings ("...diferentes proyectos.") are not headings.
    if not stripped or stripped.endswith((".", ",", ";")) or stripped[0].islower():
        return None
    text = fold(stripped).strip(" :-_|")
    if not text or len(text.split()) > 5 or any(c.isdigit() for c in text):
        return None
    for part in [text, *re.split(r"\s*[/&|]\s*", text)]:
        part = part.strip()
        if part in HEADING_LOOKUP:
            return HEADING_LOOKUP[part]
    return None


def parse_month(text: str, is_end: bool = False) -> tuple[str, bool]:
    """'jun 2020' -> ('2020-06', False); 'hoy' -> ('', True)."""
    text = fold(text).strip(" .")
    if re.fullmatch(PRESENT, text, re.IGNORECASE):
        return "", True
    if m := re.match(rf"({_MONTH_NAMES})\.?(?:\s+de)?\s+(\d{{4}})", text):
        return f"{m.group(2)}-{MONTHS[m.group(1)]:02d}", False
    if m := re.fullmatch(r"(\d{1,2})[/.-](\d{4})", text):
        month = int(m.group(1))
        return (f"{m.group(2)}-{month:02d}", False) if 1 <= month <= 12 else (f"{m.group(2)}-01", False)
    if m := re.fullmatch(r"(\d{4})[/.-](\d{1,2})", text):
        month = int(m.group(2))
        return (f"{m.group(1)}-{month:02d}", False) if 1 <= month <= 12 else (f"{m.group(1)}-01", False)
    if m := re.fullmatch(r"\d{4}", text):
        return f"{text}-{'12' if is_end else '01'}", False
    return "", False


def is_list_line(line: str) -> bool:
    parts = [p for p in re.split(r"\s*[,/|·•;]\s*", line) if p.strip()]
    return len(parts) >= 2 and all(len(p.split()) <= 4 for p in parts) and not line.rstrip().endswith(".")


def list_items(line: str) -> list[str]:
    return [p.strip(" .") for p in re.split(r"\s*[,/|·•;]\s*", line) if p.strip(" .")]


def is_title_like(line: str) -> bool:
    text = line.strip()
    return (
        0 < len(words(text)) <= 9
        and not text.endswith((".", ":", ","))
        and not is_list_line(text)
        and not EMAIL_RE.search(text)
        and not PHONE_RE.search(text)
    )


@dataclass
class Entry:
    header: list[str] = field(default_factory=list)
    start: str = ""
    end: str = ""
    current: bool = False
    extra: list[str] = field(default_factory=list)  # lines on the date line besides the dates (location...)
    body: list[str] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)


@dataclass
class Block:
    kind: str
    title: str
    lines: list[str] = field(default_factory=list)


@dataclass
class ParsedCV:
    top: list[str]
    blocks: list[Block]
    emails: list[str]
    phones: list[str]
    links: list[str]


def parse_lines(content: PdfContent) -> ParsedCV:
    """Split the linearised text into a header (top) and section blocks."""
    top: list[str] = []
    blocks: list[Block] = []
    current: Block | None = None
    inline_skills = False

    for raw in content.lines:
        line = _clean_line(raw)
        if not line:
            continue
        kind = heading_kind(line)
        if (
            kind
            and current
            and current.kind in ("experience", "education", "projects")
            and fold(line).strip(" :") in INLINE_SKILL_HEADINGS
        ):
            inline_skills = True
            current.lines.append("\x00skills")  # marker for the entry parser
            continue
        if kind:
            inline_skills = False
            if current and current.kind == kind and not current.lines:
                continue
            current = Block(kind=kind, title=line.strip(" :"))
            blocks.append(current)
            continue
        if inline_skills and not is_list_line(line):
            inline_skills = False
        target = current.lines if current else top
        # Keep the wide-gap cells of layout lines separated by a tab (dates | duration, language | level).
        cells = _cells(raw)
        target.append("\t".join(cells) if len(cells) > 1 else line)

    # Regexes run line by line (lines are capped): a single call over the whole text would hold the GIL and
    # stall the event loop even from a worker thread.
    text_lines = [line for line in content.lines if line.strip()]
    emails = list(dict.fromkeys(m.rstrip(".") for line in text_lines for m in EMAIL_FIND_RE.findall(line)))
    phones = []
    for m in (m for line in text_lines for m in PHONE_RE.finditer(line)):
        digits = re.sub(r"\D", "", m.group(0))
        if (
            9 <= len(digits) <= 15
            and not RANGE_RE.search(m.group(0))
            and not re.fullmatch(r"\d{4}\s*-\s*\d{4}", m.group(0).strip())
        ):
            phones.append(m.group(0).strip())
    links = []
    for uri in content.links:
        if uri.lower().startswith("mailto:"):
            emails.append(uri[7:].split("?")[0])
        elif uri.lower().startswith("tel:"):
            phones.append(uri[4:])
        elif uri.lower().startswith(("http://", "https://")):
            links.append(uri)
    for text_line, match in ((t, m) for t in text_lines for m in URL_RE.finditer(t)):
        url = match.group(0).rstrip(".,)")
        if "@" in text_line[max(0, match.start() - 1) : match.start()] or re.fullmatch(r"[\w-]+\.(?:js|ts|py)", url):
            continue
        links.append(url if url.startswith("http") else f"https://{url}")
    return ParsedCV(
        top=top,
        blocks=blocks,
        emails=list(dict.fromkeys(emails)),
        phones=list(dict.fromkeys(phones)),
        links=_dedupe_links(links),
    )


def _dedupe_links(links: list[str]) -> list[str]:
    seen, result = set(), []
    for link in links:
        key = fold(re.sub(r"^https?://(www\.)?", "", link)).rstrip("/")
        if key and key not in seen and not any(key in s or s in key for s in seen):
            seen.add(key)
            result.append(link)
    return result[:6]


def split_entries(lines: list[str]) -> tuple[list[str], list[Entry]]:
    """Group the lines of a dated section into entries. Returns (lines before any entry, entries)."""
    anchors = [
        i
        for i, ln in enumerate(lines)
        if RANGE_RE.search(ln.replace("\t", " ")) or SINGLE_DATE_RE.match(ln.split("\t")[0].strip())
    ]
    if not anchors:
        return lines, []
    entries: list[Entry] = []
    consumed_until = 0
    preamble: list[str] = []
    for n, anchor in enumerate(anchors):
        # Header: up to 3 title-like lines right above the date line.
        start = anchor
        while (
            start > consumed_until
            and anchor - start < 3
            and is_title_like(lines[start - 1])
            and lines[start - 1] != "\x00skills"
        ):
            start -= 1
        if n == 0:
            preamble = lines[:start]
        elif entries:
            _fill_body(entries[-1], lines[consumed_until:start])
        entry = Entry(header=[ln.replace("\t", " ") for ln in lines[start:anchor]])
        date_line = lines[anchor].replace("\t", "  ")
        if m := RANGE_RE.search(date_line):
            entry.start, _ = parse_month(m.group("start"))
            entry.end, entry.current = parse_month(m.group("end"), is_end=True)
            rest = (date_line[: m.start()] + " " + date_line[m.end() :]).strip()
        else:
            first = lines[anchor].split("\t")[0]
            entry.start, _ = parse_month(re.sub(r"\(.*\)", "", first))
            rest = ""
        rest = re.sub(r"\([^)]*\)", "", rest).strip(" ,|·-–—")
        if rest:
            if is_title_like(rest):
                entry.header.append(rest)
            else:
                entry.extra.append(rest)
        entries.append(entry)
        consumed_until = anchor + 1
    _fill_body(entries[-1], lines[consumed_until:])
    return preamble, entries


def _fill_body(entry: Entry, lines: list[str]) -> None:
    in_skills = False
    for line in lines:
        if line == "\x00skills":
            in_skills = True
            continue
        flat = line.replace("\t", " ")
        if in_skills and is_list_line(flat) and not URL_RE.search(flat):
            entry.skills += list_items(flat)
            continue
        in_skills = False
        entry.body.append(flat)


def to_bullets(lines: list[str], limit: int = 10) -> list[str]:
    """Join wrapped lines; split into bullets (explicit bullet marks or sentences)."""
    if any(BULLET_RE.match(ln) for ln in lines):
        bullets: list[str] = []
        for line in lines:
            if BULLET_RE.match(line) or not bullets:
                bullets.append(BULLET_RE.sub("", line))
            else:
                bullets[-1] += " " + line
    else:
        paragraph = " ".join(lines)
        bullets = re.split(r"(?<=[.!?])\s+(?=[A-ZÁÉÍÓÚÑ¿¡])", paragraph)
    return [b.strip() for b in bullets if len(words(b)) >= 3][:limit]


def paragraphs(lines: list[str]) -> str:
    """Rebuild paragraphs from wrapped lines: a line ending with a period closes a paragraph."""
    out, current = [], []
    for line in lines:
        line = line.replace("\t", " ").strip()
        # A short capitalised line between paragraphs is a sub-heading: keep it on its own line.
        if not current and len(words(line)) <= 4 and line[:1].isupper() and not line.endswith((".", "!", "?", ",")):
            out.append(line)
            continue
        current.append(line)
        if line.rstrip().endswith((".", "!", "?")):
            out.append(" ".join(current))
            current = []
    if current:
        out.append(" ".join(current))
    return "\n".join(out)


# --- 3. Build the CV (with optional AI help) ----------------------------------------------------


IMPORT_TASKS = {
    "role": ai.Task(
        "Copy the job title (position) from the CV entry header, using its exact words. Company names are not "
        "job titles. If there is no job title, answer NONE.",
        (
            ("Acme Corp\nSenior Data Analyst", "Senior Data Analyst"),
            ("Enfermera de quirófano\nHospital La Paz", "Enfermera de quirófano"),
            ("Mercadona", ai.NONE),
            ("Camarero · Restaurante El Puerto", "Camarero"),
            ("Google\nSoftware Engineer", "Software Engineer"),
            ("Profesora de inglés en Academia Lingua", "Profesora de inglés"),
        ),
    ),
    "degree": ai.Task(
        "Copy the degree or qualification name from the education entry, using its exact words. Schools and "
        "universities are not degrees. If there is none, answer NONE.",
        (
            ("Universidad de Sevilla\nGrado en Derecho", "Grado en Derecho"),
            ("Máster en Marketing Digital\nESIC", "Máster en Marketing Digital"),
            ("IES Ramiro de Maeztu", ai.NONE),
            ("MIT\nBSc Computer Science", "BSc Computer Science"),
        ),
    ),
    "name": ai.Task(
        "Copy the full name of the person from the top of the CV, using its exact words. If there is none, "
        "answer NONE.",
        (
            ("Laura\nMartín Gómez\nDISEÑADORA UX\nlaura@mail.com", "Laura Martín Gómez"),
            ("CURRICULUM VITAE\nJohn Smith\nSales Manager", "John Smith"),
            ("Perfil\nDesarrollador web", ai.NONE),
        ),
    ),
    "headline": ai.Task(
        "Copy the professional headline or job title written at the top of the CV, using its exact words. "
        "If there is none, answer NONE.",
        (
            ("Laura\nMartín Gómez\nDISEÑADORA UX\nlaura@mail.com", "DISEÑADORA UX"),
            ("CURRICULUM VITAE\nJohn Smith\nSales Manager | B2B", "Sales Manager | B2B"),
            ("Pedro Ruiz\npedro@mail.com\n600 000 000", ai.NONE),
        ),
    ),
}
ai.TASKS.update(IMPORT_TASKS)


def _pick_line(answer: str | None, candidates: list[str]) -> str | None:
    """The candidate line the model's answer refers to (grounded), if any."""
    for span in ai.grounded_spans(answer, "\n".join(candidates)):
        key = fold(span)
        for line in candidates:
            if key and (key in fold(line)):
                return line if fold(line) == key else span
    return None


def _smart_case(text: str) -> str:
    """'PYTHON BACKEND DEVELOPER' -> 'Python Backend Developer' (only for all-caps text)."""
    if text.isupper() and len(text) > 3:
        return " ".join(
            w
            if len(w) <= 3
            and w.isalpha()
            and w in {"UX", "UI", "QA", "IT", "HR", "SAP", "AWS", "SEO", "CEO", "CTO", "B2B", "B2C"}
            else w.capitalize()
            for w in text.split()
        )
    return text


def _continues(line: str, previous: str) -> bool:
    """A wrapped continuation of a short top line (same case style, no data)."""
    return (
        bool(line)
        and len(words(line)) <= 3
        and not any(c.isdigit() for c in line)
        and "@" not in line
        and heading_kind(line) is None
        and line.isupper() == previous.isupper()
    )


def _top_candidates(parsed: ParsedCV) -> list[str]:
    """Lines before the first section plus contact blocks (name, headline, location live there)."""
    lines = parsed.top[:15] + [ln for b in parsed.blocks if b.kind == "contact" for ln in b.lines[:10]]
    return [ln.replace("\t", " ") for ln in lines]


@dataclass
class ImportReport:
    sections: dict[str, int] = field(default_factory=dict)
    ai_used: bool = False
    warnings: list[str] = field(default_factory=list)
    photo: tuple[bytes, str] | None = None


def _prepare(parsed: ParsedCV):
    """CPU work before the AI calls: header candidates, dated entries and the extraction jobs."""
    top = _top_candidates(parsed)
    dated: list[tuple[Block, list[str], list[Entry]]] = []
    for block in parsed.blocks:
        if block.kind in ("experience", "education", "certifications", "projects", "custom"):
            preamble, entries = split_entries(block.lines)
            dated.append((block, preamble, entries))
    jobs: list[tuple[str, object, str]] = []  # (task, target, text)
    if top:
        jobs.append(("name", None, "\n".join(top)))
        jobs.append(("headline", None, "\n".join(top)))
    for block, _, entries in dated:
        task = {"experience": "role", "education": "degree"}.get(block.kind)
        for entry in entries:
            if task and len(entry.header) > 1:
                jobs.append((task, entry, "\n".join(entry.header)))
    return top, dated, jobs[:60]


async def build_cv_data(parsed: ParsedCV, lang: str, use_ai: bool) -> tuple[dict, ImportReport]:
    """Rules + AI. CPU-bound steps run in worker threads so the event loop never stalls on big PDFs."""
    report = ImportReport()
    top, dated, jobs = await sync_to_async(_prepare, thread_sensitive=False)(parsed)
    answers: list[str | None] = [None] * len(jobs)
    if use_ai and jobs:
        sem = asyncio.Semaphore(settings.AI_CONCURRENCY)
        try:
            async with asyncio.timeout(settings.AI_TIMEOUT):
                answers = await asyncio.gather(*(ai._extract(sem, task, text) for task, _, text in jobs))
            report.ai_used = any(a is not None for a in answers)
        except TimeoutError:
            report.warnings.append("La IA ha tardado demasiado; se han usado solo reglas.")
    ai_answer = {(task, id(target)): answer for (task, target, _), answer in zip(jobs, answers, strict=True)}
    data = await sync_to_async(_assemble, thread_sensitive=False)(parsed, top, dated, ai_answer, report)
    return data, report


def _assemble(parsed: ParsedCV, top: list[str], dated, ai_answer: dict, report: ImportReport) -> dict:
    # --- Personal data ---
    name = _pick_line(ai_answer.get(("name", id(None))), top)
    if not name:  # heuristic: first line with 2-4 capitalised words and no digits
        name = next(
            (
                ln
                for ln in top
                if 1 <= len(ln.split()) <= 4
                and not any(c.isdigit() for c in ln)
                and "@" not in ln
                and heading_kind(ln) is None
                and not URL_RE.search(ln)
            ),
            "",
        )
    if name and name in top:
        idx = top.index(name)
        if idx + 1 < len(top) and _continues(top[idx + 1], name) and not ROLE_WORDS.search(top[idx + 1]):
            name = f"{name} {top[idx + 1]}"
    headline = _pick_line(ai_answer.get(("headline", id(None))), top)
    if (headline and fold(headline) in fold(name or "")) or (headline and fold(name or "") in fold(headline)):
        headline = None
    if not headline:
        headline = next(
            (ln for ln in top if ROLE_WORDS.search(ln) and fold(ln) not in fold(name or "") and "@" not in ln), ""
        )
    if headline and headline in top:
        idx = top.index(headline)
        if idx + 1 < len(top) and _continues(top[idx + 1], headline):
            headline = f"{headline} {top[idx + 1]}"
    location = next(
        (
            ln
            for ln in top
            if re.fullmatch(r"[A-ZÁÉÍÓÚÑ][\wÁÉÍÓÚÑáéíóúñ .'-]+,\s*[A-ZÁÉÍÓÚÑ][\w .'-]+", ln) and ln != name
        ),
        "",
    )

    personal = {
        "full_name": _smart_case(name or "")[:200],
        "headline": _smart_case(headline or "")[:200],
        "email": parsed.emails[0] if parsed.emails else "",
        "phone": parsed.phones[0] if parsed.phones else "",
        "location": location[:200],
        "links": [{"label": _link_label(u), "url": u} for u in parsed.links],
    }

    # --- Sections ---
    sections: list[dict] = []
    by_kind: dict[str, dict] = {}
    skills: list[str] = []
    dated_map = {id(block): (preamble, entries) for block, preamble, entries in dated}

    def section_for(kind: str, title: str) -> dict:
        if kind not in by_kind:
            # Standard titles are what ATS parsers recognise; only free sections keep the original one.
            section = new_section(kind, title if kind == "custom" and len(title) > 2 else None)
            if section["title"].isupper():
                section["title"] = section["title"][:1] + section["title"][1:].lower()
            if "items" in section:
                section["items"] = []
            sections.append(section)
            by_kind[kind] = section
        return by_kind[kind]

    for block in parsed.blocks:
        kind = block.kind
        if kind == "contact":
            continue
        if kind == "summary":
            text = paragraphs(block.lines)
            if text:
                section = section_for("summary", block.title)
                section["text"] = (section["text"] + "\n" + text).strip()[:5000]
            continue
        if kind == "skills":
            for line in block.lines:
                flat = line.replace("\t", " ")
                if URL_RE.search(flat) or "@" in flat:
                    continue
                if is_list_line(flat):
                    skills += list_items(flat)
                elif (
                    len(words(flat)) <= 4
                    and not flat.isupper()
                    and not flat.endswith(":")
                    and not URL_RE.fullmatch(flat)
                ):
                    skills.append(flat.strip(" .•-"))
            continue
        if kind == "languages":
            section = section_for("languages", block.title)
            section["items"] += _parse_languages(block.lines)
            continue

        preamble, entries = dated_map.get(id(block), (block.lines, []))
        section = section_for(kind, block.title)
        for entry in entries:
            item = empty_item(kind)
            item.update(start=entry.start, end=entry.end if not entry.current else "", current=entry.current)
            header = [h for h in entry.header if h.strip()]
            bullets = to_bullets(entry.body)
            skills += entry.skills
            if kind == "experience":
                role = _choose(header, ai_answer.get(("role", id(entry))), ROLE_WORDS)
                others = [h for h in header if h != role]
                item.update(
                    role=role,
                    organization=" · ".join(others)[:200],
                    bullets="\n".join(bullets),
                    technologies=_technologies(entry),
                )
                if entry.extra:
                    item["location"] = entry.extra[0][:200]
            elif kind == "education":
                institution_first = [h for h in header if INSTITUTION_WORDS.search(h)]
                degree = _choose(
                    [h for h in header if h not in institution_first] or header,
                    ai_answer.get(("degree", id(entry))),
                    None,
                )
                if len(header) == 1 and " - " in header[0]:
                    degree, _, institution = header[0].partition(" - ")
                else:
                    institution = " · ".join(h for h in header if h != degree)
                item.update(
                    degree=degree[:200],
                    institution=institution[:200],
                    bullets="\n".join(bullets),
                    technologies=_technologies(entry),
                )
            elif kind == "certifications":
                issuer = next((ISSUER_RE.sub("", ln) for ln in header + entry.body if ISSUER_RE.match(ln)), "")
                names = [h for h in header if not ISSUER_RE.match(h)]
                item.update(
                    name=(names[0] if names else "")[:200],
                    issuer=(issuer or (names[1] if len(names) > 1 else ""))[:200],
                )
            elif kind == "projects":
                item.update(
                    name=" · ".join(header)[:200],
                    bullets="\n".join(bullets),
                    end=entry.end if not entry.current else "",
                    current=entry.current,
                    technologies=_technologies(entry),
                )
            else:  # custom
                item.update(
                    title=(header[0] if header else "")[:200],
                    subtitle=" · ".join(header[1:])[:200],
                    bullets="\n".join(bullets),
                )
            section["items"].append(item)
        loose = [ln.replace("\t", " ") for ln in preamble if ln != "\x00skills"]
        if not entries and loose:
            # No dates: keep the text so nothing is lost (certifications/projects/custom as one entry per line).
            if kind in ("certifications", "projects", "custom"):
                for line in loose[:20]:
                    item = empty_item(kind)
                    item["name" if kind != "custom" else "title"] = line[:200]
                    section["items"].append(item)
            elif kind == "experience":
                item = empty_item(kind)
                item["bullets"] = "\n".join(to_bullets(loose, limit=15))
                section["items"].append(item)
                report.warnings.append("No se han encontrado fechas en la experiencia; revisa cómo se ha separado.")
            elif kind == "education":
                for line in loose[:10]:
                    item = empty_item(kind)
                    item["degree"] = line[:200]
                    section["items"].append(item)

    if skills:
        unique = list(dict.fromkeys(s for s in skills if 1 < len(s) <= 40 and not URL_RE.fullmatch(s) and "@" not in s))
        # Case-insensitive dedupe keeping the first spelling.
        seen, final = set(), []
        for s in unique:
            if fold(s) not in seen:
                seen.add(fold(s))
                final.append(s)
        section = section_for("skills", "Habilidades")
        item = empty_item("skills")
        item.update(name="", keywords=", ".join(final[:40]))
        section["items"] = [item]

    # Make sure the essential sections exist (empty) so the user sees where to write.
    for kind in ("summary", "experience", "education", "skills", "languages"):
        if kind not in by_kind:
            section = section_for(kind, SECTION_TYPES[kind]["default_title"])
            if "items" in section:
                section["items"] = [empty_item(kind)]
    for section in sections:
        if "items" in section and not section["items"]:
            section["items"] = [empty_item(section["type"])]
        report.sections[section["type"]] = (
            1
            if section.get("text")
            else len(
                [
                    i
                    for i in section.get("items", [])
                    if any(v for k, v in i.items() if k != "id" and isinstance(v, str))
                ]
            )
        )

    order = ["summary", "experience", "education", "skills", "languages", "certifications", "projects", "custom"]
    sections.sort(key=lambda section: order.index(section["type"]))

    if not parsed.blocks:
        report.warnings.append(
            "No se han reconocido secciones; se ha guardado el texto en «Otros» para que lo repartas."
        )
        section = section_for("custom", "Otros")
        item = empty_item("custom")
        item.update(title="Texto importado", bullets="\n".join(ln.replace("\t", " ") for ln in parsed.top)[:5000])
        section["items"] = [item]

    return {
        "personal": personal,
        "sections": sections,
        "target": {"offer": ""},
        "dismissed": [],
        "design": dict(DEFAULT_DESIGN),
    }


def _technologies(entry: Entry) -> str:
    return ", ".join(dict.fromkeys(t for t in entry.skills if 1 < len(t) <= 40))[:600]


FIELD_LIMITS = {"bullets": 5000, "text": 5000, "keywords": 1000, "technologies": 600}


def clamp_to_schema(data: dict) -> dict:
    """Trim imported data to the limits of ``schema.CVData`` (a long PDF must not make the import fail)."""
    personal = data.get("personal", {})
    for key, value in list(personal.items()):
        if isinstance(value, str):
            personal[key] = value[:200]
    personal["links"] = [
        {"label": link.get("label", "")[:200], "url": link.get("url", "")[:200]}
        for link in personal.get("links", [])[:8]
    ]
    data["sections"] = data.get("sections", [])[:20]
    room = 200  # schema.MAX_ITEMS_TOTAL
    for section in data["sections"]:
        section["items"] = section.get("items", [])[: min(50, max(room, 1))]
        room -= len(section["items"])
        section["title"] = section.get("title", "")[:200]
        if "text" in section:
            section["text"] = section["text"][:5000]
        for item in section["items"]:
            for key, value in item.items():
                if isinstance(value, str) and key != "id":
                    item[key] = value[: FIELD_LIMITS.get(key, 200)]
    return data


def _choose(header: list[str], answer: str | None, keyword_re: re.Pattern | None) -> str:
    """Pick the header line for a role/degree: keywords first, then the AI answer, then the first line."""
    if not header:
        return ""
    if len(header) == 1:
        return header[0]
    if keyword_re:
        matches = [h for h in header if keyword_re.search(h)]
        if len(matches) == 1:
            return matches[0]
    picked = _pick_line(answer, header)
    if picked and picked in header:
        return picked
    return header[0]


def _parse_languages(lines: list[str]) -> list[dict]:
    items: list[dict] = []
    pending: dict | None = None
    for line in lines:
        cells = [c for c in re.split(r"\t|\s[-–—:|]\s|\s*\(\s*|\s*\)\s*", line) if c and c.strip()]
        level = next((c.strip() for c in cells if LEVEL_RE.search(c)), "")
        language = next((c.strip() for c in cells if not LEVEL_RE.fullmatch(c.strip()) and c.strip() != level), "")
        if language and LEVEL_RE.search(language) and level:
            language = LEVEL_RE.sub("", language).strip(" ,-")
        if language and not level and len(words(language)) <= 3:
            pending = {"language": language, "level": ""}
            items.append(pending)
        elif level and not language and pending and not pending["level"]:
            pending["level"] = level
        elif language:
            items.append({"language": language, "level": level})
            pending = None
    result = []
    for entry in items[:10]:
        item = empty_item("languages")
        item.update(language=entry["language"][:200], level=_smart_case(entry["level"])[:200])
        result.append(item)
    return result


def _link_label(url: str) -> str:
    host = fold(re.sub(r"^https?://(www\.)?", "", url)).split("/")[0]
    for known, label in (
        ("linkedin", "LinkedIn"),
        ("github", "GitHub"),
        ("gitlab", "GitLab"),
        ("behance", "Behance"),
        ("dribbble", "Dribbble"),
        ("twitter", "Twitter"),
        ("x.com", "X"),
    ):
        if known in host:
            return label
    return host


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
