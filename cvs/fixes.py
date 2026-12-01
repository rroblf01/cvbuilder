"""
Proposed fixes for the recommendations.

For a recommendation (finding) this module proposes concrete *changes*:
add, remove or modify one piece of the CV. Nothing is applied here: the
editor shows every change (before / after, editable) and the user decides.

The small model is used only where it was measured to be reliable:

* rewriting achievement lines (hybrid rewrite from ``ai.suggest_rewrite``),
* extracting skills mentioned in the achievements (grounded extraction),
* extracting the profession from the summary for a headline.

Everything else (removing clichés, first person, duplicates, reordering,
splitting long lines...) is deterministic, so it is predictable.
"""

import asyncio
import re
from dataclasses import asdict, dataclass, field
from datetime import date

from django.conf import settings

from . import ai, checks
from .keywords import STOPWORDS, _candidates_from_offer
from .render import item_heading
from .structures import SECTION_TYPES, new_id
from .textutils import EMAIL_RE, EMOJI_RE, fold, has_number, lines, split_keywords, words
from .verbs import to_action_line

# Findings that need information only the user has (phone, dates...) have no fix.
FIXABLE_PREFIXES = (
    "personal:email-format",
    "personal:headline",
    "summary:missing",
    "summary:short",
    "summary:long",
    "summary:cliches",
    "summary:first-person",
    "exp:dates-order:",
    "exp:too-many:",
    "exp:weak:",
    "exp:long-bullet:",
    "exp:metrics",
    "exp:order",
    "skills:missing",
    "skills:few",
    "skills:many",
    "skills:dupes",
    "languages:missing",
    "global:symbols",
    "global:sensitive",
    "title:",
)
MAX_CHANGES = 15


def is_fixable(finding_id: str) -> bool:
    return finding_id.startswith(FIXABLE_PREFIXES)


@dataclass
class Change:
    op: str  # add | remove | modify
    where: str  # human label of the place
    target: dict  # how the editor applies it (see static/js/editor/proposals.js applyChange)
    before: str = ""
    after: str = ""
    editable: bool = True
    id: str = field(default_factory=new_id)


@dataclass
class Proposal:
    changes: list[Change] = field(default_factory=list)
    note: str = ""
    ai_used: bool = False

    def as_dict(self) -> dict:
        return {"changes": [asdict(c) for c in self.changes[:MAX_CHANGES]], "note": self.note, "ai_used": self.ai_used}


# --- Helpers ---------------------------------------------------------------------------------------

SENTENCE_RE = re.compile(r"(?<=[.!?])\s+(?=[A-ZÁÉÍÓÚÑ¿¡\[])")


def sentences(text: str) -> list[str]:
    out = []
    for paragraph in (text or "").splitlines():
        out += [s.strip() for s in SENTENCE_RE.split(paragraph) if s.strip()]
    return out


def _sections(data: dict, kind: str) -> list[dict]:
    return [s for s in data.get("sections", []) if s.get("type") == kind and not s.get("hidden")]


def _section(data: dict, section_id: str) -> dict | None:
    return next((s for s in data.get("sections", []) if s.get("id") == section_id), None)


def _item(data: dict, item_id: str) -> tuple[dict | None, dict | None]:
    for section in data.get("sections", []):
        for item in section.get("items", []):
            if item.get("id") == item_id:
                return section, item
    return None, None


def _item_label(section: dict, item: dict) -> str:
    main, secondary = item_heading(section["type"], item)
    return " · ".join(x for x in (main, secondary) if x) or SECTION_TYPES[section["type"]]["label"]


def _experience_items(data: dict) -> list[tuple[dict, dict]]:
    return [
        (s, i)
        for s in _sections(data, "experience")
        for i in s.get("items", [])
        if i.get("role") or i.get("organization") or i.get("bullets")
    ]


def _latest_role(data: dict) -> str:
    items = sorted(
        _experience_items(data), key=lambda si: (si[1].get("current", False), si[1].get("start", "")), reverse=True
    )
    return next((i["role"] for _, i in items if i.get("role")), "")


