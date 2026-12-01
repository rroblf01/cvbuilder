"""
Section catalogue and starting structures for new CVs.

The editor is generated from this catalogue (it is sent to the browser as
JSON), so adding a new section type only requires describing it here.
"""

import uuid

# Field kinds understood by the editor: text, textarea, month, checkbox, url, lines
TECHNOLOGIES_FIELD = {
    "key": "technologies",
    "label": "Tecnologías y herramientas (separadas por comas)",
    "kind": "text",
    "maxlength": 600,
    "wide": True,
    "placeholder": "Ej. Python, Django, PostgreSQL, Docker, Jira",
}
# Sections whose entries have dates (duration is shown) and a technologies list.
DATED_TYPES = ("experience", "education", "projects")

ITEM_FIELDS: dict[str, list[dict]] = {
    "experience": [
        {"key": "role", "label": "Puesto", "kind": "text", "placeholder": "Ej. Desarrolladora backend"},
        {"key": "organization", "label": "Empresa", "kind": "text", "placeholder": "Ej. Acme S.L."},
        {"key": "location", "label": "Ubicación", "kind": "text", "placeholder": "Ej. Madrid (híbrido)"},
        {"key": "start", "label": "Inicio", "kind": "month"},
        {"key": "end", "label": "Fin", "kind": "month"},
        {"key": "current", "label": "Actualmente aquí", "kind": "checkbox"},
        {
            "key": "bullets",
            "label": "Logros (uno por línea)",
            "kind": "lines",
            "placeholder": "Reduje el tiempo de respuesta de la API un 40% migrando a caché Redis.\n"
            "Lideré un equipo de 4 personas en el lanzamiento de la app móvil.",
        },
        TECHNOLOGIES_FIELD,
    ],
    "education": [
        {"key": "degree", "label": "Titulación", "kind": "text", "placeholder": "Ej. Grado en Ingeniería Informática"},
        {"key": "institution", "label": "Centro", "kind": "text", "placeholder": "Ej. Universidad de Sevilla"},
        {"key": "location", "label": "Ubicación", "kind": "text"},
        {"key": "start", "label": "Inicio", "kind": "month"},
        {"key": "end", "label": "Fin", "kind": "month"},
        {"key": "current", "label": "En curso", "kind": "checkbox"},
        {
            "key": "bullets",
            "label": "Detalles (uno por línea, opcional)",
            "kind": "lines",
            "placeholder": "Trabajo fin de grado: ...\nMatrícula de honor en ...",
        },
        TECHNOLOGIES_FIELD,
    ],
    "skills": [
        {"key": "name", "label": "Categoría", "kind": "text", "placeholder": "Ej. Lenguajes, Herramientas, Gestión"},
        {
            "key": "keywords",
            "label": "Habilidades (separadas por comas)",
            "kind": "text",
            "placeholder": "Python, Django, PostgreSQL, Docker",
        },
    ],
    "languages": [
        {"key": "language", "label": "Idioma", "kind": "text", "placeholder": "Ej. Inglés"},
        {"key": "level", "label": "Nivel", "kind": "text", "placeholder": "Ej. C1 (Cambridge Advanced)"},
    ],
    "projects": [
        {"key": "name", "label": "Proyecto", "kind": "text"},
        {"key": "url", "label": "Enlace", "kind": "url", "placeholder": "https://"},
        {"key": "start", "label": "Inicio", "kind": "month"},
        {"key": "end", "label": "Fin", "kind": "month"},
        {"key": "current", "label": "En curso", "kind": "checkbox"},
        {"key": "bullets", "label": "Descripción (una idea por línea)", "kind": "lines"},
        TECHNOLOGIES_FIELD,
    ],
    "certifications": [
        {"key": "name", "label": "Certificación o curso", "kind": "text"},
        {"key": "issuer", "label": "Entidad", "kind": "text"},
        {"key": "start", "label": "Fecha", "kind": "month"},
        {"key": "url", "label": "Enlace de verificación", "kind": "url", "placeholder": "https://"},
    ],
    "custom": [
        {"key": "title", "label": "Título", "kind": "text"},
        {"key": "subtitle", "label": "Subtítulo", "kind": "text"},
        {"key": "start", "label": "Fecha", "kind": "month"},
        {"key": "bullets", "label": "Detalles (uno por línea)", "kind": "lines"},
    ],
}

