"""
Job offer analysis shared by the cover letter and the "tailor CV" features.

The job title and the company are found with deterministic patterns first
("buscamos <puesto>", "En <empresa> buscamos", "<empresa> is looking for
<title>"), which are very reliable in real offers, and with the small model as
a fallback. Model answers must appear verbatim (contiguous) in the offer and
are cleaned and cross-checked (a company must not look like a job title).
"""

import asyncio
import re
from dataclasses import dataclass, field

from django.conf import settings

from . import ai, keywords
from .importer import ROLE_WORDS
from .textutils import cv_plain_text, fold, words

ai.TASKS["job_title"] = ai.Task(
    "Copy the job title being offered in the job offer, using its exact words. If there is none, answer NONE.",
    (
        (
            "Buscamos Desarrollador/a Backend Python para unirse a nuestro equipo en Madrid.",
            "Desarrollador/a Backend Python",
        ),
        ("En Acme estamos buscando un Product Manager con experiencia en SaaS.", "Product Manager"),
        ("We are hiring a Senior Data Engineer to build our data pipelines.", "Senior Data Engineer"),
        ("Somos una empresa líder en logística con más de 20 años de historia.", ai.NONE),
    ),
)
ai.TASKS["company"] = ai.Task(
    "Copy the name of the hiring company from the job offer, using its exact words. If the company is not named, "
    "answer NONE.",
    (
        ("En Acme Tech buscamos un/a diseñador/a UX para nuestro equipo.", "Acme Tech"),
        ("Importante empresa del sector logístico busca administrativo/a.", ai.NONE),
        ("Join Globex as a Backend Engineer and help us scale.", "Globex"),
        ("Mercadona incorpora cajeros/as reponedores/as en Valencia.", "Mercadona"),
    ),
)

HIRING_VERBS = (
    r"buscamos|busca|estamos buscando|selecciona|seleccionamos|incorpora|incorporamos|contrata|"
    r"contratamos|precisa|precisamos|necesita|necesitamos|is looking for|are looking for|is hiring|"
    r"are hiring|we're hiring|hiring"
)
TITLE_RE = re.compile(
    rf"\b(?:{HIRING_VERBS})\s+(?:a\s+|an\s+|un/a\s+|una?\s+|uno/a\s+|un\(a\)\s+)?"
    r"(?P<title>[^\n.,;:()!?¡¿]{3,70}?)(?=\s+(?:para|con|que|en|to|with|in|at|who|and|y|de\s+\d)\b|[\n.,;:()!?]|$)",
    re.IGNORECASE,
)
COMPANY_PATTERNS = [
    re.compile(rf"^\s*(?:[Ee]n|[Aa]t)\s+(?P<company>[A-ZÁÉÍÓÚÑ][\w&.'’\- ]{{1,40}}?)\s*,?\s+(?:{HIRING_VERBS})\b"),
    re.compile(rf"^\s*(?P<company>[A-ZÁÉÍÓÚÑ][\w&.'’\-]+(?:\s+[A-ZÁÉÍÓÚÑ][\w&.'’\-]+){{0,3}})\s+(?:{HIRING_VERBS})\b"),
    re.compile(r"\bjoin\s+(?P<company>[A-Z][\w&.'’\-]+(?:\s+[A-Z][\w&.'’\-]+){0,3})\b"),
    re.compile(r"\b(?:[Aa]bout|[Ss]obre)\s+(?P<company>[A-Z][\w&.'’\-]+(?:\s+[A-Z][\w&.'’\-]+){0,3})\s*[:.,]"),
    re.compile(r"\bsomos\s+(?P<company>[A-ZÁÉÍÓÚÑ][\w&.'’\-]+(?:\s+[A-ZÁÉÍÓÚÑ][\w&.'’\-]+){0,3})\b"),
]
NOT_COMPANIES = {"somos", "buscamos", "en", "we", "our", "nuestra", "nuestro", "importante", "empresa", "join"}


@dataclass
class OfferInfo:
    job_title: str = ""
    company: str = ""
    keywords: list[str] = field(default_factory=list)
    present: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    ai_used: bool = False


