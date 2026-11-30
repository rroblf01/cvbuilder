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
import itertools
import logging
import multiprocessing
import re
from dataclasses import dataclass, field

from asgiref.sync import sync_to_async
from django.conf import settings

from . import ai, labeled
from .pdftext import (  # noqa: F401  (re-exported: the import pipeline and the tests use them from here)
    GAP_RE,
    MAX_LINE_CHARS,
    MAX_PAGES,
    MAX_TEXT_CHARS,
    ImportError_,
    PdfContent,
    PlacedLogo,
    _cells,
    _clean_line,
    extract_pdf,
    linearize_page,
)
from .structures import DEFAULT_DESIGN, SECTION_TYPES, empty_item, new_section
from .textutils import EMAIL_RE, fold, words

logger = logging.getLogger(__name__)

# PDF parsing runs in separate processes: pypdf holds the GIL during long operations, so a thread would
# still stall the event loop, and a stuck parse can only be stopped by killing its process.
# Each import gets its own short-lived process, which exits when the PDF is done: no worker stays idle
# holding memory. The forkserver does not preload the server's __main__ (Daphne and Twisted), so the
# processes kept between imports are only Python's small multiprocessing helpers.
PDF_WORKERS = 2  # PDFs parsed at the same time
PDF_TIMEOUT = 30
_mp_context = multiprocessing.get_context("forkserver")
_mp_context.set_forkserver_preload([])
_pdf_slots: dict[int, asyncio.Semaphore] = {}


def _stop(executor: concurrent.futures.ProcessPoolExecutor, kill: bool) -> None:
    if kill:  # a hostile PDF is still being parsed
        for process in list(getattr(executor, "_processes", {}).values()):
            process.kill()
    executor.shutdown(wait=False, cancel_futures=True)


async def aextract_pdf(data: bytes) -> PdfContent:
    """Parse the PDF in a dedicated worker process with a hard time limit."""
    loop = asyncio.get_running_loop()
    slots = _pdf_slots.setdefault(id(loop), asyncio.Semaphore(PDF_WORKERS))
    async with slots:
        executor = concurrent.futures.ProcessPoolExecutor(max_workers=1, mp_context=_mp_context)
        killed = False
        try:
            # ``extract_pdf`` lives in the lightweight ``pdftext`` module: the worker only imports pypdf.
            future = loop.run_in_executor(executor, extract_pdf, data)
            async with asyncio.timeout(PDF_TIMEOUT):
                return await future
        except TimeoutError:
            killed = True
            raise ImportError_("El PDF es demasiado complejo para importarlo.") from None
        except concurrent.futures.process.BrokenProcessPool:
            raise ImportError_("No se ha podido leer el PDF. ¿Está dañado?") from None
        finally:
            _stop(executor, kill=killed)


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
    "ignore": ["fecha", "firma", "lugar y fecha", "fecha y firma", "date", "signature"],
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
HEADINGS["skills"] += [
    "conocimientos informaticos",
    "conocimientos de informatica",
    "ofimatica",
    "informatica y ofimatica",
    "computer skills",
    "it skills",
    "digital skills",
]
HEADINGS["languages"] += ["conocimientos de idiomas", "idiomas extranjeros", "language skills"]
HEADINGS["custom"] += [
    "otros datos de interes",
    "otros datos",
    "datos de interes",
    "otra informacion",
    "informacion adicional",
    "additional information",
    "other information",
]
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
    logos: list[PlacedLogo] = field(default_factory=list)


PAGE_NUMBER_RE = re.compile(
    # "Pag. 1 de 2", "Página 3", "Page 2 of 4", "1/2" (small numbers only: "03/2013" is a date, not a page)
    r"^(?:p[aá]g(?:ina)?\.?|page)\s*\d{1,3}(?:\s*(?:de|of|/)\s*\d{1,3})?$|^\d{1,3}\s*/\s*\d{1,3}$",
    re.IGNORECASE,
)