SECTION_TYPES: dict[str, dict] = {
    "summary": {
        "label": "Perfil profesional",
        "default_title": "Perfil profesional",
        "kind": "text",
        "help": "3-4 frases: quién eres, en qué eres fuerte y qué buscas. Incluye el puesto objetivo.",
    },
    "experience": {
        "label": "Experiencia",
        "default_title": "Experiencia profesional",
        "kind": "items",
        "help": "De más reciente a más antigua. Describe logros con cifras, no solo tareas.",
    },
    "education": {
        "label": "Formación",
        "default_title": "Formación",
        "kind": "items",
        "help": "Titulaciones oficiales, de más reciente a más antigua.",
    },
    "skills": {
        "label": "Habilidades",
        "default_title": "Habilidades",
        "kind": "items",
        "help": "Agrupa por categorías y usa los mismos términos que las ofertas.",
    },
    "languages": {
        "label": "Idiomas",
        "default_title": "Idiomas",
        "kind": "items",
        "help": "Indica el nivel con el MCER (A1-C2) o un certificado.",
    },
    "projects": {
        "label": "Proyectos",
        "default_title": "Proyectos",
        "kind": "items",
        "help": "Proyectos personales, académicos o de código abierto con resultados.",
    },
    "certifications": {
        "label": "Certificaciones",
        "default_title": "Certificaciones y cursos",
        "kind": "items",
        "help": "Certificaciones relevantes para el puesto, con entidad y fecha.",
    },
    "custom": {
        "label": "Sección libre",
        "default_title": "Otros",
        "kind": "items",
        "help": "Voluntariado, publicaciones, premios... Usa un título estándar.",
    },
}

for _type, _meta in SECTION_TYPES.items():
    _meta["fields"] = ITEM_FIELDS.get(_type, [])

# Section titles that ATS parsers recognise without trouble.
STANDARD_TITLES = {
    "perfil",
    "perfil profesional",
    "resumen",
    "resumen profesional",
    "sobre mi",
    "extracto",
    "experiencia",
    "experiencia profesional",
    "experiencia laboral",
    "practicas",
    "investigacion",
    "formacion",
    "formacion academica",
    "educacion",
    "estudios",
    "habilidades",
    "competencias",
    "aptitudes",
    "conocimientos",
    "habilidades tecnicas",
    "competencias tecnicas",
    "idiomas",
    "proyectos",
    "certificaciones",
    "certificaciones y cursos",
    "cursos",
    "formacion complementaria",
    "voluntariado",
    "publicaciones",
    "premios",
    "premios y reconocimientos",
    "otros",
    "otros datos",
    "summary",
    "profile",
    "professional summary",
    "experience",
    "work experience",
    "professional experience",
    "education",
    "skills",
    "technical skills",
    "languages",
    "projects",
    "certifications",
    "courses",
    "volunteering",
    "volunteer experience",
    "publications",
    "awards",
}