def _years_of_experience(data: dict) -> int:
    starts = [i["start"] for _, i in _experience_items(data) if i.get("start")]
    if not starts:
        return 0
    year, month = map(int, min(starts).split("-"))
    today = date.today()
    return max(0, (today.year - year) - (1 if today.month < month else 0))


def _skills(data: dict) -> list[str]:
    return [k for s in _sections(data, "skills") for i in s.get("items", []) for k in split_keywords(i.get("keywords"))]


def _all_bullets(data: dict) -> list[str]:
    return [b for _, i in _experience_items(data) for b in lines(i.get("bullets", ""))]


def _join_list(items: list[str], lang: str) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + (" y " if lang == "es" else " and ") + items[-1]


def best_achievement_with_org(data: dict) -> tuple[str, str]:
    """The most convincing achievement line (with a figure) and the organization where it happened."""
    candidates = [
        (b, i.get("organization", ""))
        for _, i in _experience_items(data)
        for b in lines(i.get("bullets", ""))
        if 4 <= len(words(b)) <= 30 and has_number(b)
    ]
    if not candidates:
        return "", ""
    bullet, org = max(candidates, key=lambda c: bool(ai.STRONG_RESULT_RE.search(c[0])))
    return bullet.rstrip("."), org


def _best_achievement(data: dict) -> str:
    return best_achievement_with_org(data)[0]


def _summary_target(data: dict, section_id: str = "") -> tuple[dict, str]:
    section = _section(data, section_id) if section_id else None
    section = section or next(iter(_sections(data, "summary")), None)
    if section:
        return {"kind": "text", "section": section["id"]}, section.get("title") or "Perfil profesional"
    return {"kind": "text", "section": "", "create": "summary"}, "Perfil profesional (nueva sección)"


# --- Summary pieces (deterministic drafts with placeholders for what we cannot know) ---------------


def _summary_sentences(data: dict, lang: str) -> dict[str, str]:
    role = data.get("personal", {}).get("headline", "").split("|")[0].strip() or _latest_role(data)
    years = _years_of_experience(data)
    skills = _skills(data)[:4]
    achievement = _best_achievement(data)
    es = lang != "en"
    parts: dict[str, str] = {}
    if role:
        if years:
            parts["role"] = (
                f"{role} con {years} años de experiencia." if es else f"{role} with {years} years of experience."
            )
        else:
            parts["role"] = f"{role}."
    if skills:
        parts["skills"] = (
            f"Experiencia con {_join_list(skills, lang)}."
            if es
            else f"Hands-on experience with {_join_list(skills, lang)}."
        )
    if achievement:
        # Lowercase the first letter after the colon, unless it starts with an acronym ("AWS ...").
        first = achievement if achievement[:2].isupper() else achievement[0].lower() + achievement[1:]
        parts["achievement"] = f"Entre mis logros: {first}." if es else f"Key achievement: {first}."
    parts["goal"] = (
        "[Añade qué buscas: tipo de puesto, sector o modalidad.]"
        if es
        else "[Add what you are looking for: role, industry or work mode.]"
    )
    return parts


# --- Fixes -----------------------------------------------------------------------------------------


def _fix_email(data: dict, lang: str) -> Proposal:
    email = data.get("personal", {}).get("email", "")
    typos = {
        "gmial.com": "gmail.com",
        "gmai.com": "gmail.com",
        "gmail.con": "gmail.com",
        "gmail.co": "gmail.com",
        "hotmial.com": "hotmail.com",
        "hotmail.con": "hotmail.com",
        "hotmail.co": "hotmail.com",
        "outlok.com": "outlook.com",
        "outlook.con": "outlook.com",
        "yahoo.con": "yahoo.com",
        "yaho.com": "yahoo.com",
        "icloud.con": "icloud.com",
    }
    fixed = email.strip().replace(" ", "").replace(",", ".").replace("..", ".").lower()
    user, _, domain = fixed.partition("@")
    fixed = f"{user}@{typos.get(domain, domain)}" if domain else fixed
    if fixed != email and EMAIL_RE.match(fixed):
        return Proposal(
            [
                Change(
                    "modify",
                    "Datos personales · Email",
                    {"kind": "personal", "field": "email"},
                    before=email,
                    after=fixed,
                )
            ]
        )
    return Proposal(note="No podemos adivinar el email correcto: revísalo tú en «Datos personales».")


