"""
Deterministic conversion of CV line openers into action verbs.

"programaba en Python..."        -> "Programé en Python..."
"Gestión de redes sociales"      -> "Gestioné redes sociales"
"Responsable del mantenimiento"  -> "Gestioné el mantenimiento"

Small language models are poor at Spanish conjugation, so this part is done
with rules and the model only has to add the result of the action.
"""

import re

from .textutils import fold

# Spanish irregular preterites (first person) for imperfect forms.
ES_IRREGULAR_IMPERFECT = {
    "hacia": "hice",
    "tenia": "tuve",
    "mantenia": "mantuve",
    "obtenia": "obtuve",
    "ponia": "puse",
    "decia": "dije",
    "traducia": "traduje",
    "producia": "produje",
    "conducia": "conduje",
    "reducia": "reduje",
    "introducia": "introduje",
    "proponia": "propuse",
    "componia": "compuse",
    "disponia": "dispuse",
    "iba": "fui",
    "era": "fui",
    "estaba": "estuve",
    "daba": "di",
    "veia": "vi",
    "sabia": "supe",
    "podia": "pude",
    "queria": "quise",
    "venia": "vine",
    "traia": "traje",
    "andaba": "anduve",
    "contribuia": "contribuí",
    "construia": "construí",
    "distribuia": "distribuí",
    "incluia": "incluí",
}

# Nouns that open many CV lines ("Gestión de...") and their action verb.
ES_NOUN_OPENERS = {
    "gestion": "Gestioné",
    "desarrollo": "Desarrollé",
    "diseno": "Diseñé",
    "implantacion": "Implanté",
    "implementacion": "Implementé",
    "coordinacion": "Coordiné",
    "elaboracion": "Elaboré",
    "analisis": "Analicé",
    "creacion": "Creé",
    "organizacion": "Organicé",
    "supervision": "Supervisé",
    "planificacion": "Planifiqué",
    "control": "Controlé",
    "administracion": "Administré",
    "redaccion": "Redacté",
    "preparacion": "Preparé",
    "instalacion": "Instalé",
    "mantenimiento": "Realicé el mantenimiento",
    "atencion": "Atendí",
    "venta": "Vendí",
    "ventas": "Gestioné las ventas",
    "seguimiento": "Hice el seguimiento",
    "formacion": "Formé",
    "direccion": "Dirigí",
    "optimizacion": "Optimicé",
    "automatizacion": "Automaticé",
    "migracion": "Migré",
    "negociacion": "Negocié",
    "captacion": "Capté",
    "realizacion": "Realicé",
    "soporte": "Di soporte",
    "programacion": "Programé",
    "configuracion": "Configuré",
    "revision": "Revisé",
    "documentacion": "Documenté",
    "mejora": "Mejoré",
    "liderazgo": "Lideré",
    "evaluacion": "Evalué",
    "investigacion": "Investigué",
    "traduccion": "Traduje",
    "facturacion": "Gestioné la facturación",
    "contabilidad": "Llevé la contabilidad",
    "atencion al cliente": "Atendí a los clientes",
}

# Weak openers replaced as a whole (folded text -> replacement).
ES_PHRASES = [
    (
        r"^(?:yo )?(?:me encargaba|me encargue|estaba encargad[oa]|era encargad[oa]|encargad[oa]) de(l)? ",
        "Gestioné {art}",
    ),
    (r"^(?:yo )?(?:era |fui |como )?responsable de(l)? ", "Gestioné {art}"),
    (r"^(?:yo )?(?:estaba|estuve) a cargo de(l)? ", "Dirigí {art}"),
    (r"^(?:tareas|funciones) de ", "Realicé tareas de "),
    (r"^(?:participaba|participe|participacion) en ", "Participé en "),
    (r"^(?:ayudaba|ayude|ayuda) (?:a|en) ", "Apoyé "),
    (r"^(?:colaboraba|colabore|colaboracion) (?:en|con) ", "Colaboré en "),
]

EN_PHRASES = [
    (r"^(?:i was |was )?responsible for (?:managing |handling )?", "Managed "),
    (r"^(?:i was |was )?in charge of ", "Led "),
    (r"^duties included |^tasks included ", "Handled "),
    (r"^(?:helped|assisted) (?:with |to )?", "Supported "),
    (r"^worked on ", "Delivered "),
    (r"^participated in |^involved in ", "Contributed to "),
]


