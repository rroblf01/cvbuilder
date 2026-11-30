"""
AI review powered by a small local model (Ollama through pydantic_ai).

Small models (hundreds of millions of parameters) are unreliable at open
ended writing, but reasonably good at narrow closed questions. So the model
is never asked "what do you think of this CV?". Instead:

* Diagnostics are yes/no questions about one short text at a time. Every
  question is asked with two different phrasings and a problem is only
  reported when both answers agree (self-consistency).
* Rewrites are generated as several candidates in parallel and each one is
  checked by deterministic rules (starts with an action verb, keeps every
  number of the original, does not introduce new names or technologies...).
  If no candidate passes, nothing is suggested.
* Keywords extracted from a job offer are grounded: a keyword is only kept if
  its words actually appear in the offer.

All the calls are async and bounded by a semaphore and a global timeout.
"""

import asyncio
import functools
import logging
import re
import zlib
from dataclasses import dataclass, field
from typing import Literal

from django.conf import settings
from pydantic import BaseModel, Field
from pydantic_ai import Agent
from pydantic_ai.output import NativeOutput
from pydantic_ai.settings import ModelSettings

from .textutils import fold, has_number, lines, numbers, words

logger = logging.getLogger(__name__)


class YesNo(BaseModel):
    answer: Literal["yes", "no"]


class Keywords(BaseModel):
    keywords: list[str] = Field(default_factory=list, max_length=25)


DETERMINISTIC = ModelSettings(temperature=0.0, max_tokens=20)


@functools.cache
def _classifier() -> Agent[None, YesNo]:
    return Agent(
        settings.AI_MODEL,
        output_type=NativeOutput(YesNo),
        instructions="You review CVs. Read the text and answer the question with yes or no only.",
        model_settings=DETERMINISTIC,
    )


@functools.cache
def _keyword_extractor() -> Agent[None, Keywords]:
    return Agent(
        settings.AI_MODEL,
        output_type=NativeOutput(Keywords),
        instructions=(
            "Extract the hard skills, tools, technologies, certifications and qualifications required by the "
            "job offer. Return short keywords of 1-3 words, copied exactly as written in the offer, "
            "in the offer's language. Maximum 20 keywords. Do not translate."
        ),
        model_settings=ModelSettings(temperature=0.0, max_tokens=400),
    )


REWRITE_INSTRUCTIONS = {
    "es": (
        "Eres un experto en currículums. Reescribe UNA línea de logro de un CV en español.\n"
        "Reglas:\n"
        "1. Empieza con un verbo en pasado, primera persona: Lideré, Gestioné, Reduje, Aumenté, Desarrollé, "
        "Implanté, Diseñé, Automaticé, Coordiné, Atendí, Vendí, Migré.\n"
        "2. Conserva TODOS los datos, tecnologías y números del original. No inventes nada.\n"
        "3. Si no hay ningún número, añade un hueco [X] para que la persona ponga una cifra real.\n"
        "4. Máximo 25 palabras. Responde solo con la línea reescrita."
    ),
    "en": (
        "You are a CV expert. Rewrite ONE CV achievement line in English.\n"
        "Rules:\n"
        "1. Start with a past tense action verb: Led, Managed, Reduced, Increased, Built, Designed, "
        "Automated, Delivered.\n"
        "2. Keep ALL facts, technologies and numbers of the original. Do not invent anything.\n"
        "3. If there is no number, add a placeholder [X] so the person can add a real figure.\n"
        "4. Maximum 25 words. Answer only with the rewritten line."
    ),
}

REWRITE_EXAMPLES = {
    "es": (
        "Original: era responsable de atender a los clientes\n"
        "Reescrita: Atendí a [X] clientes al día con una satisfacción del [X]%.\n\n"
        "Original: coordinaba un equipo de 4 personas en el almacén\n"
        "Reescrita: Coordiné un equipo de 4 personas en el almacén, reduciendo errores de envío un [X]%.\n\n"
        "Original: hice la migración de la web a la nube en 2022\n"
        "Reescrita: Migré la web corporativa a la nube en 2022, reduciendo costes de hosting un [X]%.\n\n"
        "Original: {text}\n"
        "Reescrita:"
    ),
    "en": (
        "Original: was responsible for customer support\n"
        "Rewritten: Supported [X] customers per day with a [X]% satisfaction rate.\n\n"
        "Original: coordinated a team of 4 people in the warehouse\n"
        "Rewritten: Coordinated a team of 4 warehouse staff, cutting shipping errors by [X]%.\n\n"
        "Original: did the website migration to the cloud in 2022\n"
        "Rewritten: Migrated the company website to the cloud in 2022, reducing hosting costs by [X]%.\n\n"
        "Original: {text}\n"
        "Rewritten:"
    ),
}


@functools.cache
def _rewriter(lang: str) -> Agent[None, str]:
    return Agent(settings.AI_MODEL, instructions=REWRITE_INSTRUCTIONS[lang])


# --- Diagnostics -------------------------------------------------------------------


@dataclass(frozen=True)
class Question:
    key: str
    phrasings: tuple[str, str]
    issue_when: Literal["yes", "no"]
    title: str
    detail: str