async def _fix_headline(data: dict, lang: str) -> Proposal:
    proposal = Proposal()
    summary = " ".join(s.get("text", "") for s in _sections(data, "summary")).strip()
    role = ""
    if summary and settings.AI_ENABLED:
        answer = await ai.extract(asyncio.Semaphore(1), "profession", summary[:1500])
        spans = ai.grounded_spans(answer, summary)
        if spans:
            role, proposal.ai_used = spans[0], True
    role = role or _latest_role(data)
    if not role:
        proposal.note = "No encontramos tu puesto en el CV. Escribe el titular con el puesto al que aspiras."
        return proposal
    role = role[:1].upper() + role[1:]
    skills = _skills(data)[:3]
    headline = f"{role} | {', '.join(skills)}" if skills else role
    proposal.changes.append(
        Change("add", "Datos personales · Titular", {"kind": "personal", "field": "headline"}, after=headline)
    )
    proposal.note = "Ajusta el titular al nombre exacto del puesto de cada oferta."
    return proposal


def _fix_summary_missing(data: dict, lang: str, section_id: str) -> Proposal:
    target, where = _summary_target(data, section_id)
    text = " ".join(_summary_sentences(data, lang).values())
    return Proposal(
        [Change("add", where, target, after=text)],
        note="Borrador creado con los datos de tu CV. Completa lo que va entre corchetes y "
        "ajústalo a tu forma de expresarte.",
    )


def _fix_summary_short(data: dict, lang: str, section_id: str) -> Proposal:
    target, where = _summary_target(data, section_id)
    section = _section(data, target.get("section", "")) or {}
    current = fold(section.get("text", ""))
    parts = _summary_sentences(data, lang)
    proposal = Proposal(note="Frases sugeridas con datos de tu CV. Añade solo las que te representen.")
    role = data.get("personal", {}).get("headline", "").split("|")[0].strip() or _latest_role(data)
    for key, sentence in parts.items():
        if key == "role" and role and fold(role) in current:
            continue
        if key == "skills" and any(fold(s) in current for s in _skills(data)[:4]):
            continue
        if key == "achievement" and has_number(current):
            continue
        proposal.changes.append(Change("add", where, target, after=sentence))
    if not proposal.changes:
        proposal.note = "No hay más datos en tu CV que añadir al perfil. Amplíalo con tu especialidad y objetivo."
    return proposal


def _sentence_score(sentence: str, data: dict, lang: str) -> int:
    text = fold(sentence)
    score = 2 * has_number(sentence) + sum(1 for s in _skills(data) if fold(s) in text)
    score += 1 if _latest_role(data) and fold(_latest_role(data)) in text else 0
    score -= 2 * sum(1 for c in checks.CLICHES.get(lang, checks.CLICHES["es"]) if re.search(rf"\b{c}\b", text))
    score -= 2 if re.match(r"(hola|me llamo|my name is)\b", text) else 0
    return score


def _fix_summary_long(data: dict, lang: str, section_id: str) -> Proposal:
    target, where = _summary_target(data, section_id)
    section = _section(data, target.get("section", "")) or {}
    parts = sentences(section.get("text", ""))
    total = len(words(section.get("text", "")))
    ranked = sorted(parts, key=lambda s: (_sentence_score(s, data, lang), -len(s)))
    proposal = Proposal(note="Propuesta: quitar las frases que menos información aportan. Decide tú cuáles.")
    for sentence in ranked:
        if total <= 100 or len(parts) - len(proposal.changes) <= 2:
            break
        proposal.changes.append(Change("remove", where, target, before=sentence))
        total -= len(words(sentence))
    return proposal


def _remove_cliches(sentence: str, lang: str) -> str:
    result = sentence
    for cliche in sorted(checks.CLICHES.get(lang, checks.CLICHES["es"]), key=len, reverse=True):
        pattern = re.compile(rf"(,\s*|\s+(?:y|e|and)\s+)?\b{re.escape(cliche)}\b(\s*,)?", re.IGNORECASE)
        for _ in range(3):
            folded = fold(result)
            match = pattern.search(folded)
            if not match:
                break
            result = (
                result[: match.start()] + (", " if match.group(1) and match.group(2) else "") + result[match.end() :]
            )
    result = re.sub(r"\s{2,}", " ", result).replace(" ,", ",").strip(" ,")
    result = re.sub(r"\b(persona|profesional|person)\s+(y|que)\b", r"\1 \2", result)
    return result