def _strip_page_furniture(content: PdfContent) -> list[str]:
    """Remove page numbers and running headers/footers.

    A running header/footer is a line found at the top or bottom of two or more pages and nowhere else (a
    sub-heading such as "Tecnologías" can also land at a page edge, but it appears in the middle of pages too).
    """
    lines = content.lines
    starts = [*content.page_starts, len(lines)] if content.page_starts else [0, len(lines)]
    edge_counts: dict[str, int] = {}
    total_counts: dict[str, int] = {}
    for begin, end in itertools.pairwise(starts):
        page = [fold(_clean_line(ln)) for ln in lines[begin:end] if ln.strip()]
        for key in page:
            total_counts[key] = total_counts.get(key, 0) + 1
        for key in {*page[:3], *page[-3:]}:
            edge_counts[key] = edge_counts.get(key, 0) + 1
    repeated = {key for key, count in edge_counts.items() if count >= 2 and total_counts.get(key) == count}
    return [ln for ln in lines if not PAGE_NUMBER_RE.match(_clean_line(ln)) and fold(_clean_line(ln)) not in repeated]


def parse_lines(content: PdfContent) -> ParsedCV:
    """Split the linearised text into a header (top) and section blocks."""
    top: list[str] = []
    blocks: list[Block] = []
    current: Block | None = None
    inline_skills = False

    for raw in _strip_page_furniture(content):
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
        logos=list(content.logos),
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
IMPORT_TASKS["employer"] = ai.Task(
    "Copy the name of the company or organization where the person worked, from this CV entry, using its exact "
    "words. If there is no company name, answer NONE.",
    (
        ("Puesto: Administrativo\nEmpresa: Gestoría López\nFunciones: nóminas", "Gestoría López"),
        ("Camarero en Restaurante El Puerto, 2019-2020", "Restaurante El Puerto"),
        ("Software Engineer at Globex Corp (2020 - 2022)", "Globex Corp"),
        ("Atención al cliente y reposición", ai.NONE),
    ),
)
IMPORT_TASKS["school"] = ai.Task(
    "Copy the name of the school, university or institute from this education entry, using its exact words. "
    "If there is none, answer NONE.",
    (
        ("Grado en Derecho, Universidad de Sevilla, 2015-2019", "Universidad de Sevilla"),
        ("Estudios: Ciclo Formativo de Gestión\nCentro: IES Ramiro de Maeztu", "IES Ramiro de Maeztu"),
        ("Máster en Marketing Digital", ai.NONE),
    ),
)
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
    logos: dict[str, tuple[bytes, str]] = field(default_factory=dict)  # item id -> (image, content type)


LABELED_KINDS = ("experience", "education", "certifications", "projects", "languages")


@dataclass
class Prepared:
    top: list[str]
    dated: list
    labeled: dict  # id(block) -> (records, preamble)
    personal: dict  # field -> value, from "Label: value" personal data
    jobs: list
    # Unknown format (no experience/education heading): (lines before the first date, entries split at dates).
    fallback: tuple[list[str], list[Entry]] | None = None
    sources: dict = field(default_factory=dict)  # item id -> source text (for the checks after assembling)
    asked: set = field(default_factory=set)  # (task, text) already sent to the model


