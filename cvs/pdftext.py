"""
PDF to text lines (step 1 of the import, see ``importer``).

This module runs inside short-lived worker processes, so it deliberately
imports nothing heavy: only pypdf (lazily) and the photo extraction. Keeping
the AI and Django stacks out of the workers keeps their memory small.
"""

import io
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from .photos import extract_photo

logger = logging.getLogger(__name__)

MAX_TEXT_CHARS = 200_000  # far more than any CV; caps the work done on hostile PDFs
MAX_LINE_CHARS = 2_000
MAX_PAGES = 10


class ImportError_(Exception):
    """Error shown to the user."""


@dataclass
class PdfContent:
    lines: list[str]
    links: list[str] = field(default_factory=list)
    photo: tuple[bytes, str] | None = None


GAP_RE = re.compile(r" {3,}")


def _find_column(lines: list[str]) -> int | None:
    """Character position where a right column starts, if the page has two columns."""
    content = [ln for ln in lines if ln.strip()]
    if len(content) < 8:
        return None
    width = max(len(ln) for ln in content)
    both: dict[int, int] = {}
    for line in content:
        for match in GAP_RE.finditer(line):
            x = match.end()
            if x < len(line) and line[: match.start()].strip():
                both[x] = both.get(x, 0) + 1
    best = None
    for x in both:
        if not 0.2 * width <= x <= 0.75 * width:
            continue
        # Count neighbours too: layout output jitters by a character or two.
        total = sum(both.get(x + d, 0) for d in (-2, -1, 0, 1, 2))
        right_only = sum(1 for ln in content if abs((len(ln) - len(ln.lstrip())) - x) <= 2)
        if total >= max(4, 0.12 * len(content)) and right_only >= 3 and (best is None or total > best[1]):
            best = (x, total)
    return best[0] if best else None


def _split_at(line: str, column: int) -> tuple[str, str] | None:
    """(left, right) if the line has text in the right column, else None."""
    indent = len(line) - len(line.lstrip())
    if line.strip() and abs(indent - column) <= 2:
        return "", line.strip()
    for match in GAP_RE.finditer(line):
        if abs(match.end() - column) <= 2 and line[: match.start()].strip():
            return line[: match.start()], line[match.end() :]
    return None


def linearize_page(text: str) -> list[str]:
    """Page text (layout mode) to reading-order lines, splitting a two-column region."""
    raw = text.splitlines()
    column = _find_column(raw)
    if column is None:
        return raw
    splits = [_split_at(ln, column) for ln in raw]
    last_right = max(i for i, s in enumerate(splits) if s is not None)
    left, right = [], []
    for line, split in zip(raw[: last_right + 1], splits[: last_right + 1], strict=True):
        if split is None:
            left.append(line)
        else:
            left.append(split[0])
            right.append(split[1])
    return left + right + raw[last_right + 1 :]


def _clean_line(line: str) -> str:
    # NFKC turns ligatures such as "ﬁ" and non-breaking spaces into plain characters.
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", line)).strip()


def _cells(line: str) -> list[str]:
    """Parts of a layout line separated by wide gaps ("Inglés      INTERMEDIO")."""
    return [_clean_line(c) for c in GAP_RE.split(line) if c.strip()]


def extract_pdf(data: bytes) -> PdfContent:
    """Blocking: run it in a thread (see ``aextract_pdf``)."""
    from pypdf import PdfReader, apply_configuration

    if not data.startswith(b"%PDF"):
        raise ImportError_("El archivo no es un PDF.")
    with apply_configuration(**PYPDF_LIMITS):
        return _extract_pdf(data, PdfReader)


# Much stricter than pypdf's defaults (75 MB per stream): a CV never needs more, and it stops
# decompression bombs early.
PYPDF_LIMITS: dict[str, Any] = {
    "maximum_declared_stream_length": 20_000_000,
    "zlib_maximum_output_length": 30_000_000,
    "lzw_maximum_output_length": 30_000_000,
    "run_length_maximum_output_length": 30_000_000,
    "jbig2_maximum_output_length": 30_000_000,
    "brotli_maximum_output_length": 30_000_000,
    "array_based_stream_maximum_output_length": 30_000_000,
    "image_maximum_buffer_size": 30_000_000,
    "stream_decoding_work_maximum_length": 100_000_000,
    "page_tree_maximum_page_entries": 1_000,
    "embedded_files_maximum_count": 0,
}


def _extract_pdf(data: bytes, PdfReader) -> PdfContent:
    from pypdf.errors import LimitReachedError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception:
                raise ImportError_("El PDF está protegido con contraseña.") from None
        if len(reader.pages) > MAX_PAGES:
            raise ImportError_(f"El PDF tiene más de {MAX_PAGES} páginas; no parece un CV.")
        lines: list[str] = []
        links: list[str] = []
        for page in reader.pages:
            try:
                text = page.extract_text(extraction_mode="layout") or ""
            except Exception:  # some fonts break layout mode; plain mode is more tolerant
                text = page.extract_text() or ""
            lines += [line[:MAX_LINE_CHARS] for line in linearize_page(text)]
            if sum(len(line) for line in lines) > MAX_TEXT_CHARS:
                break
            for annot in page.get("/Annots") or []:
                try:
                    uri = annot.get_object().get("/A", {}).get("/URI")
                except Exception:
                    uri = None
                if isinstance(uri, str) and uri not in links:
                    links.append(uri)
        photo = extract_photo(reader)
    except ImportError_:
        raise
    except LimitReachedError as exc:  # decompression bombs and other oversized structures
        logger.warning("PDF rejected by resource limits: %s", exc)
        raise ImportError_("El PDF es demasiado complejo o pesado para importarlo.") from exc
    except Exception as exc:  # a malformed PDF must never become a server error
        logger.info("Unreadable PDF: %s: %s", type(exc).__name__, exc)
        raise ImportError_("No se ha podido leer el PDF. ¿Está dañado?") from exc
    return PdfContent(lines=lines, links=links, photo=photo)