STRUCTURES: dict[str, dict] = {
    "chronological": {
        "label": "Cronológico",
        "description": "El más habitual y el que mejor leen los ATS. Ideal si tienes trayectoria continua.",
        "sections": [
            ("summary", None),
            ("experience", None),
            ("education", None),
            ("skills", None),
            ("languages", None),
        ],
    },
    "skills_first": {
        "label": "Por competencias",
        "description": "Destaca habilidades y proyectos antes que la experiencia. Útil en cambios de sector.",
        "sections": [
            ("summary", None),
            ("skills", "Competencias clave"),
            ("projects", "Proyectos destacados"),
            ("experience", None),
            ("education", None),
            ("languages", None),
        ],
    },
    "first_job": {
        "label": "Primer empleo",
        "description": "Para estudiantes o recién titulados: formación y proyectos primero.",
        "sections": [
            ("summary", None),
            ("education", None),
            ("projects", "Proyectos académicos y personales"),
            ("experience", "Prácticas y voluntariado"),
            ("skills", None),
            ("languages", None),
        ],
    },
    "technical": {
        "label": "Técnico",
        "description": "Perfiles de tecnología o ingeniería: stack visible y certificaciones.",
        "sections": [
            ("summary", None),
            ("skills", "Habilidades técnicas"),
            ("experience", None),
            ("projects", None),
            ("certifications", None),
            ("education", None),
            ("languages", None),
        ],
    },
    "academic": {
        "label": "Académico",
        "description": "Investigación y docencia: formación, publicaciones y proyectos.",
        "sections": [
            ("summary", None),
            ("education", None),
            ("experience", "Experiencia investigadora y docente"),
            ("custom", "Publicaciones"),
            ("projects", "Proyectos de investigación"),
            ("certifications", None),
            ("languages", None),
        ],
    },
}


# Visual themes for the printable CV. All of them keep a single column of real
# text, which is what ATS parsers read reliably.
THEMES: dict[str, dict] = {
    "classic": {"label": "Clásico", "description": "Sobrio y directo. Encaja en cualquier sector."},
    "modern": {"label": "Moderno", "description": "Cabecera de color, línea de tiempo y etiquetas."},
    "elegant": {"label": "Elegante", "description": "Tipografía serif y cabecera centrada."},
    "compact": {"label": "Compacto", "description": "Más contenido por página, para ajustar a una."},
    "sidebar": {
        "label": "Barra lateral",
        "description": "Foto, contacto e idiomas en una columna lateral; experiencia a todo el ancho. Algunos ATS "
        "leen peor las columnas.",
    },
}
# Accent colours (the hex value is only used for the swatches in the editor;
# cv.css defines the same colours as classes because the CSP forbids inline styles).
ACCENTS: dict[str, dict] = {
    "blue": {"label": "Azul", "hex": "#2f5bea"},
    "teal": {"label": "Verde azulado", "hex": "#0f766e"},
    "green": {"label": "Verde", "hex": "#2f7d32"},
    "burgundy": {"label": "Granate", "hex": "#9f1239"},
    "purple": {"label": "Morado", "hex": "#6d28d9"},
    "orange": {"label": "Naranja", "hex": "#c2410c"},
    "graphite": {"label": "Grafito", "hex": "#374151"},
}
DEFAULT_DESIGN = {"theme": "sidebar", "accent": "blue"}


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def empty_item(section_type: str) -> dict:
    item: dict = {"id": new_id()}
    for field in ITEM_FIELDS.get(section_type, []):
        item[field["key"]] = False if field["kind"] == "checkbox" else ""
    return item


def new_section(section_type: str, title: str | None = None) -> dict:
    meta = SECTION_TYPES[section_type]
    section = {"id": new_id(), "type": section_type, "title": title or meta["default_title"]}
    if meta["kind"] == "text":
        section["text"] = ""
    else:
        section["items"] = [empty_item(section_type)]
    return section


def initial_data(structure: str) -> dict:
    spec = STRUCTURES.get(structure) or STRUCTURES["chronological"]
    return {
        "personal": {
            "full_name": "",
            "headline": "",
            "email": "",
            "phone": "",
            "location": "",
            "show_photo": True,
            "links": [],
        },
        "sections": [new_section(section_type, title) for section_type, title in spec["sections"]],
        "target": {"offer": ""},
        "dismissed": [],
        "design": dict(DEFAULT_DESIGN),
    }


def editor_catalog() -> dict:
    """Everything the JS editor needs to build its forms."""
    return {
        "sections": {key: {k: v for k, v in meta.items()} for key, meta in SECTION_TYPES.items()},
        "themes": THEMES,
        "accents": ACCENTS,
    }
