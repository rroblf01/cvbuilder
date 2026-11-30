"""
Rule based review of a CV.

These checks are instant and deterministic. They run on every autosave and
produce a list of recommendations the user may follow or dismiss. They focus
on what matters when the first reader is an ATS or an AI screening tool.
"""

import re
from collections import Counter
from dataclasses import asdict, dataclass

from .structures import STANDARD_TITLES
from .textutils import (
    EMAIL_RE,
    EMOJI_RE,
    cv_plain_text,
    fold,
    has_number,
    lines,
    section_has_content,
    split_keywords,
    words,
)

HIGH, MEDIUM, LOW = "high", "medium", "low"
MAX_SKILLS_CHECKED = 100  # bounds the "skills not shown in the experience" check
PENALTY = {HIGH: 15, MEDIUM: 6, LOW: 2}

WEAK_OPENERS = {
    "es": [
        "me encargaba",
        "me encargue",
        "encargado de",
        "encargada de",
        "responsable de",
        "era responsable",
        "ayudaba",
        "ayude a",
        "participe en",
        "participaba",
        "tareas de",
        "funciones de",
        "colabore en",
        "colaboraba",
        "hacia ",
        "estaba a cargo",
        "trabaje en",
        "trabajaba en",
        "realizaba",
    ],
    "en": [
        "responsible for",
        "in charge of",
        "helped",
        "assisted",
        "worked on",
        "duties included",
        "tasks included",
        "participated in",
        "involved in",
    ],
}
CLICHES = {
    "es": [
        "proactivo",
        "proactiva",
        "dinamico",
        "dinamica",
        "trabajador",
        "trabajadora",
        "responsable",
        "orientado a resultados",
        "orientada a resultados",
        "apasionado",
        "apasionada",
        "motivado",
        "motivada",
        "capacidad de trabajo en equipo",
        "don de gentes",
        "polivalente",
        "resolutivo",
        "resolutiva",
        "ganas de aprender",
        "perfeccionista",
    ],
    "en": [
        "hard-working",
        "hardworking",
        "team player",
        "results-driven",
        "results oriented",
        "passionate",
        "motivated",
        "detail-oriented",
        "go-getter",
        "self-starter",
        "dynamic",
        "synergy",
        "think outside the box",
    ],
}
SENSITIVE = {
    "es": [
        "fecha de nacimiento",
        "estado civil",
        "dni",
        "nie",
        "nacionalidad",
        "soltero",
        "soltera",
        "casado",
        "casada",
        "hijos",
        "religion",
        "edad:",
    ],
    "en": ["date of birth", "marital status", "nationality", "religion", "married", "single", "age:"],
}
FIRST_PERSON = {"es": ["yo ", "mi ", "me "], "en": ["i ", "my ", "me "]}


@dataclass
class Finding:
    id: str
    level: str
    title: str
    detail: str
    section: str = ""


def _filled_items(section: dict) -> list[dict]:
    return [
        i for i in section.get("items", []) if any(isinstance(v, str) and v.strip() for k, v in i.items() if k != "id")
    ]


