"""Helpers to present CV data (dates, plain text export)."""

from datetime import date

from django.utils import timezone

from .structures import DATED_TYPES
from .textutils import lines, section_has_content, split_keywords

MONTHS = {
    "es": ["ene.", "feb.", "mar.", "abr.", "may.", "jun.", "jul.", "ago.", "sept.", "oct.", "nov.", "dic."],
    "en": ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
}
PRESENT = {"es": "actualidad", "en": "present"}


def format_month(value: str, lang: str = "es") -> str:
    if not value or len(value) != 7:
        return ""
    year, month = value.split("-")
    return f"{MONTHS.get(lang, MONTHS['es'])[int(month) - 1]} {year}"


def date_range(item: dict, lang: str = "es") -> str:
    start = format_month(item.get("start", ""), lang)
    end = PRESENT.get(lang, "actualidad") if item.get("current") else format_month(item.get("end", ""), lang)
    if start and end:
        return f"{start} – {end}"
    return start or end


def months_between(start: str, end: str) -> int:
    """Months from start to end, both included ('2020-06'..'2022-02' -> 21), like LinkedIn counts them."""
    (y1, m1), (y2, m2) = (map(int, start.split("-")), map(int, end.split("-")))
    return (y2 - y1) * 12 + (m2 - m1) + 1


def duration(item: dict, lang: str = "es", today: date | None = None) -> str:
    """'4 años y 5 meses' for an item with a start date and an end date (or still current)."""
    start = item.get("start", "")
    if not start:
        return ""
    if item.get("current"):
        today = today or timezone.localdate()
        end = f"{today.year}-{today.month:02d}"
    else:
        end = item.get("end", "")
    if not end or end < start:
        return ""
    months = months_between(start, end)
    years, rest = divmod(months, 12)
    if lang == "en":
        parts = [
            f"{years} yr{'s' if years != 1 else ''}" if years else "",
            f"{rest} mo{'s' if rest != 1 else ''}" if rest else "",
        ]
        return " ".join(p for p in parts if p)
    parts = [
        f"{years} año{'s' if years != 1 else ''}" if years else "",
        f"{rest} mes{'es' if rest != 1 else ''}" if rest else "",
    ]
    return " y ".join(p for p in parts if p)


def item_heading(section_type: str, item: dict) -> tuple[str, str]:
    """Main line and secondary line of an item, per section type."""
    match section_type:
        case "experience":
            return item.get("role", ""), item.get("organization", "")
        case "education":
            return item.get("degree", ""), item.get("institution", "")
        case "projects":
            return item.get("name", ""), ""
        case "certifications":
            return item.get("name", ""), item.get("issuer", "")
        case "custom":
            return item.get("title", ""), item.get("subtitle", "")
    return "", ""


def plain_text(data: dict, lang: str = "es") -> str:
    """The CV as plain text: roughly what an ATS extracts from the PDF."""
    out: list[str] = []
    p = data.get("personal", {})
    out += [p.get("full_name", "").upper(), p.get("headline", "")]
    contact = [p.get(k, "") for k in ("email", "phone", "location")]
    contact += [link.get("url", "") for link in p.get("links", [])]
    out.append(" | ".join(c for c in contact if c))
    for section in data.get("sections", []):
        if section.get("hidden") or not section_has_content(section):
            continue
        out += ["", section.get("title", "").upper(), "-" * len(section.get("title", ""))]
        if section["type"] == "summary":
            out.append(section.get("text", "").strip())
            continue
        for item in section.get("items", []):
            if section["type"] == "skills":
                if item.get("keywords"):
                    label = f"{item['name']}: " if item.get("name") else ""
                    out.append(label + ", ".join(split_keywords(item["keywords"])))
                continue
            if section["type"] == "languages":
                if item.get("language"):
                    out.append(" - ".join(x for x in (item.get("language"), item.get("level")) if x))
                continue
            main, secondary = item_heading(section["type"], item)
            header = ", ".join(x for x in (main, secondary, item.get("location", "")) if x)
            dates = date_range(item, lang)
            if section["type"] in DATED_TYPES and (length := duration(item, lang)):
                dates = f"{dates}, {length}" if dates else length
            if header or dates:
                out.append(f"{header} ({dates})" if dates else header)
            if item.get("url"):
                out.append(item["url"])
            out += [f"- {b}" for b in lines(item.get("bullets", ""))]
            if item.get("technologies"):
                label = "Technologies" if lang == "en" else "Tecnologías"
                out.append(f"{label}: {', '.join(split_keywords(item['technologies']))}")
    return "\n".join(out).strip() + "\n"
