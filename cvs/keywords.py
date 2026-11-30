"""
Deterministic keyword matching between a CV and a job offer.

ATS and AI screening tools score how well the CV covers the terms of the
offer. The AI extractor finds the requirements; this module adds candidates
that can be spotted with simple rules (technologies, acronyms, proper nouns)
and checks which of them appear in the CV.
"""

import re

from .textutils import fold, words

STOPWORDS = set(
    """
a al algo ante antes como con contra cual cuando de del desde donde durante e el ella ellas ellos en entre
era es esta este esto estos esta están ha han hasta hay la las le les lo los mas más me mi mucho muy nos o
os otra otro para pero por porque que quien se ser si sin sobre su sus tambien también te tiene tienen
todo tu un una uno unos y ya
buscamos ofrecemos valorable valoraremos requisitos imprescindible deseable experiencia años ano años
empresa equipo puesto trabajo funciones perfil candidato candidata persona personas incorporacion
conocimientos manejo nivel minimo mínimo alto alta buen buena capacidad zona horario contrato jornada
salario somos nuestro nuestra nuestros nuestras te tu tus
the and or of to in for with on at by an be is are as we you our your will from this that have has
looking required requirements nice plus years experience team role job company work knowledge strong good
""".split()
)


def _candidates_from_offer(offer: str) -> list[str]:
    """Technologies, acronyms and capitalised terms written in the offer."""
    found: list[str] = []
    # ":" does not end a sentence: "Requisitos: Python, ..." keeps "Python" as a mid-sentence term.
    for sentence in re.split(r"[.\n!?;]", offer):
        tokens = words(sentence)
        for idx, tok in enumerate(tokens):
            clean = tok.strip(".")
            if len(clean) < 2 or fold(clean) in STOPWORDS:
                continue
            is_acronym = clean.isupper() and len(clean) <= 6
            has_symbol = bool(re.search(r"[0-9+#]", clean)) and not clean.isdigit()
            is_proper = clean[0].isupper() and idx > 0
            if is_acronym or has_symbol or is_proper:
                found.append(clean)
    return found


def merge_keywords(ai_keywords: list[str], offer: str, limit: int = 30) -> list[str]:
    seen: set[str] = set()
    merged: list[str] = []
    for keyword in [*ai_keywords, *_candidates_from_offer(offer)]:
        key = fold(keyword).strip()
        if not key or key in seen or key in STOPWORDS:
            continue
        seen.add(key)
        merged.append(keyword.strip())
    return merged[:limit]


def contains(haystack_folded: str, keyword: str) -> bool:
    key = fold(keyword).strip()
    if not key:
        return False
    pattern = r"(?<![\w+#])" + re.escape(key) + r"(?![\w+#])"
    return re.search(pattern, haystack_folded) is not None


def match(cv_text: str, keywords: list[str]) -> dict:
    folded = fold(cv_text)
    present = [k for k in keywords if contains(folded, k)]
    missing = [k for k in keywords if k not in present]
    coverage = round(100 * len(present) / len(keywords)) if keywords else 0
    return {"present": present, "missing": missing, "coverage": coverage}
