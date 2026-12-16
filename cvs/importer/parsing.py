"""
Deterministic parser: section headings, dates, entries, lists and the small text helpers they share.
"""

import itertools
import re
from dataclasses import dataclass, field

from ..pdftext import PdfContent, PlacedLogo, clean_line, split_cells
from ..structures import empty_item
from ..textutils import EMAIL_RE, fold, words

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
# LinkedIn "Guardar como PDF" (Spanish and English profiles).
HEADINGS["contact"] += ["contactar", "informacion de contacto", "contact info"]
HEADINGS["skills"] += ["aptitudes principales", "principales aptitudes", "top skills"]
HEADINGS["summary"] += ["extracto", "acerca de", "summary", "about"]
HEADINGS["custom"] += ["honores y premios", "honors-awards", "honors awards", "honores"]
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


def smart_case(text: str) -> str:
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


def strip_page_furniture(content: PdfContent) -> list[str]:
    """Remove page numbers and running headers/footers.

    A running header/footer is a line found at the top or bottom of two or more pages and nowhere else (a
    sub-heading such as "Tecnologías" can also land at a page edge, but it appears in the middle of pages too).
    """
    lines = content.lines
    starts = [*content.page_starts, len(lines)] if content.page_starts else [0, len(lines)]
    edge_counts: dict[str, int] = {}
    total_counts: dict[str, int] = {}
    for begin, end in itertools.pairwise(starts):
        page = [fold(clean_line(ln)) for ln in lines[begin:end] if ln.strip()]
        for key in page:
            total_counts[key] = total_counts.get(key, 0) + 1
        for key in {*page[:3], *page[-3:]}:
            edge_counts[key] = edge_counts.get(key, 0) + 1
    repeated = {key for key, count in edge_counts.items() if count >= 2 and total_counts.get(key) == count}
    # Removed lines become blank, so every line keeps its index (and its page).
    return ["" if PAGE_NUMBER_RE.match(clean_line(ln)) or fold(clean_line(ln)) in repeated else ln for ln in lines]


# Sections usually placed in a side column. When the side column ends before the bottom of the first page,
# a long run of blank lines separates it from the main column, whose first lines (name, headline) belong to
# the header, not to the last side section (LinkedIn PDFs put the name there).
SIDE_KINDS = ("contact", "skills", "languages", "certifications")
COLUMN_GAP = 10  # blank lines


def parse_lines(content: PdfContent) -> ParsedCV:
    """Split the linearised text into a header (top) and section blocks."""
    top: list[str] = []
    blocks: list[Block] = []
    current: Block | None = None
    inline_skills = False
    first_page_end = content.page_starts[1] if len(content.page_starts) > 1 else len(content.lines)
    blank_run = 0

    for index, raw in enumerate(strip_page_furniture(content)):
        line = clean_line(raw)
        if not line:
            blank_run += 1
            continue
        column_break = blank_run >= COLUMN_GAP and index < first_page_end
        blank_run = 0
        kind = heading_kind(line)
        if column_break and not kind and current and current.kind in SIDE_KINDS:
            current = None  # back to the header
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
        cells = split_cells(raw)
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
            links.append(_clean_url(uri))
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


def _clean_url(url: str) -> str:
    """Drop the tracking parameters LinkedIn adds to profile links ('?lipi=...&licu=...')."""
    if re.match(r"^https?://([\w-]+\.)?linkedin\.com/", url, re.IGNORECASE):
        return re.split(r"[?#]", url, maxsplit=1)[0]
    return url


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
            # "Grado en Ingeniería, Ingeniería informática · (2016 - 2020)": a title despite the comma.
            if (
                (DEGREE_WORDS.search(rest) or ROLE_WORDS.search(rest) or INSTITUTION_WORDS.search(rest))
                and not rest.endswith(".")
            ) or is_title_like(rest):
                entry.header.append(rest)
            else:
                entry.extra.append(rest)
        entries.append(entry)
        consumed_until = anchor + 1
    _fill_body(entries[-1], lines[consumed_until:])
    return preamble, entries


LOCATION_RE = re.compile(r"[A-ZÁÉÍÓÚÑ][\w .'-]{1,40}(?:,\s*[A-ZÁÉÍÓÚÑ][\w .'-]{1,40}){1,3}")


def _fill_body(entry: Entry, lines: list[str]) -> None:
    in_skills = False
    for line in lines:
        if line == "\x00skills":
            in_skills = True
            continue
        flat = line.replace("\t", " ")
        # "León, Castilla y León, España" right below the dates is where the job was.
        if (
            not entry.body
            and not entry.extra
            and LOCATION_RE.fullmatch(flat.strip())
            and len(words(flat)) <= 8
            and not ROLE_WORDS.search(flat)
            and not INSTITUTION_WORDS.search(flat)
        ):
            entry.extra.append(flat.strip())
            continue
        if in_skills and is_list_line(flat) and not URL_RE.search(flat):
            entry.skills += list_items(flat)
            continue
        in_skills = False
        entry.body.append(flat)


def join_wrapped(lines: list[str]) -> list[str]:
    """One item per line, joining the lines that only continue the previous one: 'Curso de Bases de
    Datos' + 'en AWS', or 'Ciberseguridad: Criptografía,' + 'Protección de datos'."""
    joined: list[str] = []
    for line in lines:
        text = line.strip()
        if joined and (text[:1].islower() or joined[-1].endswith((",", ":", "-", "&", "/"))):
            joined[-1] = f"{joined[-1]} {text}"
        elif text:
            joined.append(text)
    return joined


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


def labeled_list(text: str) -> list[str]:
    return [p.strip(" .") for p in re.split(r"[,;/|]", text or "") if 1 < len(p.strip(" .")) <= 40]


def named_dates(text: str) -> list[tuple[int, str]]:
    pattern = rf"(?:{_MONTH_NAMES})\.?(?:\s+de)?\s+\d{{4}}"
    return [(m.start(), parse_month(m.group(0))[0]) for m in re.finditer(pattern, fold(text))]


DEGREE_WORDS = re.compile(
    r"\b(grado|licenciatura|licenciad[oa]|diplomatura|diplomad[oa]|ingenier[ií]a|m[aá]ster|master|doctorado|"
    r"bachillerato|ciclo formativo|ciclo de grado|t[eé]cnico superior|fp|formaci[oó]n profesional|eso|"
    r"graduad[oa]|bachelor|bsc|ba|msc|mba|phd|degree)\b",
    re.IGNORECASE,
)


def skills_from_paragraphs(lines: list[str]) -> list[str]:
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


def parse_languages(lines: list[str]) -> list[dict]:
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
        item.update(language=entry["language"][:200], level=smart_case(entry["level"])[:200])
        result.append(item)
    return result


def link_label(url: str) -> str:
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