def _fix_cliches(data: dict, lang: str, section_id: str) -> Proposal:
    target, where = _summary_target(data, section_id)
    section = _section(data, target.get("section", "")) or {}
    proposal = Proposal(
        note="Los adjetivos genéricos no aportan a un filtro automático. Sustitúyelos por un dato "
        "o un logro que los demuestre."
    )
    for sentence in sentences(section.get("text", "")):
        text = fold(sentence)
        if not any(re.search(rf"\b{c}\b", text) for c in checks.CLICHES.get(lang, checks.CLICHES["es"])):
            continue
        cleaned = _remove_cliches(sentence, lang)
        informative = _sentence_score(cleaned, data, lang) > 0 and len(words(cleaned)) >= 5
        if informative and cleaned != sentence:
            proposal.changes.append(Change("modify", where, target, before=sentence, after=cleaned))
        else:
            proposal.changes.append(Change("remove", where, target, before=sentence))
    return proposal


FIRST_PERSON_RULES = [
    (
        re.compile(
            r"^(?:hola,?\s*)?(?:yo\s+)?me llamo\s+[\wÁÉÍÓÚÑáéíóúñ]+(?:\s+[\wÁÉÍÓÚÑáéíóúñ]+)?\s+y\s+soy\s+"
            r"(?:un\s+|una\s+)?",
            re.IGNORECASE,
        ),
        "",
    ),
    (re.compile(r"^(?:yo\s+)?soy\s+(?:un\s+|una\s+)?", re.IGNORECASE), ""),
    (re.compile(r"^yo\s+", re.IGNORECASE), ""),
    (re.compile(r"^(?:my name is\s+\w+(?:\s+\w+)?\s+and\s+)?(?:i am|i'm)\s+(?:a\s+|an\s+)?", re.IGNORECASE), ""),
]


def _fix_first_person(data: dict, lang: str, section_id: str) -> Proposal:
    target, where = _summary_target(data, section_id)
    section = _section(data, target.get("section", "")) or {}
    proposal = Proposal(note="En un CV se omite el sujeto: empieza directamente por tu profesión o un verbo.")
    for sentence in sentences(section.get("text", "")):
        for pattern, replacement in FIRST_PERSON_RULES:
            if pattern.match(sentence):
                rest = pattern.sub(replacement, sentence, count=1).strip()
                if rest and rest != sentence:
                    proposal.changes.append(
                        Change("modify", where, target, before=sentence, after=rest[:1].upper() + rest[1:])
                    )
                break
    return proposal


def _fix_dates_order(data: dict, item_id: str) -> Proposal:
    section, item = _item(data, item_id)
    if section is None or item is None:
        return Proposal()
    where = f"{section['title']} · {_item_label(section, item)}"
    return Proposal(
        [
            Change(
                "modify",
                where,
                {
                    "kind": "item",
                    "section": section["id"],
                    "item": item_id,
                    "fields": {"start": item.get("end", ""), "end": item.get("start", "")},
                    "expect": {"start": item.get("start", ""), "end": item.get("end", "")},
                },
                before=f"Inicio {item.get('start')} · Fin {item.get('end')}",
                after=f"Inicio {item.get('end')} · Fin {item.get('start')}",
                editable=False,
            )
        ],
        note="Parece que inicio y fin están intercambiados. Si no es así, corrige las fechas a mano.",
    )


def _bullet_score(line: str, lang: str) -> int:
    score = 2 * has_number(line) + (1 if to_action_line(line, lang) == line[:1].upper() + line[1:] else -1)
    return score - (1 if len(words(line)) > 35 else 0)


