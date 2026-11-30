"""
AI review powered by a small local model (Ollama through pydantic_ai).

Small models (a few hundred million parameters) were measured on a labelled
set of CV lines before choosing this design:

* Direct yes/no or label classification was close to random (the model
  mostly answers the same label whatever the input).
* Copying a span from the text ("copy the result mentioned in this line, or
  answer NONE") was accurate, especially with the examples given as previous
  chat turns. So every diagnostic is an *extraction*, and the answer is only
  trusted if the copied words really appear in the text (grounding).
* Free rewriting invented facts and could not conjugate Spanish verbs. So
  rewrites are hybrid: the opening verb is fixed with deterministic rules
  (``verbs.py``) and the model only adds a result clause with a ``[X]``
  placeholder. Several candidates are sampled, filtered by rules (numbers
  kept, no new names, no nonsense such as "reducing satisfaction") and the
  most repeated one wins.

All calls are async, bounded by a semaphore and a global timeout, and any
model failure simply produces fewer findings.
"""

import asyncio
import contextlib
import functools
import logging
import re
import zlib
from collections import Counter
from dataclasses import dataclass, field

from django.conf import settings
from pydantic import BaseModel, Field
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.output import NativeOutput
from pydantic_ai.settings import ModelSettings

from .textutils import fold, lines, numbers, split_keywords, words
from .verbs import to_action_line

logger = logging.getLogger(__name__)

NONE = "NONE"


def _history(examples: list[tuple[str, str]]) -> list[ModelMessage]:
    """Few-shot examples as previous chat turns (works better than inline examples for small chat models)."""
    messages: list[ModelMessage] = []
    for user, answer in examples:
        messages.append(ModelRequest(parts=[UserPromptPart(content=user)]))
        messages.append(ModelResponse(parts=[TextPart(content=answer)]))
    return messages


# --- Extraction tasks -----------------------------------------------------------------


@dataclass(frozen=True)
class Task:
    instructions: str
    examples: tuple[tuple[str, str], ...]
    max_tokens: int = 40


TASKS = {
    "profession": Task(
        "Copy the profession or job title written in the CV summary, using its exact words. "
        "If the text does not name a profession or job title, answer NONE.",
        (
            ("Persona responsable y con ganas de trabajar en equipo.", NONE),
            ("Diseñador gráfico con 5 años en branding para startups, experto en Figma.", "Diseñador gráfico"),
            ("Profesional proactivo, apasionado y con gran capacidad de adaptación.", NONE),
            (
                "Técnico de mantenimiento industrial especializado en PLC Siemens.",
                "Técnico de mantenimiento industrial",
            ),
            ("Soy muy trabajadora y busco una oportunidad para crecer.", NONE),
            ("Abogada mercantilista con 10 años asesorando a pymes.", "Abogada mercantilista"),
            ("Hard-working and motivated person looking for new challenges.", NONE),
            ("Data analyst with 4 years in retail, skilled in SQL and Tableau.", "Data analyst"),
        ),
    ),
    "specialties": Task(
        "Copy the specific skills, tools, technologies, sectors or specialties named in the CV summary, using "
        "its exact words, separated by commas. Personality adjectives (responsible, motivated, proactive, "
        "hard-working) do not count. If there are none, answer NONE.",
        (
            ("Persona responsable y con ganas de trabajar en equipo.", NONE),
            ("Diseñador gráfico con 5 años en branding para startups, experto en Figma.", "branding, startups, Figma"),
            ("Profesional proactivo, apasionado y con gran capacidad de adaptación.", NONE),
            ("Técnico de mantenimiento especializado en PLC Siemens y robótica.", "PLC Siemens, robótica"),
            ("Soy muy trabajadora y busco una oportunidad para crecer.", NONE),
            ("Abogada con 10 años asesorando a pymes en contratos y fusiones.", "pymes, contratos, fusiones"),
        ),
        max_tokens=60,
    ),
    "result": Task(
        "Copy the measurable result written in the CV line (a number, percentage, amount, time saved or growth), "
        "using its exact words. If the line only describes a task without a result, answer NONE.",
        (
            ("Atendía a los clientes de la tienda", NONE),
            ("Incrementé la facturación un 20% en un año", "la facturación un 20%"),
            ("Encargado del inventario del almacén", NONE),
            ("Reduje el tiempo de entrega de 5 a 2 días", "el tiempo de entrega de 5 a 2 días"),
            ("Desarrollo de aplicaciones web con PHP", NONE),
            ("Ahorré 50.000 € renegociando contratos", "50.000 €"),
            ("Coordinaba al equipo de limpieza", NONE),
            ("Mejoré la satisfacción de los clientes del 70% al 90%", "del 70% al 90%"),
            ("Managed the company's social media accounts", NONE),
            ("Cut onboarding time in half by writing new documentation", "onboarding time in half"),
        ),
    ),
    "skills": Task(
        "Copy the tools, technologies, methods and professional skills named in the CV line, using its exact "
        "words, separated by commas. If there are none, answer NONE.",
        (
            ("Atendía a los clientes de la tienda", "atención al cliente"),
            ("Automaticé informes con Python y Power BI, ahorrando 5 horas semanales", "Python, Power BI"),
            ("Coordiné la implantación de SAP en 3 almacenes", "SAP"),
            ("Lideré un equipo de 6 personas con metodología Scrum", "Scrum"),
            ("Me encargaba de la limpieza", NONE),
        ),
        max_tokens=60,
    ),
}