def run_checks(data: dict, lang: str = "es") -> list[Finding]:
    lang = lang if lang in WEAK_OPENERS else "es"
    out: list[Finding] = []
    add = lambda *a, **kw: out.append(Finding(*a, **kw))  # noqa: E731

    personal = data.get("personal", {})
    sections = [s for s in data.get("sections", []) if not s.get("hidden")]
    by_type: dict[str, list[dict]] = {}
    for s in sections:
        by_type.setdefault(s["type"], []).append(s)

    # --- Contact data -----------------------------------------------------
    if not personal.get("full_name", "").strip():
        add(
            "personal:name",
            HIGH,
            "Falta tu nombre",
            "Tu nombre completo debe ser lo primero del CV, en texto normal (no en una imagen).",
            "personal",
        )
    email = personal.get("email", "").strip()
    if not email:
        add(
            "personal:email",
            HIGH,
            "Falta el email",
            "Sin un email de contacto el reclutador (o el ATS) no puede responderte.",
            "personal",
        )
    elif not EMAIL_RE.match(email):
        add("personal:email-format", HIGH, "El email no parece válido", f"Revisa «{email}».", "personal")
    if not personal.get("phone", "").strip():
        add(
            "personal:phone",
            MEDIUM,
            "Falta el teléfono",
            "Incluye el teléfono con prefijo internacional si aplicas fuera de tu país (+34 ...).",
            "personal",
        )
    if not personal.get("headline", "").strip():
        add(
            "personal:headline",
            MEDIUM,
            "Añade un titular con tu puesto objetivo",
            "Una línea como «Desarrolladora backend Python | APIs y datos». Los ATS y las IAs de cribado "
            "lo usan para clasificar tu perfil.",
            "personal",
        )
    if not personal.get("location", "").strip():
        add(
            "personal:location",
            LOW,
            "Indica tu ubicación",
            "Ciudad y país (y si buscas remoto). Muchos filtros automáticos criban por ubicación.",
            "personal",
        )
    if not any("linkedin" in fold(link.get("url", "")) for link in personal.get("links", [])):
        add(
            "personal:linkedin",
            LOW,
            "Añade tu LinkedIn",
            "Los reclutadores y las herramientas de IA contrastan el CV con tu perfil público. "
            "Mantén ambos coherentes.",
            "personal",
        )

    # --- Summary ------------------------------------------------------------
    summaries = by_type.get("summary", [])
    summary_text = " ".join(s.get("text", "") for s in summaries).strip()
    if not summary_text:
        add(
            "summary:missing",
            MEDIUM,
            "Escribe un perfil profesional",
            "3-4 frases con tu puesto, años de experiencia, especialidad y un logro. Es lo que más pesa "
            "cuando una IA resume tu candidatura.",
            summaries[0]["id"] if summaries else "",
        )
    else:
        sid = summaries[0]["id"]
        n = len(words(summary_text))
        if n < 25:
            add(
                "summary:short",
                MEDIUM,
                "El perfil es demasiado corto",
                f"Tiene {n} palabras. Apunta a 40-90: rol, especialidad, sector y un resultado concreto.",
                sid,
            )
        elif n > 130:
            add(
                "summary:long",
                LOW,
                "El perfil es demasiado largo",
                f"Tiene {n} palabras. Por encima de ~100 se lee en diagonal; deja lo esencial.",
                sid,
            )
        folded = fold(summary_text)
        found = [c for c in CLICHES[lang] if re.search(rf"\b{re.escape(c)}\b", folded)]
        if found:
            add(
                "summary:cliches",
                LOW,
                "Sustituye adjetivos genéricos por pruebas",
                "Palabras como «" + "», «".join(found[:4]) + "» no aportan a un filtro automático. "
                "Demuéstralas con un dato o un logro.",
                sid,
            )
        if f" {FIRST_PERSON[lang][0]}" in f" {folded} ":
            add(
                "summary:first-person",
                LOW,
                "Evita la primera persona",
                "En un CV se omite el «yo»: «Ingeniera con 5 años...» en lugar de «Yo soy ingeniera...».",
                sid,
            )

    # --- Experience -----------------------------------------------------------
    experiences = by_type.get("experience", [])
    exp_items = [(s, i) for s in experiences for i in _filled_items(s)]
    if not exp_items and "projects" not in by_type:
        add(
            "experience:missing",
            MEDIUM,
            "Añade experiencia",
            "Si no tienes experiencia laboral, incluye prácticas, voluntariado o proyectos.",
        )
    all_bullets: list[str] = []
    for section, item in exp_items:
        sid, iid = section["id"], item["id"]
        label = item.get("role") or item.get("organization") or "una experiencia"
        if not item.get("role", "").strip() or not item.get("organization", "").strip():
            add(
                f"exp:incomplete:{iid}",
                MEDIUM,
                f"Completa puesto y empresa en «{label}»",
                "Los ATS extraen puesto y empresa de cada experiencia; si faltan, la entrada se pierde.",
                sid,
            )
        if not item.get("start"):
            add(
                f"exp:dates:{iid}",
                MEDIUM,
                f"Faltan fechas en «{label}»",
                "Indica al menos mes y año de inicio. Las IAs de cribado calculan tus años de experiencia con ellas.",
                sid,
            )
        elif item.get("end") and not item.get("current") and item["end"] < item["start"]:
            add(
                f"exp:dates-order:{iid}",
                HIGH,
                f"Fechas incoherentes en «{label}»",
                "La fecha de fin es anterior a la de inicio.",
                sid,
            )
        bullets = lines(item.get("bullets", ""))
        all_bullets += bullets
        if not bullets:
            add(
                f"exp:bullets:{iid}",
                MEDIUM,
                f"Describe tus logros en «{label}»",
                "Añade 3-5 líneas con lo que conseguiste. Sin descripción, el puesto apenas puntúa.",
                sid,
            )
            continue
        if len(bullets) > 8:
            add(
                f"exp:too-many:{iid}",
                LOW,
                f"Demasiadas líneas en «{label}»",
                f"Hay {len(bullets)}. Quédate con las 4-6 más relevantes para el puesto al que aplicas.",
                sid,
            )
        weak = [b for b in bullets if any(fold(b).startswith(w) for w in WEAK_OPENERS[lang])]
        if weak:
            add(
                f"exp:weak:{iid}",
                LOW,
                f"Empieza con verbos de acción en «{label}»",
                f"«{weak[0][:70]}» describe una tarea. Prueba con un verbo en pasado: "
                "Lideré, Reduje, Aumenté, Implanté, Automaticé...",
                sid,
            )
        long_ones = [b for b in bullets if len(words(b)) > 35]
        if long_ones:
            add(
                f"exp:long-bullet:{iid}",
                LOW,
                f"Líneas demasiado largas en «{label}»",
                "Cada logro debería caber en 1-2 líneas (menos de 30 palabras).",
                sid,
            )

    if all_bullets:
        with_numbers = sum(1 for b in all_bullets if has_number(b))
        ratio = with_numbers / len(all_bullets)
        if ratio < 0.3:
            add(
                "exp:metrics",
                MEDIUM,
                "Cuantifica tus logros",
                f"Solo {with_numbers} de {len(all_bullets)} líneas tienen cifras. Porcentajes, importes, plazos o "
                "volúmenes hacen tus logros verificables para personas y modelos de IA.",
                experiences[0]["id"] if experiences else "",
            )

    starts = [str(i["start"]) for _, i in exp_items if i.get("start")]
    if len(starts) > 1 and starts != sorted(starts, reverse=True):
        add(
            "exp:order",
            LOW,
            "Ordena la experiencia de más reciente a más antigua",
            "Es el orden que esperan los ATS y los reclutadores. Puedes arrastrar las entradas con ↑ ↓.",
            experiences[0]["id"] if experiences else "",
        )

    # --- Education --------------------------------------------------------------
    if not any(_filled_items(s) for s in by_type.get("education", [])):
        add(
            "education:missing",
            LOW,
            "Añade tu formación",
            "Muchos filtros automáticos comprueban la titulación requerida en la oferta.",
        )

    # --- Skills -------------------------------------------------------------------
    skills_sections = by_type.get("skills", [])
    skills = [k for s in skills_sections for i in s.get("items", []) for k in split_keywords(i.get("keywords", ""))]
    if not skills:
        add(
            "skills:missing",
            HIGH,
            "Añade una sección de habilidades",
            "Es donde los ATS buscan las palabras clave de la oferta. Escríbelas igual que en la oferta "
            "(«Excel», «SAP», «Python», «Atención al cliente»).",
            skills_sections[0]["id"] if skills_sections else "",
        )
    else:
        sid = skills_sections[0]["id"]
        if len(skills) < 6:
            add(
                "skills:few",
                LOW,
                "Amplía tus habilidades",
                f"Tienes {len(skills)}. Entre 8 y 20 habilidades relevantes suele funcionar mejor.",
                sid,
            )
        elif len(skills) > 40:
            add(
                "skills:many",
                LOW,
                "Demasiadas habilidades",
                f"Tienes {len(skills)}. Una lista enorme parece relleno de palabras clave; prioriza.",
                sid,
            )
        dupes = [k for k, c in Counter(fold(s) for s in skills).items() if c > 1]
        if dupes:
            add("skills:dupes", LOW, "Habilidades repetidas", "Repetidas: " + ", ".join(dupes[:5]) + ".", sid)
        if all_bullets:
            technologies = [i.get("technologies", "") for s in sections for i in s.get("items", [])]
            evidence = fold(" ".join(all_bullets + technologies + [summary_text]))
            unproven = [s for s in skills[:MAX_SKILLS_CHECKED] if len(s) > 1 and fold(s) not in evidence]
            if len(unproven) > len(skills) * 0.6 and len(skills) >= 4:
                add(
                    "skills:unproven",
                    LOW,
                    "Demuestra tus habilidades en la experiencia",
                    "Habilidades como «" + "», «".join(unproven[:4]) + "» no aparecen en ninguna experiencia. "
                    "Las IAs de cribado valoran más una habilidad usada en un logro que una lista suelta.",
                    sid,
                )

    if not any(_filled_items(s) for s in by_type.get("languages", [])):
        add(
            "languages:missing",
            LOW,
            "Indica tus idiomas",
            "Aunque solo sea tu idioma nativo y el nivel de inglés (A1-C2).",
        )

    # --- Global -------------------------------------------------------------------
    text = cv_plain_text(data)
    total = len(words(text))
    if 0 < total < 180:
        add(
            "global:short",
            MEDIUM,
            "El CV tiene poco contenido",
            f"Unas {total} palabras. Con menos de ~250 los sistemas de cribado tienen poca información.",
        )
    elif total > 1100:
        add(
            "global:long",
            LOW,
            "El CV es largo",
            f"Unas {total} palabras (más de 2 páginas). Recorta lo que no aporte al puesto objetivo.",
        )
    if EMOJI_RE.search(text):
        add(
            "global:symbols",
            LOW,
            "Evita emojis e iconos",
            "Muchos ATS los convierten en caracteres extraños o los descartan junto al texto de alrededor.",
        )
    folded_text = fold(text)
    sensitive = [w for w in SENSITIVE[lang] if f" {w}" in f" {folded_text}"]
    if sensitive:
        add(
            "global:sensitive",
            MEDIUM,
            "Elimina datos personales innecesarios",
            "Datos como «" + "», «".join(sensitive[:3]) + "» no son necesarios y pueden introducir sesgos "
            "en el cribado (humano o automático).",
        )
    for section in sections:
        if not section_has_content(section):
            continue
        title = fold(section.get("title", "")).strip(" :")
        if title and title not in STANDARD_TITLES:
            add(
                f"title:{section['id']}",
                LOW,
                f"Título de sección poco estándar: «{section['title']}»",
                "Los ATS reconocen títulos como «Experiencia», «Formación» o «Habilidades». Los títulos "
                "creativos pueden hacer que la sección no se interprete.",
                section["id"],
            )

    return out


