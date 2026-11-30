"""
Validation of the CV document sent by the editor.

The CV is stored as JSON. Every autosave goes through these models so that
only known fields, bounded sizes and safe URLs reach the database.
"""

import re
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from .structures import ACCENTS, SECTION_TYPES, THEMES, new_id

ShortText = Annotated[str, StringConstraints(strip_whitespace=False, max_length=200)]
LongText = Annotated[str, StringConstraints(max_length=5000)]
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
SAFE_URL_RE = re.compile(r"^(https?://|mailto:)", re.IGNORECASE)


def _clean_url(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    if not SAFE_URL_RE.match(value):
        # Accept "linkedin.com/in/x" style input but never javascript: or data: URLs.
        if re.match(r"^[a-z][a-z0-9+.-]*:", value, re.IGNORECASE):
            return ""
        value = "https://" + value
    return value


class Base(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Link(Base):
    label: ShortText = ""
    url: ShortText = ""

    @field_validator("url")
    @classmethod
    def _url(cls, value: str) -> str:
        return _clean_url(value)


class Personal(Base):
    full_name: ShortText = ""
    headline: ShortText = ""
    email: ShortText = ""
    phone: ShortText = ""
    location: ShortText = ""
    show_photo: bool = True
    links: list[Link] = Field(default_factory=list, max_length=8)


class Item(Base):
    id: Annotated[str, StringConstraints(max_length=32)] = Field(default_factory=new_id)
    # experience / education / generic
    role: ShortText = ""
    organization: ShortText = ""
    degree: ShortText = ""
    institution: ShortText = ""
    location: ShortText = ""
    start: str = ""
    end: str = ""
    current: bool = False
    bullets: LongText = ""
    # skills / projects / certifications / languages / custom
    name: ShortText = ""
    keywords: Annotated[str, StringConstraints(max_length=1000)] = ""
    technologies: Annotated[str, StringConstraints(max_length=600)] = ""
    language: ShortText = ""
    level: ShortText = ""
    url: ShortText = ""
    issuer: ShortText = ""
    title: ShortText = ""
    subtitle: ShortText = ""

    @field_validator("start", "end")
    @classmethod
    def _month(cls, value: str) -> str:
        value = (value or "").strip()
        return value if MONTH_RE.match(value) else ""

    @field_validator("url")
    @classmethod
    def _url(cls, value: str) -> str:
        return _clean_url(value)


class Section(Base):
    id: Annotated[str, StringConstraints(max_length=32)] = Field(default_factory=new_id)
    type: str
    title: ShortText = ""
    hidden: bool = False
    text: LongText = ""
    items: list[Item] = Field(default_factory=list, max_length=50)

    @field_validator("type")
    @classmethod
    def _known_type(cls, value: str) -> str:
        if value not in SECTION_TYPES:
            raise ValueError(f"unknown section type {value!r}")
        return value


class Target(Base):
    offer: Annotated[str, StringConstraints(max_length=15000)] = ""
    letter: Annotated[str, StringConstraints(max_length=8000)] = ""


class Design(Base):
    theme: str = "modern"
    accent: str = "blue"

    @field_validator("theme")
    @classmethod
    def _known_theme(cls, value: str) -> str:
        if value not in THEMES:
            raise ValueError(f"unknown theme {value!r}")
        return value

    @field_validator("accent")
    @classmethod
    def _known_accent(cls, value: str) -> str:
        if value not in ACCENTS:
            raise ValueError(f"unknown accent {value!r}")
        return value


class CVData(Base):
    personal: Personal = Field(default_factory=Personal)
    sections: list[Section] = Field(default_factory=list, max_length=20)
    target: Target = Field(default_factory=Target)
    dismissed: list[Annotated[str, StringConstraints(max_length=80)]] = Field(default_factory=list, max_length=200)

    @field_validator("dismissed", mode="before")
    @classmethod
    def _dismissed(cls, value):
        """Never reject a save because of this list: dedupe it and keep the 200 most recent ids."""
        if not isinstance(value, list):
            return []
        unique = list(dict.fromkeys(v for v in value if isinstance(v, str) and len(v) <= 80))
        return unique[-200:]

    design: Design = Field(default_factory=Design)


class LimitError(ValueError):
    """A whole-CV limit was exceeded (the message is shown to the user)."""


MAX_ITEMS_TOTAL = 200
MAX_SKILLS_TOTAL = 300


def _check_totals(cv: CVData) -> CVData:
    """Whole-CV limits (per-field limits alone would still allow pathological CVs)."""
    from .textutils import split_keywords

    if sum(len(s.items) for s in cv.sections) > MAX_ITEMS_TOTAL:
        raise LimitError(f"El CV no puede tener más de {MAX_ITEMS_TOTAL} entradas.")
    skills = sum(
        len(split_keywords(i.keywords)) + len(split_keywords(i.technologies)) for s in cv.sections for i in s.items
    )
    if skills > MAX_SKILLS_TOTAL:
        raise LimitError(f"El CV no puede tener más de {MAX_SKILLS_TOTAL} habilidades y tecnologías.")
    return cv


def normalize(data: dict) -> dict:
    """Validate and return a clean dict ready to be stored."""
    return _check_totals(CVData.model_validate(data)).model_dump()