@functools.cache
def _extractor(task: str) -> Agent[None, str]:
    spec = TASKS[task]
    return Agent(
        settings.AI_MODEL,
        instructions=spec.instructions,
        model_settings=ModelSettings(temperature=0.0, max_tokens=spec.max_tokens),
    )


async def _extract(sem: asyncio.Semaphore, task: str, text: str) -> str | None:
    async with sem:
        try:
            result = await _extractor(task).run(text, message_history=_history(list(TASKS[task].examples)))
            return result.output.strip()
        except Exception as exc:  # network errors, invalid output... never break the review
            logger.warning("AI extraction %s failed: %s", task, exc)
            return None


def grounded_spans(answer: str | None, text: str) -> list[str]:
    """Comma separated spans of the answer that really appear in the text."""
    if not answer or NONE in answer.upper():
        return []
    folded_text = fold(text)
    spans = []
    for span in split_keywords(answer.strip().strip('".')):
        tokens = [t for t in re.findall(r"\w+", fold(span)) if len(t) > 2 or t.isdigit()]
        if tokens and sum(t in folded_text for t in tokens) / len(tokens) >= 0.8:
            spans.append(span.strip(" ."))
    return spans


# Results the model sometimes misses but are unambiguous.
STRONG_RESULT_RE = re.compile(
    r"\d\s*%|[€$£]|\b\d+(?:[.,]\d+)?\s*(?:k|m|mil|millones|euros|eur|usd)\b|\bx\s?\d\b|\b\d\s?x\b|"
    r"a la mitad|duplic|triplic|in half|doubl|tripl",
    re.IGNORECASE,
)


# --- Hybrid rewrite -----------------------------------------------------------------------

REWRITE_INSTRUCTIONS = {
    "es": "Completa la línea de CV añadiendo al final el resultado que consiguió, con un hueco [X] para la cifra. "
    "Conserva el principio de la línea, todos sus datos y números. No inventes tecnologías, empresas ni "
    "hechos. Responde solo con la línea completa.",
    "en": "Complete the CV line by adding at the end the result it achieved, with a [X] placeholder for the figure. "
    "Keep the beginning of the line and all its facts and numbers. Do not invent technologies, companies or "
    "facts. Answer only with the full line.",
}
REWRITE_EXAMPLES = {
    "es": (
        ("Atendí a los clientes de la tienda", "Atendí a los clientes de la tienda, con una satisfacción del [X]%."),
        (
            "Coordiné un equipo de 4 personas en el almacén",
            "Coordiné un equipo de 4 personas en el almacén, reduciendo los errores de envío un [X]%.",
        ),
        ("Migré la web a la nube en 2022", "Migré la web a la nube en 2022, reduciendo los costes un [X]%."),
        ("Gestioné las redes sociales", "Gestioné las redes sociales, aumentando los seguidores un [X]%."),
        (
            "Desarrollé informes con Power BI",
            "Desarrollé informes con Power BI, reduciendo el tiempo de análisis un [X]%.",
        ),
    ),
    "en": (
        (
            "Handled customer support for the store",
            "Handled customer support for the store with a [X]% satisfaction rate.",
        ),
        (
            "Coordinated a team of 4 people in the warehouse",
            "Coordinated a team of 4 people in the warehouse, cutting shipping errors by [X]%.",
        ),
        (
            "Migrated the website to the cloud in 2022",
            "Migrated the website to the cloud in 2022, reducing costs by [X]%.",
        ),
        ("Managed the social media accounts", "Managed the social media accounts, growing followers by [X]%."),
    ),
}