def _fix_too_many(data: dict, lang: str, item_id: str) -> Proposal:
    section, item = _item(data, item_id)
    if section is None or item is None:
        return Proposal()
    bullets = lines(item.get("bullets", ""))
    where = f"{section['title']} · {_item_label(section, item)}"
    target = {"kind": "bullet", "section": section["id"], "item": item_id}
    ranked = sorted(bullets, key=lambda b: (_bullet_score(b, lang), -len(b)))
    return Proposal(
        [Change("remove", where, target, before=b) for b in ranked[: max(0, len(bullets) - 6)]],
        note="Propuesta: quitar las líneas sin resultados ni cifras. Quédate con las más relevantes "
        "para el puesto al que aplicas.",
    )


async def _rewrite_lines(pairs: list[tuple[dict, dict, str]], lang: str, only_with_result: bool) -> Proposal:
    proposal = Proposal()
    sem = asyncio.Semaphore(settings.AI_CONCURRENCY)
    if settings.AI_ENABLED:
        rewrites = await asyncio.gather(*(ai.suggest_rewrite(sem, line, lang) for _, _, line in pairs))
        proposal.ai_used = True
    else:
        rewrites = [to_action_line(line, lang) for _, _, line in pairs]
    for (section, item, line), rewrite in zip(pairs, rewrites, strict=True):
        if not rewrite or fold(rewrite.rstrip(".")) == fold(line.rstrip(".")):
            continue
        if only_with_result and "[X]" not in rewrite:
            continue
        proposal.changes.append(
            Change(
                "modify",
                f"{section['title']} · {_item_label(section, item)}",
                {"kind": "bullet", "section": section["id"], "item": item["id"]},
                before=line,
                after=rewrite,
            )
        )
    return proposal


async def _fix_weak(data: dict, lang: str, item_id: str) -> Proposal:
    section, item = _item(data, item_id)
    if section is None or item is None:
        return Proposal()
    weak = [
        b
        for b in lines(item.get("bullets", ""))
        if any(fold(b).startswith(w) for w in checks.WEAK_OPENERS.get(lang, checks.WEAK_OPENERS["es"]))
    ]
    proposal = await _rewrite_lines([(section, item, b) for b in weak[:6]], lang, only_with_result=False)
    proposal.note = "Versiones con verbo de acción. Si aparece [X], sustitúyelo por una cifra real o borra esa parte."
    return proposal


async def _fix_metrics(data: dict, lang: str) -> Proposal:
    pairs = [(s, i, b) for s, i in _experience_items(data) for b in lines(i.get("bullets", "")) if not has_number(b)]
    proposal = await _rewrite_lines(pairs[:6], lang, only_with_result=True)
    proposal.note = (
        "La IA propone dónde encajaría un resultado medible ([X]). Solo tú sabes la cifra real: "
        "sustituye los [X] o descarta la propuesta. Nunca inventes datos."
    )
    return proposal


def _split_long(line: str) -> str:
    middle = len(line) // 2
    for separator in (". ", "; ", ", ", " y ", " and "):
        positions = [m.start() for m in re.finditer(re.escape(separator), line)]
        if positions:
            cut = min(positions, key=lambda p: abs(p - middle))
            first = line[:cut].rstrip(" ,;.") + "."
            second = line[cut + len(separator) :].strip()
            if len(words(first)) >= 5 and len(words(second)) >= 5:
                return f"{first}\n{second[:1].upper()}{second[1:]}"
    return ""


def _fix_long_bullet(data: dict, item_id: str) -> Proposal:
    section, item = _item(data, item_id)
    if section is None or item is None:
        return Proposal()
    target = {"kind": "bullet", "section": section["id"], "item": item_id}
    where = f"{section['title']} · {_item_label(section, item)}"
    proposal = Proposal(note="Propuesta: partir cada línea larga en dos logros más fáciles de leer.")
    for line in lines(item.get("bullets", "")):
        if len(words(line)) > 35 and (split := _split_long(line)):
            proposal.changes.append(Change("modify", where, target, before=line, after=split))
    if not proposal.changes:
        proposal.note = "No encontramos un buen punto para partir las líneas: resúmelas tú a lo esencial."
    return proposal


