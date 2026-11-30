"""Helpers to present CV data (dates, plain text export)."""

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
            if header or dates:
                out.append(f"{header} ({dates})" if dates else header)
            if item.get("url"):
                out.append(item["url"])
            out += [f"- {b}" for b in lines(item.get("bullets", ""))]
    return "\n".join(out).strip() + "\n"