ALLOWED_NEW = {
    "es": set(
        """reduciendo aumentando mejorando logrando consiguiendo optimizando incrementando ahorrando
              garantizando acelerando disminuyendo generando alcanzando superando costes coste tiempo tiempos
              ventas satisfaccion eficiencia clientes cliente ingresos errores productividad calidad rendimiento
              equipo proceso procesos resultados respuesta entrega plazo plazos mensual mensuales diario diarios
              anual anuales tasa total mediante gracias para cada sobre desde hasta entre durante seguidores
              incidencias fallos facturacion beneficios horas dias semanas tareas analisis envio envios
              retencion conversion alcance visibilidad usuarios pedidos""".split()
    ),
    "en": set(
        """reducing increasing improving achieving saving cutting boosting delivering resulting growing costs
              cost time sales satisfaction efficiency customers customer revenue errors productivity quality
              performance team process processes results response delivery rate monthly daily annual yearly
              through using with each over across within followers incidents failures hours days weeks tasks
              analysis shipping retention conversion reach visibility users orders""".split()
    ),
}
_GOOD = (
    r"(satisf|venta|ingreso|seguidor|cliente|productiv|eficien|calidad|rendimiento|beneficio|retenci|"
    r"conversi|alcance|visibilidad|usuario|sales|revenue|follower|customer|quality|retention|reach|user)"
)
_BAD = r"(error|coste|costo|tiempo|incidencia|fallo|queja|retraso|cost|time|incident|failure|delay|complaint)"
NONSENSE_RE = [
    re.compile(r"\b(reduc|disminu|cut|decreas)\w*\s+(?:\w+\s+){0,3}" + _GOOD, re.IGNORECASE),
    re.compile(r"\b(aument|increment|increas|boost|grow)\w*\s+(?:\w+\s+){0,3}" + _BAD, re.IGNORECASE),
]
PLACEHOLDER_RE = re.compile(r"\[\s*x\s*\]", re.IGNORECASE)
PREFIX_RE = re.compile(r"^(reescrita|rewritten|output|salida|l[ií]nea)\s*:\s*", re.IGNORECASE)


@functools.cache
def _rewriter(lang: str) -> Agent[None, str]:
    return Agent(settings.AI_MODEL, instructions=REWRITE_INSTRUCTIONS[lang])


def clean_candidate(text: str) -> str:
    text = (text or "").strip()
    text = text.splitlines()[0] if text else ""
    return PREFIX_RE.sub("", text).strip().strip('"«»“”').strip()


def validate_rewrite(base: str, candidate: str, lang: str) -> bool:
    """``base`` is the line after the deterministic verb fix; the model may only add a result to it."""
    candidate = clean_candidate(candidate)
    if not PLACEHOLDER_RE.sub("", candidate).strip():
        return False
    if not 3 <= len(words(candidate)) <= 40:
        return False
    base_words, cand_words = words(base), words(candidate)
    # The model must keep the (already fixed) opening verb.
    if not base_words or not cand_words or fold(cand_words[0]) != fold(base_words[0]):
        return False
    without_placeholders = PLACEHOLDER_RE.sub(" ", candidate)
    # Every original number must survive and no number may be invented.
    if numbers(without_placeholders) != numbers(base):
        return False
    # Nothing from the original may disappear (names, tools, facts): the model can only add a result.
    candidate_words = {fold(w).strip(".") for w in cand_words}
    content = [fold(w).strip(".") for w in base_words if len(w.strip(".")) > 3]
    if content and sum(w in candidate_words for w in content) / len(content) < 0.9:
        return False
    original = {fold(w).strip(".") for w in base_words}
    rest = [w.strip(".") for w in words(without_placeholders)[1:] if w.strip(".")]
    new_words = [w for w in rest if len(w) > 3 and fold(w) not in original and fold(w) not in ALLOWED_NEW[lang]]
    new_proper = [w for w in rest if w[0].isupper() and fold(w) not in original]
    if len(new_words) > 3 or new_proper:
        return False
    return not any(r.search(candidate) for r in NONSENSE_RE)