def _fix_order(data: dict) -> Proposal:
    proposal = Proposal(note="Orden propuesto: de más reciente a más antigua (las actuales primero).")
    for section in _sections(data, "experience"):
        items = section.get("items", [])
        ordered = sorted(items, key=lambda i: (bool(i.get("current")), i.get("start") or ""), reverse=True)
        if [i["id"] for i in ordered] != [i["id"] for i in items]:
            proposal.changes.append(
                Change(
                    "modify",
                    section["title"],
                    {"kind": "order", "section": section["id"], "order": [i["id"] for i in ordered]},
                    before="\n".join(_item_label(section, i) for i in items),
                    after="\n".join(_item_label(section, i) for i in ordered),
                    editable=False,
                )
            )
    return proposal


MONTH_WORDS = {
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "septiembre",
    "octubre",
    "noviembre",
    "diciembre",
    "january",
    "february",
    "march",
    "april",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
    "desde",
    "durante",
    "tambien",
    "ademas",
    "para",
}


async def _fix_skills_add(data: dict, lang: str) -> Proposal:
    proposal = Proposal(
        note="Habilidades que aparecen en tu experiencia pero no en la lista. Añade solo las que "
        "domines y sean relevantes para el puesto."
    )
    known = {fold(s) for s in _skills(data)}
    bullets = _all_bullets(data)[:15]
    found: list[str] = []
    if settings.AI_ENABLED and bullets:
        sem = asyncio.Semaphore(settings.AI_CONCURRENCY)
        answers = await asyncio.gather(*(ai.extract(sem, "skills", b) for b in bullets))
        for line, answer in zip(bullets, answers, strict=True):
            found += [s for s in ai.grounded_spans(answer, line) if len(s.split()) <= 3]
        proposal.ai_used = True
    summary = " ".join(s.get("text", "") for s in _sections(data, "summary"))
    # Technologies listed in each job come first: the user already wrote them.
    technologies = [
        t
        for s in data.get("sections", [])
        if not s.get("hidden")
        for i in s.get("items", [])
        for t in split_keywords(i.get("technologies", ""))
    ]
    found = technologies + found + _candidates_from_offer("\n".join([*bullets, summary]))
    seen: set[str] = set()
    for skill in found:
        key = fold(skill)
        if len(skill) < 2 or key in known or key in seen or key in STOPWORDS or key in MONTH_WORDS or skill.isdigit():
            continue
        seen.add(key)
        proposal.changes.append(Change("add", "Habilidades", {"kind": "skill"}, after=skill, editable=False))
    if not proposal.changes:
        proposal.note = (
            "No hemos encontrado habilidades nuevas en tu experiencia. Añade las herramientas y "
            "conocimientos que usas, con los mismos términos que las ofertas."
        )
    return proposal


def _skill_items(data: dict) -> list[tuple[dict, dict, str]]:
    return [
        (s, i, k)
        for s in _sections(data, "skills")
        for i in s.get("items", [])
        for k in split_keywords(i.get("keywords"))
    ]


def _fix_skills_dupes(data: dict) -> Proposal:
    seen: set[str] = set()
    proposal = Proposal(note="Se mantiene la primera aparición de cada habilidad.")
    for section, item, skill in _skill_items(data):
        if fold(skill) in seen:
            proposal.changes.append(
                Change(
                    "remove",
                    section["title"],
                    {"kind": "skill", "section": section["id"], "item": item["id"]},
                    before=skill,
                    editable=False,
                )
            )
        seen.add(fold(skill))
    return proposal


def _fix_skills_many(data: dict) -> Proposal:
    evidence = fold(" ".join(_all_bullets(data) + [s.get("text", "") for s in _sections(data, "summary")]))
    entries = _skill_items(data)
    proposal = Proposal(
        note="Propuesta: quitar las habilidades que no aparecen en ningún logro ni en el perfil. "
        "Conserva las que pida la oferta aunque no las menciones."
    )
    removable = [e for e in entries if fold(e[2]) not in evidence]
    for section, item, skill in removable[: max(0, len(entries) - 25)]:
        proposal.changes.append(
            Change(
                "remove",
                section["title"],
                {"kind": "skill", "section": section["id"], "item": item["id"]},
                before=skill,
                editable=False,
            )
        )
    return proposal