def _verbatim(span: str | None, text: str) -> str:
    """The span if it appears contiguously in the text (ignoring case and accents), else ''."""
    span = (span or "").strip().strip('".').strip()
    if not span or ai.NONE in span.upper():
        return ""
    return span if fold(span) in fold(text) else ""


def _clean_title(title: str) -> str:
    title = re.sub(r"\s*\([^)]*\)", "", title)
    title = re.split(rf"\b(?:{HIRING_VERBS})\b", title, flags=re.IGNORECASE)[-1]
    title = re.sub(r"^\s*(?:a|an|un/a|una?|uno/a)\s+", "", title, flags=re.IGNORECASE).strip(" -–—:")
    title = title[:1].upper() + title[1:]
    return title if 1 <= len(words(title)) <= 8 else ""


def title_from_rules(offer: str) -> str:
    match = TITLE_RE.search(offer[:2000])
    if match:
        return _clean_title(match.group("title"))
    first_line = offer.strip().splitlines()[0].strip() if offer.strip() else ""
    if 1 <= len(words(first_line)) <= 8 and ROLE_WORDS.search(first_line):
        return _clean_title(first_line)
    return ""


def company_from_rules(offer: str) -> str:
    for sentence in re.split(r"(?<=[.!?\n])\s*", offer[:2000]):
        for pattern in COMPANY_PATTERNS:
            match = pattern.search(sentence)
            if match:
                company = match.group("company").strip(" ,.")
                if fold(company) not in NOT_COMPANIES and not ROLE_WORDS.search(company):
                    return company
    return ""


GENERIC_ROLE_WORDS = set(
    """senior junior mid lead principal staff head chief developer developers engineer engineers
    desarrollador desarrolladora desarrollador/a programador programadora programador/a ingeniero ingeniera
    ingeniero/a analyst analista manager consultor consultora consultant specialist especialista tecnico tecnica
    tecnico/a intern becario becaria trainee""".split()
)
CEFR_RE = re.compile(r"^(?:[abc][12]\+?|nativo|native)$", re.IGNORECASE)


def is_requirement(keyword: str, offer: str, company: str = "", job_title: str = "") -> bool:
    """False for words that are not skills: the company, the job title, places and language levels."""
    key = fold(keyword).strip()
    if not key or (company and key in fold(company)) or CEFR_RE.match(key):
        return False
    if (job_title and key == fold(job_title)) or set(key.split()) & GENERIC_ROLE_WORDS:
        return False
    # "en Barcelona", "in Madrid", "sede de Valencia": a capitalised word right after a place preposition.
    is_place = (
        keyword[:1].isupper()
        and len(keyword.split()) == 1
        and not re.search(r"[0-9+#.]", keyword)
        and re.search(rf"\b(?:en|in|at|de|desde|from)\s+{re.escape(keyword)}\b", offer)
    )
    return not is_place


async def analyze_offer(offer: str, cv_data: dict, use_ai: bool | None = None) -> OfferInfo:
    use_ai = settings.AI_ENABLED if use_ai is None else use_ai
    offer = offer.strip()[:6000]
    info = OfferInfo(job_title=title_from_rules(offer), company=company_from_rules(offer))
    ai_keywords: list[str] = []
    if use_ai:
        sem = asyncio.Semaphore(settings.AI_CONCURRENCY)
        head = offer[:1500]
        title_answer, company_answer, ai_keywords = await asyncio.gather(
            ai._extract(sem, "job_title", head) if not info.job_title else asyncio.sleep(0, None),
            ai._extract(sem, "company", head) if not info.company else asyncio.sleep(0, None),
            ai.extract_keywords(offer),
        )
        if not info.job_title and (title := _clean_title(_verbatim(title_answer, head))):
            info.job_title, info.ai_used = title, True
        company = _verbatim(company_answer, head)
        if not info.company and company and not ROLE_WORDS.search(company) and fold(company) != fold(info.job_title):
            info.company, info.ai_used = company, True
        info.ai_used = info.ai_used or bool(ai_keywords)
    merged = [
        k for k in keywords.merge_keywords(ai_keywords, offer) if is_requirement(k, offer, info.company, info.job_title)
    ]
    result = keywords.match(cv_plain_text(cv_data), merged)
    info.keywords, info.present, info.missing = merged, result["present"], result["missing"]
    return info