def _capitalize(text: str) -> str:
    return text[:1].upper() + text[1:] if text else text


def _es_preterite(word: str) -> str | None:
    """Imperfect (programaba, atendía) -> first person preterite (programé, atendí)."""
    low = word.lower()
    key = fold(low)
    if key in ES_IRREGULAR_IMPERFECT:
        return ES_IRREGULAR_IMPERFECT[key]
    if key.endswith("aba") and len(key) > 4:
        stem = low[:-3]
        if stem.endswith("c"):
            return stem[:-1] + "qué"
        if stem.endswith("g"):
            return stem + "ué"
        if stem.endswith("z"):
            return stem[:-1] + "cé"
        return stem + "é"
    if low.endswith("ía") and len(low) > 4:
        return low[:-2] + "í"
    return None


# Common nouns/adjectives that look like infinitives.
NOT_INFINITIVES = {
    "taller",
    "lugar",
    "hogar",
    "mujer",
    "poder",
    "alquiler",
    "militar",
    "escolar",
    "familiar",
    "particular",
    "popular",
    "auxiliar",
    "titular",
    "regular",
    "similar",
    "nivel",
    "placer",
    "deber",
    "bienestar",
    "solar",
    "celular",
    "molecular",
    "vehicular",
    "ser",
}


def _es_infinitive_preterite(word: str) -> str | None:
    """atender -> atendí, gestionar -> gestioné, buscar -> busqué."""
    low = word.lower()
    if len(low) < 4 or not low.isalpha() or fold(low) in NOT_INFINITIVES:
        return None
    if low.endswith("ar"):
        stem = low[:-2]
        if stem.endswith("c"):
            return stem[:-1] + "qué"
        if stem.endswith("g"):
            return stem + "ué"
        if stem.endswith("z"):
            return stem[:-1] + "cé"
        return stem + "é"
    if low.endswith(("er", "ir")):
        irregular = {
            "hacer": "hice",
            "tener": "tuve",
            "mantener": "mantuve",
            "obtener": "obtuve",
            "poner": "puse",
            "reducir": "reduje",
            "producir": "produje",
            "conducir": "conduje",
            "traducir": "traduje",
            "introducir": "introduje",
            "proponer": "propuse",
            "dar": "di",
        }
        return irregular.get(low, low[:-2] + "í")
    return None


def _replace_prefix(line: str, match: re.Match, replacement: str) -> str:
    """Replace the matched (folded) prefix in the original line, preserving the rest."""
    rest = line[match.end() :]
    article = ""
    if "{art}" in replacement:
        article = "el " if match.groups() and match.group(1) else ""
    return replacement.replace("{art}", article) + rest


def to_action_line(line: str, lang: str = "es") -> str:
    """Return the line starting with an action verb when a rule applies, else the line unchanged."""
    line = line.strip()
    if not line:
        return line
    folded = fold(line)
    if lang == "en":
        for pattern, replacement in EN_PHRASES:
            match = re.match(pattern, folded)
            if match:
                return _capitalize(_replace_prefix(line, match, replacement))
        return line

    for pattern, replacement in ES_PHRASES:
        match = re.match(pattern, folded)
        if match:
            following, _, tail = line[match.end() :].partition(" ")
            infinitive = _es_infinitive_preterite(following)
            if infinitive and not (match.groups() and match.group(1)):
                return _capitalize(f"{infinitive} {tail}".strip())
            return _capitalize(_replace_prefix(line, match, replacement))

    first, _, rest = line.partition(" ")
    first_folded = fold(first)
    # Multi-word openers first ("Atención al cliente...").
    for key, verb in ES_NOUN_OPENERS.items():
        if " " in key:
            prefix = " ".join(line.split()[: len(key.split())])
            if fold(prefix) == key:
                return verb + line[len(prefix) :]
    if first_folded in ES_NOUN_OPENERS:
        verb = ES_NOUN_OPENERS[first_folded]
        rest = re.sub(
            r"^(?:de|del|a|al)\s+", lambda m: "el " if m.group(0).startswith("del") else "", rest, flags=re.IGNORECASE
        )
        return f"{verb} {rest}".strip()
    preterite = _es_preterite(first)
    if preterite:
        return _capitalize(f"{preterite} {rest}".strip())
    return _capitalize(line)