def _fix_languages(lang: str) -> Proposal:
    language, level = ("Español", "Nativo") if lang != "en" else ("English", "Native")
    return Proposal(
        [
            Change(
                "add",
                "Idiomas",
                {"kind": "new_item", "section_type": "languages", "fields": {"language": language, "level": level}},
                after=f"{language} · {level}",
                editable=False,
            )
        ],
        note="Hemos supuesto tu idioma nativo por el idioma del CV. Añade también tu nivel de inglés u "
        "otros idiomas (A1-C2).",
    )


def _text_fields(data: dict):
    """(target, where, value) of every free text in the CV."""
    personal = data.get("personal", {})
    for key in ("full_name", "headline", "location"):
        if personal.get(key):
            yield {"kind": "personal", "field": key}, f"Datos personales · {key}", personal[key]
    for section in data.get("sections", []):
        if section.get("text"):
            for sentence in sentences(section["text"]):
                yield {"kind": "text", "section": section["id"]}, section.get("title", ""), sentence
        for item in section.get("items", []):
            for line in lines(item.get("bullets", "")):
                yield (
                    {"kind": "bullet", "section": section["id"], "item": item["id"]},
                    f"{section.get('title', '')} · {_item_label(section, item)}",
                    line,
                )


def _fix_symbols(data: dict) -> Proposal:
    proposal = Proposal(note="Sin emojis ni iconos: algunos ATS los convierten en caracteres extraños.")
    for target, where, value in _text_fields(data):
        if EMOJI_RE.search(value):
            cleaned = re.sub(r"\s{2,}", " ", EMOJI_RE.sub("", value)).strip()
            proposal.changes.append(Change("modify", where, target, before=value, after=cleaned))
    return proposal


def _fix_sensitive(data: dict, lang: str) -> Proposal:
    proposal = Proposal(
        note="Estos datos no son necesarios y pueden introducir sesgos. Quítalos salvo que la "
        "oferta los pida expresamente."
    )
    words_ = checks.SENSITIVE.get(lang, checks.SENSITIVE["es"])
    for target, where, value in _text_fields(data):
        if any(f" {w}" in f" {fold(value)}" for w in words_):
            op = "remove" if target["kind"] in ("text", "bullet") else "modify"
            proposal.changes.append(Change(op, where, target, before=value, after="" if op == "remove" else value))
    return proposal


def _fix_title(data: dict, section_id: str) -> Proposal:
    section = _section(data, section_id)
    if not section:
        return Proposal()
    standard = SECTION_TYPES[section["type"]]["default_title"]
    return Proposal(
        [
            Change(
                "modify",
                "Título de sección",
                {"kind": "title", "section": section_id},
                before=section.get("title", ""),
                after=standard,
            )
        ],
        note="Un título estándar ayuda a que el ATS reconozca la sección. Puedes escribir otro "
        "título estándar si encaja mejor.",
    )


async def propose(finding: dict, data: dict, lang: str) -> Proposal:
    fid, section_id = finding["id"], finding.get("section", "")
    lang = lang if lang in ("es", "en") else "es"
    suffix = fid.rsplit(":", 1)[-1]
    match fid:
        case "personal:email-format":
            return _fix_email(data, lang)
        case "personal:headline":
            return await _fix_headline(data, lang)
        case "summary:missing":
            return _fix_summary_missing(data, lang, section_id)
        case "summary:short":
            return _fix_summary_short(data, lang, section_id)
        case "summary:long":
            return _fix_summary_long(data, lang, section_id)
        case "summary:cliches":
            return _fix_cliches(data, lang, section_id)
        case "summary:first-person":
            return _fix_first_person(data, lang, section_id)
        case "exp:metrics":
            return await _fix_metrics(data, lang)
        case "exp:order":
            return _fix_order(data)
        case "skills:missing" | "skills:few":
            return await _fix_skills_add(data, lang)
        case "skills:many":
            return _fix_skills_many(data)
        case "skills:dupes":
            return _fix_skills_dupes(data)
        case "languages:missing":
            return _fix_languages(lang)
        case "global:symbols":
            return _fix_symbols(data)
        case "global:sensitive":
            return _fix_sensitive(data, lang)
    if fid.startswith("exp:dates-order:"):
        return _fix_dates_order(data, suffix)
    if fid.startswith("exp:too-many:"):
        return _fix_too_many(data, lang, suffix)
    if fid.startswith("exp:weak:"):
        return await _fix_weak(data, lang, suffix)
    if fid.startswith("exp:long-bullet:"):
        return _fix_long_bullet(data, suffix)
    if fid.startswith("title:"):
        return _fix_title(data, suffix)
    return Proposal(note="Este punto necesita información que solo tú conoces.")


