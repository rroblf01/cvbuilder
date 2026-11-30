from django import template

from cvs import render
from cvs.textutils import lines, split_keywords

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
def item_heading(section_type, item):
    return render.item_heading(section_type, item)
