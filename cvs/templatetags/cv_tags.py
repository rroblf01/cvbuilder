from django import template

from cvs import render
from cvs.textutils import lines, section_has_content, split_keywords

register = template.Library()


@register.filter
def as_lines(value):
    return lines(value)


@register.filter
def as_keywords(value):
    return split_keywords(value)


@register.simple_tag
def date_range(item, lang="es"):
    return render.date_range(item, lang)


@register.simple_tag
def duration(item, lang="es"):
    return render.duration(item, lang)


@register.simple_tag
def item_heading(section_type, item):
    return render.item_heading(section_type, item)


@register.filter
def has_content(section):
    return section_has_content(section)


@register.simple_tag
def design_classes(data):
    """CSS classes for the chosen theme and accent (validated values, with defaults for old CVs)."""
    from cvs.structures import ACCENTS, DEFAULT_DESIGN, THEMES

    design = (data or {}).get("design") or {}
    theme = design.get("theme") if design.get("theme") in THEMES else DEFAULT_DESIGN["theme"]
    accent = design.get("accent") if design.get("accent") in ACCENTS else DEFAULT_DESIGN["accent"]
    return f"theme-{theme} accent-{accent}"


@register.simple_tag
def design_theme(data):
    from cvs.structures import DEFAULT_DESIGN, THEMES

    theme = ((data or {}).get("design") or {}).get("theme")
    return theme if theme in THEMES else DEFAULT_DESIGN["theme"]


SIDE_TYPES = ("languages",)
TOP_TYPES = ("summary", "skills")


@register.simple_tag
def sidebar_layout(sections):
    """Visible sections split for the sidebar theme: side column, top-right column and full-width rest."""
    visible = [s for s in sections or [] if not s.get("hidden") and section_has_content(s)]
    return {
        "side": [s for s in visible if s.get("type") in SIDE_TYPES],
        "top": [s for s in visible if s.get("type") in TOP_TYPES],
        "rest": [s for s in visible if s.get("type") not in SIDE_TYPES + TOP_TYPES],
    }


LEVELS = [
    (("c2", "nativo", "nativa", "native", "bilingue", "bilingüe", "bilingual", "lengua materna"), 5),
    (("c1", "avanzado", "avanzada", "advanced", "fluido", "fluida", "fluent", "proficient", "alto", "alta"), 4),
    (("b2", "intermedio alto", "upper intermediate", "profesional", "professional"), 3),
    (("b1", "intermedio", "intermedia", "intermediate", "medio", "media"), 3),
    (("a2", "elementary", "basico", "básico", "basica", "básica", "basic", "bajo"), 2),
    (("a1", "beginner", "principiante"), 1),
]


@register.filter
def level_score(level):
    """1-5 for the decorative level bars ("C1" -> 4, "Intermedio" -> 3); 0 when unknown."""
    from cvs.textutils import fold

    text = fold(level or "")
    for words, score in LEVELS:
        if any(w in text for w in words):
            return score
    return 0


@register.filter
def get_item(mapping, key):
    """``mapping[key]`` for templates (None when missing)."""
    return (mapping or {}).get(key)
