"""
Turn the parsed PDF into CV data: the jobs for the model before, and the assembly after its answers.
"""

import re

from .. import labeled
from ..structures import DEFAULT_DESIGN, SECTION_TYPES, empty_item, new_section
from ..textutils import EMAIL_RE, fold, words
from .entries import (
    attach_logo,
    choose,
    entry_text,
    fallback_entries,
    item_from_loose_entry,
    item_from_record,
    pick_line,
    record_text,
    technologies,
)
from .parsing import (
    INSTITUTION_WORDS,
    ISSUER_RE,
    PHONE_RE,
    ROLE_WORDS,
    URL_RE,
    Block,
    Entry,
    ParsedCV,
    heading_kind,
    is_list_line,
    join_wrapped,
    labeled_list,
    link_label,
    list_items,
    paragraphs,
    parse_languages,
    skills_from_paragraphs,
    smart_case,
    split_entries,
    to_bullets,
)
from .state import LABELED_KINDS, ImportReport, Prepared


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


def prepare(parsed: ParsedCV) -> Prepared:
    """CPU work before the AI calls: header candidates, dated or labeled entries and the extraction jobs."""
    top = _top_candidates(parsed)
    fallback = fallback_entries(parsed)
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
            text = record_text(record)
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
        text = entry_text(entry)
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


def assemble(parsed: ParsedCV, prepared: Prepared, ai_answer: dict, report: ImportReport) -> dict:
    top, dated = prepared.top, prepared.dated
    # --- Personal data ---
    name = prepared.personal.get("full_name") or pick_line(ai_answer.get(("name", id(None))), top)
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
    headline = pick_line(ai_answer.get(("headline", id(None))), top)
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
        "full_name": smart_case(name or "")[:200],
        "headline": smart_case(headline or "")[:200],
        "email": prepared.personal.get("email") or (parsed.emails[0] if parsed.emails else ""),
        "phone": prepared.personal.get("phone") or (parsed.phones[0] if parsed.phones else ""),
        "location": (labeled_location or location)[:200],
        "links": [{"label": link_label(u), "url": u} for u in parsed.links],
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
                item = item_from_record(kind, record, ai_answer)
                if item is not None:
                    prepared.sources[item["id"]] = record_text(record)
                    if kind != "languages":
                        attach_logo(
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
            skills += skills_from_paragraphs(block.lines)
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
            section["items"] += parse_languages(block.lines)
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
                role = choose(header, ai_answer.get(("role", id(entry))), ROLE_WORDS)
                others = [h for h in header if h != role]
                item.update(
                    role=role,
                    organization=" · ".join(others)[:200],
                    bullets="\n".join(bullets),
                    technologies=technologies(entry),
                )
                if entry.extra:
                    item["location"] = entry.extra[0][:200]
            elif kind == "education":
                institution_first = [h for h in header if INSTITUTION_WORDS.search(h)]
                degree = choose(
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
                    technologies=technologies(entry),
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
                    technologies=technologies(entry),
                )
            else:  # custom
                item.update(
                    title=(header[0] if header else "")[:200],
                    subtitle=" · ".join(header[1:])[:200],
                    bullets="\n".join(bullets),
                )
            attach_logo(item, entry.header, parsed, report)
            prepared.sources[item["id"]] = entry_text(entry)
            section["items"].append(item)
        loose = [ln.replace("\t", " ") for ln in preamble if ln != "\x00skills"]
        if not entries and loose:
            # No dates: keep the text so nothing is lost (certifications/projects/custom as one entry per line).
            if kind == "custom":
                item = empty_item(kind)
                item["bullets"] = "\n".join(to_bullets(loose, limit=15) or loose[:15])
                section["items"].append(item)
            elif kind in ("certifications", "projects"):
                for line in join_wrapped(loose)[:20]:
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
            built = item_from_loose_entry(entry, ai_answer)
            if built is None:
                continue
            kind, item = built
            skills += entry.skills
            attach_logo(item, entry.header, parsed, report)
            prepared.sources[item["id"]] = entry_text(entry)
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