async def suggest_rewrite(sem: asyncio.Semaphore, original: str, lang: str) -> str:
    """Best rewrite for a line with no result. Falls back to the verb fix alone (or '' if nothing to improve)."""
    lang = lang if lang in REWRITE_INSTRUCTIONS else "es"
    base = to_action_line(original, lang).rstrip(" .")
    history = _history(list(REWRITE_EXAMPLES[lang]))

    async def one(temperature: float) -> str:
        async with sem:
            try:
                result = await _rewriter(lang).run(
                    base, message_history=history, model_settings=ModelSettings(temperature=temperature, max_tokens=70)
                )
                return clean_candidate(result.output)
            except Exception as exc:
                logger.warning("AI rewrite failed: %s", exc)
                return ""

    candidates = await asyncio.gather(*(one(t) for t in (0.1, 0.4, 0.7, 0.9)))
    valid = [c for c in candidates if c and validate_rewrite(base, c, lang)]
    if valid:
        # Self-consistency: the most repeated candidate, then the shortest.
        counts = Counter(fold(c) for c in valid)
        return min(valid, key=lambda c: (-counts[fold(c)], len(c)))
    return base + "." if fold(base) != fold(original.rstrip(" .")) else ""


# --- Global limit of AI work -------------------------------------------------------------------


class AIBusy(Exception):
    """Raised when the server is already running as many AI requests as allowed."""


_slots: dict[int, asyncio.Semaphore] = {}


@contextlib.asynccontextmanager
async def ai_slot(wait: float = 5.0):
    """Limit AI requests running at once in this process (protects the model server).

    Waits a few seconds for a free slot and raises ``AIBusy`` otherwise.
    """
    loop_id = id(asyncio.get_running_loop())
    semaphore = _slots.setdefault(loop_id, asyncio.Semaphore(settings.CV_AI_MAX_JOBS))
    try:
        async with asyncio.timeout(wait):
            await semaphore.acquire()
    except TimeoutError:
        raise AIBusy from None
    try:
        yield
    finally:
        semaphore.release()


# --- Public API ----------------------------------------------------------------------------


@dataclass
class AIFinding:
    id: str
    kind: str
    title: str
    detail: str
    section: str = ""
    item: str = ""
    original: str = ""
    suggestion: str = ""
    skills: list[str] = field(default_factory=list)


@dataclass
class AIReview:
    findings: list[AIFinding] = field(default_factory=list)
    checked: int = 0
    error: str = ""


MAX_BULLETS = 15
MAX_REWRITES = 6


def _fid(kind: str, *parts: str) -> str:
    return f"ai:{kind}:{zlib.crc32('|'.join(parts).encode())}"


def _collect_bullets(sections: list[dict]) -> list[tuple[str, dict]]:
    bullets = []
    for section in sections:
        if section["type"] not in ("experience", "projects"):
            continue
        for item in section.get("items", []):
            for line in lines(item.get("bullets", "")):
                if len(words(line)) >= 3:
                    bullets.append((line, {"section": section["id"], "item": item["id"]}))
    return bullets[:MAX_BULLETS]