GUIDE = [
    (
        "guide:tailor",
        "Adapta el CV a cada oferta",
        "Duplica el CV y ajusta titular, perfil y habilidades usando los términos exactos de la oferta. "
        "Las IAs de cribado comparan tu CV con la descripción del puesto.",
    ),
    (
        "guide:simple-format",
        "Formato simple, una columna",
        "Sin tablas, columnas, cuadros de texto ni gráficos de nivel. Este editor ya genera ese formato.",
    ),
    (
        "guide:pdf-text",
        "Envía un PDF con texto seleccionable",
        "Usa «Imprimir / PDF». Nunca envíes un CV escaneado o exportado como imagen.",
    ),
    (
        "guide:acronyms",
        "Escribe siglas y nombre completo",
        "«Gestión de proyectos (PMP)», «Search Engine Optimization (SEO)»: así coincides con ambas búsquedas.",
    ),
    (
        "guide:results",
        "Logros con la fórmula acción + resultado + cifra",
        "«Reduje un 30% el tiempo de entrega automatizando X». Es lo que mejor puntúan los modelos de IA.",
    ),
    (
        "guide:honest",
        "No rellenes con palabras clave ocultas",
        "Texto en blanco o listas infladas se detectan y suelen descartar la candidatura. Sé honesto.",
    ),
    (
        "guide:consistency",
        "Coherencia con LinkedIn y otras webs",
        "Fechas, puestos y empresas deben coincidir: las herramientas de IA cruzan fuentes.",
    ),
    (
        "guide:ai-written",
        "Si usas IA para redactar, revisa y personaliza",
        "Textos genéricos generados por IA son fáciles de detectar y se parecen a los de cientos de candidatos.",
    ),
    ("guide:filename", "Nombre de archivo profesional", "Por ejemplo «Nombre-Apellido-CV-Puesto.pdf»."),
    (
        "guide:photo",
        "Foto: depende del país y del sector",
        "En España es habitual; en EE. UU., Reino Unido o Canadá se desaconseja para evitar sesgos y muchas empresas "
        "descartan CVs con foto. Si la pones, que sea profesional, de frente y con fondo neutro.",
    ),
    (
        "guide:recent",
        "Prioriza los últimos 10-15 años",
        "La experiencia antigua o irrelevante resta espacio a lo que el filtro busca.",
    ),
]


def guide_findings() -> list[Finding]:
    return [Finding(gid, "tip", title, detail) for gid, title, detail in GUIDE]


def review(data: dict, lang: str = "es") -> dict:
    from .fixes import is_fixable

    """Findings plus a 0-100 readiness score (dismissed findings don't count)."""
    dismissed = set(data.get("dismissed", []))
    findings = run_checks(data, lang)
    score = 100
    for f in findings:
        if f.id not in dismissed:
            score -= PENALTY[f.level]
    return {
        "score": max(0, min(100, score)),
        "findings": [asdict(f) | {"dismissed": f.id in dismissed, "fixable": is_fixable(f.id)} for f in findings],
        "guide": [asdict(f) | {"dismissed": f.id in dismissed} for f in guide_findings()],
    }


def all_ids(data: dict, lang: str = "es") -> set[str]:
    """Ids of the current findings and of the guide (used to prune the dismissed list)."""
    return {f.id for f in run_checks(data, lang)} | {gid for gid, _, _ in GUIDE}