SUMMARY_QUESTIONS = [
    Question(
        "summary-generic",
        ("Is this text vague and generic, with no concrete skills, technologies or achievements?",
         "Could this professional summary describe almost anyone, because it lacks specific skills, tools, "
         "industries or results?"),
        "yes",
        "Tu perfil suena genérico",
        "La IA lo ve intercambiable con el de cualquier candidato. Menciona tu especialidad, herramientas "
        "concretas y un resultado medible.",
    ),
    Question(
        "summary-no-role",
        ("Does the text state a specific job title or profession?",
         "Does the text say what the person's profession or role is?"),
        "no",
        "El perfil no dice a qué te dedicas",
        "Empieza con tu puesto o profesión («Técnica de laboratorio con 6 años...»). Es lo primero que "
        "buscan los sistemas de cribado.",
    ),
]

BULLET_QUESTION = Question(
    "bullet-duty",
    ("Does this CV line describe a result or impact (something that improved, grew, was saved or achieved), "
     "not just a task or responsibility?",
     "Does this sentence mention an outcome or achievement?"),
    "no",
    "Esta línea describe una tarea, no un logro",
    "Explica qué conseguiste y con qué resultado.",
)

HEADLINE_QUESTION = Question(
    "headline-mismatch",
    ("Do the job title and the summary describe the same profession?",
     "Is the summary consistent with this job title?"),
    "no",
    "Titular y perfil no encajan",
    "Tu titular y tu perfil parecen describir profesiones distintas. Un mensaje coherente ayuda a que la IA "
    "te clasifique en el puesto correcto.",
)


async def _ask(sem: asyncio.Semaphore, prompt: str) -> str | None:
    async with sem:
        try:
            result = await _classifier().run(prompt)
            return result.output.answer
        except Exception as exc:  # network errors, invalid output... never break the review
            logger.warning("AI classification failed: %s", exc)
            return None


async def _diagnose(sem: asyncio.Semaphore, question: Question, text: str) -> bool:
    """True when both phrasings agree that the text has the problem."""
    answers = await asyncio.gather(
        *(_ask(sem, f'Text: "{text}"\nQuestion: {q}') for q in question.phrasings)
    )
    return all(a == question.issue_when for a in answers)


# --- Rewrites ------------------------------------------------------------------------

PAST_IRREGULAR = {
    "es": {"hice", "reduje", "conduje", "obtuve", "puse", "traduje", "introduje", "produje", "mantuve",
           "propuse", "dispuse", "tuve", "estuve", "fui", "di", "supe", "deshice", "rehice", "contraje"},
    "en": {"led", "built", "ran", "grew", "won", "cut", "drove", "wrote", "made", "sold", "taught", "set",
           "brought", "spearheaded", "oversaw", "began", "chose", "found", "kept", "held", "met", "saw"},
}
# Words a rewrite may add without being considered an invented fact.
ALLOWED_NEW = {
    "es": set("""reduciendo aumentando mejorando logrando consiguiendo optimizando incrementando ahorrando
              garantizando acelerando disminuyendo generando alcanzando superando costes coste tiempo tiempos
              ventas satisfaccion eficiencia clientes cliente ingresos errores productividad calidad rendimiento
              equipo proceso procesos resultados respuesta entrega plazo plazos mensual mensuales diario diarios
              anual anuales tasa total mediante gracias para cada sobre desde hasta entre durante""".split()),
    "en": set("""reducing increasing improving achieving saving cutting boosting delivering resulting costs cost
              time sales satisfaction efficiency customers customer revenue errors productivity quality
              performance team process processes results response delivery rate monthly daily annual yearly
              through using with each over across within""".split()),
}
PREFIX_RE = re.compile(r"^(reescrita|rewritten|output|salida)\s*:\s*", re.IGNORECASE)


def clean_candidate(text: str) -> str:
    text = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    text = PREFIX_RE.sub("", text).strip().strip('"«»“”').strip()
    return text


def starts_with_action_verb(text: str, lang: str) -> bool:
    first = (words(text) or [""])[0]
    if not first or not first[0].isupper():
        return False
    low = first.lower()
    if lang == "es":
        return low.endswith(("é", "í")) or low in PAST_IRREGULAR["es"]
    return low.endswith("ed") or low in PAST_IRREGULAR["en"]


PLACEHOLDER_RE = re.compile(r"\[\s*x\s*\]", re.IGNORECASE)


def validate_rewrite(original: str, candidate: str, lang: str) -> bool:
    candidate = clean_candidate(candidate)
    if not PLACEHOLDER_RE.sub("", candidate).strip():
        return False
    n = len(words(candidate))
    if not 4 <= n <= 35:
        return False
    if fold(candidate) == fold(original):
        return False
    if not starts_with_action_verb(candidate, lang):
        return False
    # Every number in the original must survive.
    if not numbers(original) <= numbers(candidate):
        return False
    # No invented numbers: only placeholders may be added.
    without_placeholders = PLACEHOLDER_RE.sub(" ", candidate)
    if not numbers(without_placeholders) <= numbers(original):
        return False
    original_words = {fold(w).strip(".") for w in words(original)}
    rest = [w.strip(".") for w in words(without_placeholders)[1:] if w.strip(".")]
    new_words = [fold(w) for w in rest
                 if len(w) > 3 and fold(w) not in original_words and fold(w) not in ALLOWED_NEW[lang]]
    # Names, products and technologies (capitalised mid-sentence words) must come from the original.
    new_proper = [w for w in rest if w[0].isupper() and fold(w) not in original_words]
    return len(new_words) <= 4 and not new_proper