async def review_cv(data: dict, lang: str = "es") -> AIReview:
    sem = asyncio.Semaphore(settings.AI_CONCURRENCY)
    review = AIReview()
    sections = [s for s in data.get("sections", []) if not s.get("hidden")]

    summary = next((s for s in sections if s["type"] == "summary" and s.get("text", "").strip()), None)
    summary_text = summary["text"].strip()[:1500] if summary else ""
    bullets = _collect_bullets(sections)

    if not summary_text and not bullets:
        review.error = "Escribe primero un perfil o algunos logros en tu experiencia."
        return review

    known_skills = {
        fold(k)
        for s in sections
        if s["type"] == "skills"
        for i in s.get("items", [])
        for k in split_keywords(i.get("keywords", ""))
    }

    try:
        async with asyncio.timeout(settings.AI_TIMEOUT):
            summary_jobs = (
                [_extract(sem, "profession", summary_text), _extract(sem, "specialties", summary_text)]
                if summary_text
                else []
            )
            result_jobs = [_extract(sem, "result", line) for line, _ in bullets]
            skill_jobs = [_extract(sem, "skills", line) for line, _ in bullets]
            answers = await asyncio.gather(*summary_jobs, *result_jobs, *skill_jobs)
            n_summary, n_bullets = len(summary_jobs), len(bullets)
            summary_answers = answers[:n_summary]
            result_answers = answers[n_summary : n_summary + n_bullets]
            skill_answers = answers[n_summary + n_bullets :]

            without_result = [
                (line, where)
                for (line, where), answer in zip(bullets, result_answers, strict=True)
                if answer is not None and not grounded_spans(answer, line) and not STRONG_RESULT_RE.search(line)
            ]
            to_rewrite = without_result[:MAX_REWRITES]
            rewrites = await asyncio.gather(*(suggest_rewrite(sem, line, lang) for line, _ in to_rewrite))
    except TimeoutError:
        review.error = "El modelo ha tardado demasiado. Inténtalo de nuevo en un momento."
        return review

    review.checked = (1 if summary_text else 0) + len(bullets)
    if all(a is None for a in answers):
        review.error = "No se ha podido contactar con el modelo de IA. Inténtalo más tarde."
        return review

    if summary is not None and summary_text and all(a is not None for a in summary_answers):
        profession = grounded_spans(summary_answers[0], summary_text)
        specialties = grounded_spans(summary_answers[1], summary_text)
        if not profession and not specialties:
            review.findings.append(
                AIFinding(
                    id=_fid("summary-generic", summary_text),
                    kind="summary",
                    title="Tu perfil suena genérico",
                    detail="La IA no encuentra en él ni una profesión ni una especialidad concreta. Así es "
                    "intercambiable con el de cualquier candidato: di a qué te dedicas, en qué sector, con qué "
                    "herramientas y un resultado medible.",
                    section=summary["id"],
                )
            )

    suggestions = {line: s for (line, _), s in zip(to_rewrite, rewrites, strict=True)}
    for line, where in without_result:
        review.findings.append(
            AIFinding(
                id=_fid("bullet", where["item"], line),
                kind="bullet",
                title="Esta línea describe una tarea, no un logro",
                detail="No se ve qué conseguiste. Añade el resultado: cuánto mejoró, creció, se ahorró o se redujo.",
                section=where["section"],
                item=where["item"],
                original=line,
                suggestion=suggestions.get(line, ""),
            )
        )

    missing_skills: list[str] = []
    seen: set[str] = set()
    # Technologies the user listed in each job, then the ones the model found in the achievements.
    candidates = [t for s in sections for i in s.get("items", []) for t in split_keywords(i.get("technologies", ""))]
    candidates += [
        skill
        for (line, _), answer in zip(bullets, skill_answers, strict=True)
        for skill in grounded_spans(answer, line)
    ]
    for skill in candidates:
        key = fold(skill)
        if 1 < len(skill) <= 40 and len(skill.split()) <= 3 and key not in known_skills and key not in seen:
            seen.add(key)
            missing_skills.append(skill)
    if missing_skills:
        skills_section = next((s for s in sections if s["type"] == "skills"), None)
        review.findings.append(
            AIFinding(
                id=_fid("skills", *missing_skills),
                kind="skills",
                title="Habilidades que usas pero no listas",
                detail="Aparecen en tus logros pero no en la sección de habilidades. Los ATS suelen buscar las "
                "palabras clave en ambos sitios. Añade las que sean relevantes para el puesto.",
                section=skills_section["id"] if skills_section else "",
                skills=missing_skills[:12],
            )
        )

    return review


# --- Job offer keywords -------------------------------------------------------------------


class Keywords(BaseModel):
    keywords: list[str] = Field(default_factory=list, max_length=25)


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


async def extract_keywords(offer: str) -> list[str]:
    """Keywords of a job offer, grounded in the offer text (hallucinations are dropped)."""
    offer = offer.strip()[:6000]
    try:
        async with asyncio.timeout(settings.AI_TIMEOUT):
            result = await _keyword_extractor().run(f"Job offer:\n{offer}")
    except Exception as exc:
        logger.warning("AI keyword extraction failed: %s", exc)
        return []
    keywords = []
    for keyword in (k.strip() for k in result.output.keywords):
        if keyword and grounded_spans(keyword, offer):
            keywords.append(keyword)
    return keywords
