"""
Build CV items from entries: dated entries, "Label: value" records and the chunks of unknown formats.

Model answers are only used through ``pick_answer``: they must be in the text and must not be the value
of another field of the same entry.
"""

import re

from .. import ai, labeled
from ..structures import empty_item
from ..textutils import fold, words
from .parsing import (
    DEGREE_WORDS,
    EMAIL_FIND_RE,
    INSTITUTION_WORDS,
    PHONE_RE,
    ROLE_WORDS,
    Entry,
    ParsedCV,
    labeled_list,
    named_dates,
    split_entries,
    to_bullets,
)
from .state import ImportReport


def pick_line(answer: str | None, candidates: list[str]) -> str | None:
    """The candidate line the model's answer refers to (grounded), if any."""
    for span in ai.grounded_spans(answer, "\n".join(candidates)):
        key = fold(span)
        for line in candidates:
            if key and (key in fold(line)):
                return line if fold(line) == key else span
    return None


def fallback_entries(parsed: ParsedCV) -> tuple[list[str], list[Entry]] | None:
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


def entry_text(entry: Entry) -> str:
    """What the model reads for one dated entry: its title lines and the start of its description."""
    return "\n".join(entry.header + entry.extra + entry.body[:3])[:600]


def record_text(record: labeled.Record) -> str:
    return "\n".join(" ".join(values) for values in record.fields.values() if values)[:800]


def pick_answer(answer: str | None, text: str, exclude: tuple[str, ...] = (), reject: re.Pattern | None = None) -> str:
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


def item_from_record(kind: str, record: labeled.Record, ai_answer: dict) -> dict | None:
    """A CV item built from a "Label: value" record (AI answers fill the fields the labels did not give)."""
    item = empty_item(kind)
    start, end, current = labeled.parse_dates(record.get("dates"), named_dates)
    text = record_text(record)
    extra = record.fields.get("extra", [])
    if kind == "experience":
        bullets = to_bullets(record.fields.get("bullets", []) + extra) or record.fields.get("bullets", [])
        if record.get("sector"):
            bullets.append(f"Sector: {record.get('sector')}")
        organization = record.get("organization") or pick_answer(
            ai_answer.get(("employer", id(record))), text, exclude=(record.get("role"),), reject=ROLE_WORDS
        )
        role = record.get("role") or pick_answer(
            ai_answer.get(("role", id(record))), text, exclude=(organization, record.get("sector"))
        )
        item.update(
            role=role,
            organization=organization,
            location=record.get("location"),
            bullets="\n".join(bullets),
        )
    elif kind == "education":
        institution = record.get("institution") or pick_answer(
            ai_answer.get(("school", id(record))), text, exclude=(record.get("degree"), record.get("title"))
        )
        degree = (
            record.get("degree")
            or record.get("title")
            or pick_answer(ai_answer.get(("degree", id(record))), text, exclude=(institution,))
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


def strip_part(whole: str, part: str) -> str:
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


def item_from_loose_entry(entry: Entry, ai_answer: dict) -> tuple[str, dict] | None:
    """Plan B: decide whether a dated chunk of an unknown format is a job or studies, and fill its fields.

    The rules (keywords in the title line) weigh more than the model, which only copies spans that are
    checked against the text."""
    text = entry_text(entry)
    title = " · ".join(entry.header)

    def answer(task: str, exclude: tuple[str, ...] = (), reject: re.Pattern | None = None) -> str:
        return pick_answer(ai_answer.get((task, id(entry))), text, exclude=exclude, reject=reject)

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
            role=strip_part(role, employer)[:200],
            organization=employer[:200],
            bullets=bullets,
            technologies=technologies(entry),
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
            degree=strip_part(degree, school)[:200],
            institution=school[:200],
            bullets=bullets,
            technologies=technologies(entry),
        )
    return kind, item


def attach_logo(item: dict, header: list[str], parsed: ParsedCV, report: ImportReport) -> None:
    """Give the entry the logo drawn next to its company / school name (each logo is used once)."""
    names = [fold(line).strip() for line in header if line and len(line.strip()) >= 2]
    names = [n for n in names if n]
    for logo in parsed.logos:
        beside = fold(logo.near_text).strip()
        if any(beside == name or beside.startswith(name) or name.startswith(beside) for name in names if beside):
            report.logos[item["id"]] = (logo.image, logo.content_type)
            parsed.logos.remove(logo)
            return


def technologies(entry: Entry) -> str:
    return ", ".join(dict.fromkeys(t for t in entry.skills if 1 < len(t) <= 40))[:600]


def choose(header: list[str], answer: str | None, keyword_re: re.Pattern | None) -> str:
    """Pick the header line for a role/degree: keywords first, then the AI answer, then the first line."""
    if not header:
        return ""
    if len(header) == 1:
        return header[0]
    if keyword_re:
        matches = [h for h in header if keyword_re.search(h)]
        if len(matches) == 1:
            return matches[0]
    picked = pick_line(answer, header)
    if picked and picked in header:
        return picked
    return header[0]
