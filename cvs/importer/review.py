"""
Checks after assembling: does what was imported make sense?

Fields that are clearly wrong are cleaned up and a second round of small questions fills the empty ones.
"""

import re

from ..textutils import fold, words
from .entries import pick_answer, strip_part
from .parsing import RANGE_RE, ROLE_WORDS, URL_RE
from .state import ImportReport, Prepared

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


def audit(data: dict, prepared: Prepared) -> list[tuple[str, dict, str]]:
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


def apply_repairs(data: dict, repairs: list, answers: list, report: ImportReport) -> None:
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
                org = pick_answer(
                    found.get((org_task, id(item))), text, exclude=(item.get(title_field, ""),), reject=ROLE_WORDS
                )
                # "Camarera en Restaurante El Puerto" was taken as the title: split it.
                if org and fold(org) != fold(item.get(title_field, "")):
                    item[org_field] = org[:200]
                    item[title_field] = strip_part(item.get(title_field, ""), org)
            if not item.get(title_field):
                item[title_field] = pick_answer(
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