def _prepare(parsed: ParsedCV) -> Prepared:
    """CPU work before the AI calls: header candidates, dated or labeled entries and the extraction jobs."""
    top = _top_candidates(parsed)
    fallback = _fallback_entries(parsed)
    if fallback:
        # The jobs start at the first date: only what comes before can hold the name and the headline.
        top = [ln.replace("\t", " ") for ln in fallback[0][:15]]
    dated: list[tuple[Block, list[str], list[Entry]]] = []
    labeled_blocks: dict[int, tuple[list[labeled.Record], list[str]]] = {}
    for block in parsed.blocks:
        if block.kind in LABELED_KINDS and labeled.looks_labeled(block.lines, block.kind):
            labeled_blocks[id(block)] = labeled.parse_records(block.lines, block.kind)
        elif block.kind in ("experience", "education", "certifications", "projects", "custom"):
            preamble, entries = split_entries(block.lines)
            dated.append((block, preamble, entries))

    personal: dict[str, str] = {}
    personal_lines = parsed.top + [ln for b in parsed.blocks if b.kind == "contact" for ln in b.lines]
    for record in labeled.parse_records(personal_lines, "personal")[0]:
        for name in ("full_name", "email", "phone", "location", "address", "link"):
            if record.get(name) and name not in personal:
                personal[name] = record.get(name)

    jobs: list[tuple[str, object, str]] = []  # (task, target, text)
    if top and "full_name" not in personal:
        jobs.append(("name", None, "\n".join(top)))
    if top:
        jobs.append(("headline", None, "\n".join(top)))
    for block, _, entries in dated:
        task = {"experience": "role", "education": "degree"}.get(block.kind)
        for entry in entries:
            if task and len(entry.header) > 1:
                jobs.append((task, entry, "\n".join(entry.header)))
    # Several small requests per labeled entry, only for the fields the labels did not give.
    for block in parsed.blocks:
        records = labeled_blocks.get(id(block), ([], []))[0]
        for record in records:
            text = _record_text(record)
            if block.kind == "experience":
                if not record.get("role"):
                    jobs.append(("role", record, text))
                if not record.get("organization"):
                    jobs.append(("employer", record, text))
            elif block.kind == "education":
                if not record.get("degree") and not record.get("title"):
                    jobs.append(("degree", record, text))
                if not record.get("institution"):
                    jobs.append(("school", record, text))
    # Unknown format: ask what each dated chunk is (a job or studies) with one small question per field.
    for entry in fallback[1] if fallback else []:
        text = _entry_text(entry)
        jobs += [(task, entry, text) for task in ("employer", "role", "school", "degree")]
    jobs = jobs[:60]
    return Prepared(
        top=top,
        dated=dated,
        labeled=labeled_blocks,
        personal=personal,
        jobs=jobs,
        fallback=fallback,
        asked={(task, text) for task, _, text in jobs},
    )


def _fallback_entries(parsed: ParsedCV) -> tuple[list[str], list[Entry]] | None:
    """Plan B for formats without recognisable headings: split the loose text at the lines with dates."""
    if any(b.kind in ("experience", "education") for b in parsed.blocks):
        return None
    preamble, entries = split_entries(parsed.top)
    for entry in entries:
        # "2019 - 2023" on its own line followed by "Camarera en Restaurante El Puerto": the title comes after.
        first = entry.body[0].strip() if entry.body else ""
        if (
            not entry.header
            and 0 < len(words(first)) <= 12
            and not first.endswith((".", ":"))
            and not EMAIL_FIND_RE.search(first)
            and not PHONE_RE.search(first)
        ):
            entry.header.append(entry.body.pop(0))
    entries = [e for e in entries if e.header][:12]
    return (preamble, entries) if entries else None


def _entry_text(entry: Entry) -> str:
    """What the model reads for one dated entry: its title lines and the start of its description."""
    return "\n".join(entry.header + entry.extra + entry.body[:3])[:600]


def _record_text(record: labeled.Record) -> str:
    return "\n".join(" ".join(values) for values in record.fields.values() if values)[:800]


async def build_cv_data(parsed: ParsedCV, lang: str, use_ai: bool) -> tuple[dict, ImportReport]:
    """Rules + AI. CPU-bound steps run in worker threads so the event loop never stalls on big PDFs."""
    report = ImportReport()
    prepared = await sync_to_async(_prepare, thread_sensitive=False)(parsed)
    # One time budget for both rounds of questions.
    deadline = asyncio.get_running_loop().time() + settings.AI_TIMEOUT
    sem = asyncio.Semaphore(settings.AI_CONCURRENCY)

    async def ask(jobs: list) -> list[str | None]:
        if not (use_ai and jobs):
            return [None] * len(jobs)
        try:
            async with asyncio.timeout_at(deadline):
                answers = await asyncio.gather(*(ai._extract(sem, task, text) for task, _, text in jobs))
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
    data = await sync_to_async(_assemble, thread_sensitive=False)(parsed, prepared, ai_answer, report)
    # Round 2: check that what was imported makes sense and ask again, entry by entry, for what is missing.
    repairs = await sync_to_async(_audit, thread_sensitive=False)(data, prepared)
    answers = await ask(repairs)
    await sync_to_async(_apply_repairs, thread_sensitive=False)(data, repairs, answers, report)
    return data, report