# --- Tailoring a CV to a job offer --------------------------------------------------------------


def _reorder(items: list[str], first: list[str]) -> list[str]:
    """Stable reorder: items that mention any of ``first`` go first."""
    keys = [fold(k) for k in first]
    hits = [i for i in items if any(k in fold(i) for k in keys)]
    return hits + [i for i in items if i not in hits]


def propose_tailoring(data: dict, info, lang: str) -> Proposal:
    """Changes that adapt the CV to an analysed job offer (``offers.OfferInfo``). Nothing is invented:
    missing requirements are offered one by one so the user only adds what is true."""
    es = lang != "en"
    proposal = Proposal(
        ai_used=info.ai_used,
        note=(
            "Revisa cada cambio y aplica solo los que sean ciertos. Al aplicar varios de golpe se guarda antes la "
            "versión actual (puedes recuperarla en «Versión anterior»). Si quieres conservar este CV tal cual, "
            "duplícalo antes desde «Mis CVs»."
        ),
    )
    personal = data.get("personal", {})
    skills = _skills(data)
    offer_terms = info.keywords

    if info.job_title:
        top = [s for s in skills if any(fold(k) == fold(s) for k in info.present)][:3]
        headline = f"{info.job_title} | {', '.join(top)}" if top else info.job_title
        if fold(headline) != fold(personal.get("headline", "")):
            proposal.changes.append(
                Change(
                    "modify" if personal.get("headline") else "add",
                    "Datos personales · Titular",
                    {"kind": "personal", "field": "headline"},
                    before=personal.get("headline", ""),
                    after=headline,
                )
            )
        target, where = _summary_target(data)
        summary = fold(" ".join(s.get("text", "") for s in _sections(data, "summary")))
        if fold(info.job_title) not in summary:
            at = f" en {info.company}" if es and info.company else (f" at {info.company}" if info.company else "")
            sentence = (
                f"Objetivo: incorporarme como {info.job_title}{at}."
                if es
                else f"Goal: joining{at} as {info.job_title}."
            )
            proposal.changes.append(Change("add", where, target, after=sentence))

    for section in _sections(data, "skills"):
        for item in section.get("items", []):
            current = split_keywords(item.get("keywords", ""))
            ordered = _reorder(current, info.present)
            if ordered != current:
                proposal.changes.append(
                    Change(
                        "modify",
                        f"{section['title']} · orden",
                        {
                            "kind": "item",
                            "section": section["id"],
                            "item": item["id"],
                            "fields": {"keywords": ", ".join(ordered)},
                            "expect": {"keywords": item.get("keywords", "")},
                        },
                        before=", ".join(current),
                        after=", ".join(ordered),
                        editable=False,
                    )
                )

    for keyword in info.missing[:10]:
        proposal.changes.append(
            Change("add", "Habilidades (solo si la tienes)", {"kind": "skill"}, after=keyword, editable=False)
        )

    reordered = 0
    for section, item in _experience_items(data):
        rows = lines(item.get("bullets", ""))
        ordered = _reorder(rows, offer_terms)
        if ordered != rows and reordered < 3:
            reordered += 1
            proposal.changes.append(
                Change(
                    "modify",
                    f"{section['title']} · {_item_label(section, item)} · orden de logros",
                    {
                        "kind": "item",
                        "section": section["id"],
                        "item": item["id"],
                        "fields": {"bullets": "\n".join(ordered)},
                        "expect": {"bullets": item.get("bullets", "")},
                    },
                    before="\n".join(rows),
                    after="\n".join(ordered),
                    editable=False,
                )
            )

    if not proposal.changes:
        proposal.note = "Tu CV ya está alineado con esta oferta: no hay cambios que proponer."
    return proposal
