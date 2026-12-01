"""Data shared by the import steps."""

from dataclasses import dataclass, field

from .parsing import Entry


@dataclass
class ImportReport:
    sections: dict[str, int] = field(default_factory=dict)
    ai_used: bool = False
    warnings: list[str] = field(default_factory=list)
    photo: tuple[bytes, str] | None = None
    logos: dict[str, tuple[bytes, str]] = field(default_factory=dict)  # item id -> (image, content type)


LABELED_KINDS = ("experience", "education", "certifications", "projects", "languages")


@dataclass
class Prepared:
    top: list[str]
    dated: list
    labeled: dict  # id(block) -> (records, preamble)
    personal: dict  # field -> value, from "Label: value" personal data
    jobs: list
    # Unknown format (no experience/education heading): (lines before the first date, entries split at dates).
    fallback: tuple[list[str], list[Entry]] | None = None
    sources: dict = field(default_factory=dict)  # item id -> source text (for the checks after assembling)
    asked: set = field(default_factory=set)  # (task, text) already sent to the model
