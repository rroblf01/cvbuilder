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