def _assemble(parsed: ParsedCV, prepared: Prepared, ai_answer: dict, report: ImportReport) -> dict:
    top, dated = prepared.top, prepared.dated
    # --- Personal data ---
    name = prepared.personal.get("full_name") or _pick_line(ai_answer.get(("name", id(None))), top)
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

    labeled_location = prepared.personal.get("location", "")
    labeled_location = re.sub(r"^\d{4,5}\s*[-–—,]?\s*", "", labeled_location)  # "10900 Arroyo de la Luz" -> city
    personal = {
        "full_name": _smart_case(name or "")[:200],
        "headline": _smart_case(headline or "")[:200],
        "email": prepared.personal.get("email") or (parsed.emails[0] if parsed.emails else ""),
        "phone": prepared.personal.get("phone") or (parsed.phones[0] if parsed.phones else ""),
        "location": (labeled_location or location)[:200],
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
        if kind in ("contact", "ignore"):
            continue
        if id(block) in prepared.labeled:
            records, _ = prepared.labeled[id(block)]
            section = section_for(kind, block.title)
            for record in records:
                item = _item_from_record(kind, record, ai_answer)
                if item is not None:
                    prepared.sources[item["id"]] = _record_text(record)
                    if kind != "languages":
                        _attach_logo(
                            item,
                            [record.get("organization"), record.get("institution"), record.get("name")],
                            parsed,
                            report,
                        )
                    section["items"].append(item)
                    skills += labeled_list(record.get("technologies"))
            continue
        if kind == "summary":
            text = paragraphs(block.lines)
            if text:
                section = section_for("summary", block.title)
                section["text"] = (section["text"] + "\n" + text).strip()[:5000]
            continue
        if kind == "skills":
            skills += _skills_from_paragraphs(block.lines)
            for line in block.lines:
                flat = line.replace("\t", " ")
                if re.match(r"^\s*(nivel|level)\b", fold(flat)):  # "Nivel: alto" is not a skill
                    continue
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
            _attach_logo(item, entry.header, parsed, report)
            prepared.sources[item["id"]] = _entry_text(entry)
            section["items"].append(item)
        loose = [ln.replace("\t", " ") for ln in preamble if ln != "\x00skills"]
        if not entries and loose:
            # No dates: keep the text so nothing is lost (certifications/projects/custom as one entry per line).
            if kind == "custom":
                item = empty_item(kind)
                item["bullets"] = "\n".join(to_bullets(loose, limit=15) or loose[:15])
                section["items"].append(item)
            elif kind in ("certifications", "projects"):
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

    fallback_items = 0
    if prepared.fallback:
        for entry in prepared.fallback[1]:
            built = _item_from_loose_entry(entry, ai_answer)
            if built is None:
                continue
            kind, item = built
            skills += entry.skills
            _attach_logo(item, entry.header, parsed, report)
            prepared.sources[item["id"]] = _entry_text(entry)
            section_for(kind, "")["items"].append(item)
            fallback_items += 1
        if fallback_items:
            report.warnings.append(
                "El CV no tiene secciones reconocibles: se ha repartido por fechas. Revisa experiencia y formación."
            )
            # Paragraphs before the first date are the profile; the rest (name, contact) is already used.
            used = {fold(v) for v in (name, headline, location) if v}
            prose = [
                ln.replace("\t", " ")
                for ln in prepared.fallback[0]
                if fold(ln.replace("\t", " ")) not in used
                and not EMAIL_RE.search(ln)
                and not PHONE_RE.search(ln)
                and not URL_RE.search(ln)
                and ln != "\x00skills"
            ]
            text = paragraphs([ln for ln in prose if len(words(ln)) >= 4])
            if text and "summary" not in by_kind:
                section_for("summary", "")["text"] = text[:5000]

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

    if not parsed.blocks and not fallback_items:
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


def labeled_list(text: str) -> list[str]:
    return [p.strip(" .") for p in re.split(r"[,;/|]", text or "") if 1 < len(p.strip(" .")) <= 40]


def _named_dates(text: str) -> list[tuple[int, str]]:
    pattern = rf"(?:{_MONTH_NAMES})\.?(?:\s+de)?\s+\d{{4}}"
    return [(m.start(), parse_month(m.group(0))[0]) for m in re.finditer(pattern, fold(text))]


def _pick_answer(answer: str | None, text: str, exclude: tuple[str, ...] = (), reject: re.Pattern | None = None) -> str:
    """The model's answer if it is in the text, is not the value of another field of the same entry (the small
    model sometimes copies the job title as the company, or vice versa) and does not match ``reject``."""
    for span in ai.grounded_spans(answer, text):
        key = fold(span).strip()
        # Reject the answer when it *is* (or contains) another field's whole value. Being part of it is fine:
        # the company in "Camarero en Bar Pepe" is "Bar Pepe".
        if any(value and fold(value).strip() in key for value in exclude):
            continue
        if reject is not None and reject.search(span):
            continue
        return span
    return ""


def _item_from_record(kind: str, record: labeled.Record, ai_answer: dict) -> dict | None:
    """A CV item built from a "Label: value" record (AI answers fill the fields the labels did not give)."""
    item = empty_item(kind)
    start, end, current = labeled.parse_dates(record.get("dates"), _named_dates)
    text = _record_text(record)
    extra = record.fields.get("extra", [])
    if kind == "experience":
        bullets = to_bullets(record.fields.get("bullets", []) + extra) or record.fields.get("bullets", [])
        if record.get("sector"):
            bullets.append(f"Sector: {record.get('sector')}")
        organization = record.get("organization") or _pick_answer(
            ai_answer.get(("employer", id(record))), text, exclude=(record.get("role"),), reject=ROLE_WORDS
        )
        role = record.get("role") or _pick_answer(
            ai_answer.get(("role", id(record))), text, exclude=(organization, record.get("sector"))
        )
        item.update(
            role=role,
            organization=organization,
            location=record.get("location"),
            bullets="\n".join(bullets),
        )
    elif kind == "education":
        institution = record.get("institution") or _pick_answer(
            ai_answer.get(("school", id(record))), text, exclude=(record.get("degree"), record.get("title"))
        )
        degree = (
            record.get("degree")
            or record.get("title")
            or _pick_answer(ai_answer.get(("degree", id(record))), text, exclude=(institution,))
        )
        details = [f"Título: {record.get('title')}"] if record.get("degree") and record.get("title") else []
        details += record.fields.get("detail", []) + extra
        item.update(
            degree=degree,
            institution=institution,
            location=record.get("location"),
            bullets="\n".join(details),
        )
    elif kind == "certifications":
        name = record.get("name")
        if record.get("hours"):
            hours = record.get("hours")
            name = f"{name} ({hours} h)" if hours.isdigit() else f"{name} ({hours})"
        item.update(name=name, issuer=record.get("issuer") or " ".join(extra))
    elif kind == "projects":
        item.update(
            name=record.get("name"),
            bullets="\n".join(to_bullets(record.fields.get("bullets", []))),
            url=record.get("url"),
            technologies=", ".join(labeled_list(record.get("technologies"))),
        )
    elif kind == "languages":
        level = record.get("level")
        if record.get("certificate"):
            level = f"{level} · {record.get('certificate')}" if level else record.get("certificate")
        item.update(language=record.get("language"), level=level)
        return item if item["language"] else None
    if kind in ("experience", "education", "certifications", "projects"):
        item.update(start=start, end="" if current else end, current=current)
    return item if any(v for k, v in item.items() if k != "id" and isinstance(v, str)) else None


DEGREE_WORDS = re.compile(
    r"\b(grado|licenciatura|licenciad[oa]|diplomatura|diplomad[oa]|ingenier[ií]a|m[aá]ster|master|doctorado|"
    r"bachillerato|ciclo formativo|ciclo de grado|t[eé]cnico superior|fp|formaci[oó]n profesional|eso|"
    r"graduad[oa]|bachelor|bsc|ba|msc|mba|phd|degree)\b",
    re.IGNORECASE,
)


def _strip_part(whole: str, part: str) -> str:
    """'Camarera en Restaurante El Puerto, Málaga' minus 'Restaurante El Puerto' -> 'Camarera'."""
    if not part or fold(part) == fold(whole):
        return whole
    m = re.search(re.escape(part), whole, re.IGNORECASE)
    if not m:
        return whole
    head = whole[: m.start()]
    connector = r"\s*(?:\b(?:en|at|in|para|for|de|del)\b|[-–—,·|@(])\s*$"
    head = re.sub(connector, "", head).strip(" ,·-–—|")
    return head if len(words(head)) >= 1 else whole


def _item_from_loose_entry(entry: Entry, ai_answer: dict) -> tuple[str, dict] | None:
    """Plan B: decide whether a dated chunk of an unknown format is a job or studies, and fill its fields.

    The rules (keywords in the title line) weigh more than the model, which only copies spans that are
    checked against the text."""
    text = _entry_text(entry)
    title = " · ".join(entry.header)

    def answer(task: str, exclude: tuple[str, ...] = (), reject: re.Pattern | None = None) -> str:
        return _pick_answer(ai_answer.get((task, id(entry))), text, exclude=exclude, reject=reject)

    school = answer("school", reject=ROLE_WORDS)
    degree = answer("degree", exclude=(school,), reject=ROLE_WORDS)
    employer = answer("employer", exclude=(degree,), reject=ROLE_WORDS)
    role = answer("role", exclude=(employer, school))
    edu = 2 * bool(INSTITUTION_WORDS.search(title) or DEGREE_WORDS.search(title)) + bool(school or degree)
    job = 2 * bool(ROLE_WORDS.search(title)) + bool(employer or role)
    if not edu and not job:
        return None
    kind = "education" if edu > job else "experience"
    item = empty_item(kind)
    item.update(start=entry.start, end="" if entry.current else entry.end, current=entry.current)
    bullets = "\n".join(to_bullets(entry.body))
    if kind == "experience":
        role = role or entry.header[0]
        employer = employer if employer and fold(employer) != fold(role) else ""
        item.update(
            role=_strip_part(role, employer)[:200],
            organization=employer[:200],
            bullets=bullets,
            technologies=_technologies(entry),
        )
        if entry.extra:
            item["location"] = entry.extra[0][:200]
    else:
        if not (degree or school):  # rules only: "Grado en Turismo, Universidad de Málaga"
            parts = [p.strip() for p in re.split(r",|\s[-–—|·]\s", title) if p.strip()]
            school = next((p for p in parts if INSTITUTION_WORDS.search(p)), "")
            degree = next((p for p in parts if p != school), "")
        degree = degree or title
        item.update(
            degree=_strip_part(degree, school)[:200],
            institution=school[:200],
            bullets=bullets,
            technologies=_technologies(entry),
        )
    return kind, item


# --- 4. Checks after assembling: does what was imported make sense? ---------------------------------

LABEL_PREFIX_RE = re.compile(r"^[^:/]{2,30}:\s*\S")
DMY_RE = re.compile(r"\b\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}\b")
# field -> extraction task, per section
REPAIR_FIELDS = {
    "experience": (("organization", "employer"), ("role", "role")),
    "education": (("institution", "school"), ("degree", "degree")),
}


def _suspicious(value: str) -> bool:
    """A field value that is clearly not a job title / company / degree / school."""
    n = len(words(value))
    return bool(
        n > 14
        or (value.rstrip().endswith(".") and n > 6)
        or LABEL_PREFIX_RE.match(value)
        or RANGE_RE.search(value)
        or DMY_RE.search(value)
        or "@" in value
        or URL_RE.search(value)
    )


def _audit(data: dict, prepared: Prepared) -> list[tuple[str, dict, str]]:
    """Clean up fields that make no sense and list the small questions that could fill the empty ones.

    A suspicious value never gets lost: sentences go to the description, the rest is dropped only when it
    is a date or a "Label: value" left-over that the dates/labels already cover."""
    jobs: list[tuple[str, dict, str]] = []
    for section in data["sections"]:
        fields = REPAIR_FIELDS.get(section["type"])
        if not fields:
            continue
        for item in section.get("items", []):
            moved = []
            for name, _ in fields:
                value = item.get(name, "")
                if value and _suspicious(value):
                    if len(words(value)) > 6 and not RANGE_RE.search(value):
                        moved.append(value)
                    item[name] = ""
            (first, _), (second, _) = fields
            if item.get(first) and fold(item[first]) == fold(item.get(second, "")):
                item[first] = ""  # the same text as company and job title: it is the title
            if moved:
                item["bullets"] = "\n".join([*moved, item["bullets"]] if item.get("bullets") else moved)
            text = prepared.sources.get(item.get("id"))
            if not text or not any(v for k, v in item.items() if k != "id" and isinstance(v, str)):
                continue
            for name, task in fields:
                if not item.get(name) and (task, text) not in prepared.asked:
                    prepared.asked.add((task, text))
                    jobs.append((task, item, text))
    return jobs[:40]


def _apply_repairs(data: dict, repairs: list, answers: list, report: ImportReport) -> None:
    """Fill the empty fields with the grounded answers of round 2, then warn about what is still missing."""
    found = {(task, id(item)): answer for (task, item, _), answer in zip(repairs, answers, strict=True)}
    sources = {id(item): text for _, item, text in repairs}
    for section in data["sections"]:
        fields = REPAIR_FIELDS.get(section["type"])
        if not fields:
            continue
        (org_field, org_task), (title_field, title_task) = fields
        for item in section.get("items", []):
            text = sources.get(id(item))
            if not text:
                continue
            if not item.get(org_field):
                org = _pick_answer(
                    found.get((org_task, id(item))), text, exclude=(item.get(title_field, ""),), reject=ROLE_WORDS
                )
                # "Camarera en Restaurante El Puerto" was taken as the title: split it.
                if org and fold(org) != fold(item.get(title_field, "")):
                    item[org_field] = org[:200]
                    item[title_field] = _strip_part(item.get(title_field, ""), org)
            if not item.get(title_field):
                item[title_field] = _pick_answer(
                    found.get((title_task, id(item))), text, exclude=(item.get(org_field, ""),)
                )[:200]
    missing = []
    for section in data["sections"]:
        fields = REPAIR_FIELDS.get(section["type"])
        if not fields:
            continue
        for item in section.get("items", []):
            has_content = any(v for k, v in item.items() if k != "id" and isinstance(v, str))
            if has_content and any(not item.get(name) for name, _ in fields):
                missing.append(section["title"])
    if missing:
        counts = {title: missing.count(title) for title in missing}
        detail = ", ".join(f"{n} en «{title}»" for title, n in counts.items())
        report.warnings.append(f"Hay entradas con algún dato sin rellenar ({detail}); revísalas.")


def _skills_from_paragraphs(lines: list[str]) -> list[str]:
    """Skills written as prose: 'Conocimientos de aplicaciones ofimáticas (procesadores de textos, hojas...)'."""
    found: list[str] = []
    text = " ".join(ln.replace("\t", " ") for ln in lines)
    for match in re.finditer(r"([^().:;]{3,80})\(([^()]{3,300})\)", text):
        head = re.sub(
            r"^(?:conocimientos?|manejo|dominio|uso)\s+(?:de|del|en)\s+",
            "",
            match.group(1).strip(),
            flags=re.IGNORECASE,
        )
        if 1 <= len(head.split()) <= 5:
            found.append(head[:1].upper() + head[1:])
        found += [p.strip(" .") for p in re.split(r",|\by\b", match.group(2)) if 1 < len(p.strip(" .")) <= 40]
    return found


def _attach_logo(item: dict, header: list[str], parsed: ParsedCV, report: ImportReport) -> None:
    """Give the entry the logo drawn next to its company / school name (each logo is used once)."""
    names = [fold(line).strip() for line in header if line and len(line.strip()) >= 2]
    names = [n for n in names if n]
    for logo in parsed.logos:
        beside = fold(logo.near_text).strip()
        if any(beside == name or beside.startswith(name) or name.startswith(beside) for name in names if beside):
            report.logos[item["id"]] = (logo.image, logo.content_type)
            parsed.logos.remove(logo)
            return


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
