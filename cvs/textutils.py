import re
import unicodedata

NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)?\s*%?|\b(?:x\d+|\d+x)\b", re.IGNORECASE)
WORD_RE = re.compile(r"[\wÀ-ÿ+#.]+", re.UNICODE)
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F2FF★☆●◆■►▶✓✔✗✘]")


def fold(text: str) -> str:
    """Lowercase and strip accents, for comparisons."""
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def words(text: str) -> list[str]:
    return WORD_RE.findall(text or "")


def lines(text: str) -> list[str]:
    """Split a multi-line field into clean bullet lines."""
    result = []
    for raw in (text or "").splitlines():
        line = raw.strip().lstrip("-•*·–—").strip()
        if line:
            result.append(line)
    return result


def numbers(text: str) -> set[str]:
    return {re.sub(r"\s+", "", m.group(0)) for m in NUMBER_RE.finditer(text or "")}


def has_number(text: str) -> bool:
    return bool(NUMBER_RE.search(text or ""))


def split_keywords(text: str) -> list[str]:
    return [k.strip() for k in re.split(r"[,;\n·|]", text or "") if k.strip()]


def item_text(item: dict) -> str:
    return " ".join(str(v) for k, v in item.items() if k != "id" and isinstance(v, str) and v)


def cv_plain_text(data: dict) -> str:
    """All visible text of the CV, the way a parser would read it."""
    parts = []
    personal = data.get("personal", {})
    parts += [personal.get(k, "") for k in ("full_name", "headline", "location")]
    for section in data.get("sections", []):
        if section.get("hidden") or not section_has_content(section):
            continue
        parts.append(section.get("title", ""))
        parts.append(section.get("text", ""))
        for item in section.get("items", []):
            parts.append(item_text(item))
    return "\n".join(p for p in parts if p)


def section_has_content(section: dict) -> bool:
    if (section.get("text") or "").strip():
        return True
    return any(isinstance(v, str) and v.strip()
               for item in section.get("items", []) for k, v in item.items() if k != "id")