def _rank(candidate: str) -> tuple:
    return (has_number(candidate) or "[X]" in candidate.upper(), -abs(len(words(candidate)) - 18))


async def suggest_rewrite(sem: asyncio.Semaphore, text: str, lang: str) -> str | None:
    lang = lang if lang in REWRITE_INSTRUCTIONS else "es"
    prompt = REWRITE_EXAMPLES[lang].format(text=text)

    async def one(temperature: float) -> str:
        async with sem:
            try:
                result = await _rewriter(lang).run(
                    prompt, model_settings=ModelSettings(temperature=temperature, max_tokens=80))
                return clean_candidate(result.output)
            except Exception as exc:
                logger.warning("AI rewrite failed: %s", exc)
                return ""

    candidates = await asyncio.gather(*(one(t) for t in (0.1, 0.4, 0.7, 0.9)))
    valid = {c for c in candidates if c and validate_rewrite(text, c, lang)}
    return max(valid, key=_rank) if valid else None


# --- Public API --------------------------------------------------------------------------


@dataclass
class AIFinding:
    id: str
    title: str
    detail: str
    section: str = ""
    item: str = ""
    original: str = ""
    suggestion: str = ""


@dataclass
class AIReview:
    findings: list[AIFinding] = field(default_factory=list)
    checked: int = 0
    error: str = ""


MAX_BULLETS = 12
MAX_REWRITES = 5


async def review_cv(data: dict, lang: str = "es") -> AIReview:
    sem = asyncio.Semaphore(settings.AI_CONCURRENCY)
    review = AIReview()
    sections = [s for s in data.get("sections", []) if not s.get("hidden")]
    headline = data.get("personal", {}).get("headline", "").strip()

    jobs: list[tuple[Question, str, dict]] = []
    summary = next((s for s in sections if s["type"] == "summary" and s.get("text", "").strip()), None)
    if summary:
        text = summary["text"].strip()[:1500]
        for q in SUMMARY_QUESTIONS:
            jobs.append((q, text, {"section": summary["id"]}))
        if headline:
            jobs.append((HEADLINE_QUESTION, f"Job title: {headline}\nSummary: {text}", {"section": summary["id"]}))

    bullets = []
    for section in sections:
        if section["type"] not in ("experience", "projects"):
            continue
        for item in section.get("items", []):
            for line in lines(item.get("bullets", "")):
                if len(words(line)) >= 3:
                    bullets.append((line, {"section": section["id"], "item": item["id"]}))
    for line, where in bullets[:MAX_BULLETS]:
        jobs.append((BULLET_QUESTION, line, where))

    if not jobs:
        review.error = "Escribe primero un perfil o algunos logros en tu experiencia."
        return review

    try:
        async with asyncio.timeout(settings.AI_TIMEOUT):
            verdicts = await asyncio.gather(*(_diagnose(sem, q, text) for q, text, _ in jobs))
            flagged = [(q, text, where) for (q, text, where), bad in zip(jobs, verdicts) if bad]
            to_rewrite = [(text, where) for q, text, where in flagged if q is BULLET_QUESTION][:MAX_REWRITES]
            rewrites = await asyncio.gather(*(suggest_rewrite(sem, text, lang) for text, _ in to_rewrite))
    except TimeoutError:
        review.error = "El modelo ha tardado demasiado. Inténtalo de nuevo en un momento."
        return review

    suggestions = {text: s for (text, _), s in zip(to_rewrite, rewrites) if s}
    review.checked = len(jobs)
    for q, text, where in flagged:
        is_bullet = q is BULLET_QUESTION
        review.findings.append(AIFinding(
            id=f"ai:{q.key}:{where.get('item') or where['section']}:{zlib.crc32(text.encode())}",
            title=q.title,
            detail=q.detail,
            section=where["section"],
            item=where.get("item", ""),
            original=text if is_bullet else "",
            suggestion=suggestions.get(text, "") if is_bullet else "",
        ))
    return review


async def extract_keywords(offer: str) -> list[str]:
    """Keywords of a job offer, grounded in the offer text (hallucinations are dropped)."""
    offer = offer.strip()[:6000]
    folded_offer = fold(offer)
    found: list[str] = []
    try:
        async with asyncio.timeout(settings.AI_TIMEOUT):
            result = await _keyword_extractor().run(f"Job offer:\n{offer}")
        found = result.output.keywords
    except Exception as exc:
        logger.warning("AI keyword extraction failed: %s", exc)
    grounded = []
    for keyword in found:
        tokens = [fold(t) for t in words(keyword) if len(t) > 1]
        if tokens and all(t in folded_offer for t in tokens):
            grounded.append(keyword.strip())
    return grounded
