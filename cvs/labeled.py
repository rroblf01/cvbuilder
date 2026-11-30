"""
"Label: value" CVs (Europass and the classic Spanish format).

    Empresa:   Asesoría Técnica Laboral Cacereña
    Puesto:    Administrativo
    Funciones: Confección de nóminas y seguros sociales.
    Duración:  Del 1/05/2005 a 31/12/2005

Each known label is mapped to a CV field. A record ends when a label of a
field that is already filled appears again (the next "Empresa:" starts the
next job). Lines without a label continue the previous value (wrapped text).
Labels are recognised with a colon ("Puesto: x") or as the first cell of a
layout line ("Estado civil<TAB>Soltero").
"""

import re
from dataclasses import dataclass, field

from .textutils import fold

# folded label -> field, per section kind
LABELS: dict[str, dict[str, str]] = {
    "experience": {
        **dict.fromkeys(
            [
                "empresa",
                "compania",
                "entidad",
                "organizacion",
                "organismo",
                "empleador",
                "company",
                "employer",
                "organisation",
                "organization",
            ],
            "organization",
        ),
        **dict.fromkeys(
            [
                "puesto",
                "cargo",
                "categoria",
                "categoria profesional",
                "ocupacion",
                "puesto desempenado",
                "puesto de trabajo",
                "position",
                "job title",
                "role",
                "title",
            ],
            "role",
        ),
        **dict.fromkeys(
            [
                "funciones",
                "tareas",
                "responsabilidades",
                "logros",
                "descripcion",
                "actividades",
                "funciones desempenadas",
                "duties",
                "responsibilities",
                "achievements",
                "description",
                "main activities and responsibilities",
            ],
            "bullets",
        ),
        **dict.fromkeys(["actividad", "sector", "sector de actividad", "type of business or sector"], "sector"),
        **dict.fromkeys(["duracion", "fechas", "fecha", "periodo", "dates", "period", "from", "desde"], "dates"),
        **dict.fromkeys(["lugar", "localidad", "ciudad", "ubicacion", "location", "city"], "location"),
    },
    "education": {
        **dict.fromkeys(
            [
                "estudios",
                "titulacion",
                "carrera",
                "grado",
                "formacion",
                "degree",
                "qualification",
                "title of qualification awarded",
                "studies",
            ],
            "degree",
        ),
        **dict.fromkeys(["titulo", "titulo obtenido", "certificacion obtenida"], "title"),
        **dict.fromkeys(
            [
                "centro",
                "centro de estudios",
                "universidad",
                "institucion",
                "escuela",
                "colegio",
                "instituto",
                "facultad",
                "school",
                "university",
                "institution",
                "name and type of organisation providing education and training",
            ],
            "institution",
        ),
        **dict.fromkeys(["fechas", "fecha", "duracion", "periodo", "dates", "period", "curso academico"], "dates"),
        **dict.fromkeys(["nota", "nota media", "calificacion", "grade", "especialidad", "mencion"], "detail"),
        **dict.fromkeys(["lugar", "localidad", "ciudad", "location", "city"], "location"),
    },
    "certifications": {
        **dict.fromkeys(
            [
                "curso",
                "certificado",
                "certificacion",
                "nombre del curso",
                "titulo",
                "denominacion",
                "course",
                "certificate",
                "certification",
                "name",
            ],
            "name",
        ),
        **dict.fromkeys(
            [
                "entidad",
                "organismo",
                "impartido por",
                "emitido por",
                "expedido por",
                "centro",
                "organizador",
                "issuer",
                "issued by",
                "provider",
                "institution",
            ],
            "issuer",
        ),
        **dict.fromkeys(["fechas", "fecha", "periodo", "dates", "date"], "dates"),
        **dict.fromkeys(
            ["no de horas", "n de horas", "numero de horas", "horas", "duracion", "hours", "duration"], "hours"
        ),
    },
    "projects": {
        **dict.fromkeys(["proyecto", "nombre", "titulo", "project", "name", "title"], "name"),
        **dict.fromkeys(["descripcion", "funciones", "tareas", "description"], "bullets"),
        **dict.fromkeys(["fechas", "fecha", "duracion", "periodo", "dates"], "dates"),
        **dict.fromkeys(["enlace", "url", "web", "link"], "url"),
        **dict.fromkeys(["tecnologias", "herramientas", "technologies", "tools"], "technologies"),
    },
    "languages": {
        **dict.fromkeys(["idioma", "lengua", "language"], "language"),
        **dict.fromkeys(["nivel", "level", "nivel de dominio"], "level"),
        **dict.fromkeys(["titulo", "certificado", "certificate"], "certificate"),
    },
    "personal": {
        **dict.fromkeys(
            ["nombre", "nombre y apellidos", "apellidos y nombre", "nombre completo", "name", "full name"], "full_name"
        ),
        **dict.fromkeys(["e-mail", "email", "correo", "correo electronico", "mail"], "email"),
        **dict.fromkeys(
            [
                "telefono",
                "telefono de contacto",
                "telefono movil",
                "movil",
                "telefono fijo",
                "phone",
                "mobile",
                "telephone",
            ],
            "phone",
        ),
        **dict.fromkeys(["direccion", "domicilio", "calle", "calle no piso", "calle n piso", "address"], "address"),
        **dict.fromkeys(
            [
                "codigo postal - ciudad",
                "codigo postal ciudad",
                "localidad",
                "ciudad",
                "poblacion",
                "residencia",
                "city",
                "location",
            ],
            "location",
        ),
        **dict.fromkeys(["web", "pagina web", "linkedin", "github", "portfolio", "website"], "link"),
        # Personal data that should not be in a CV (bias): recognised so it is dropped, never imported.
        **dict.fromkeys(
            [
                "lugar y fecha de nacimiento",
                "fecha de nacimiento",
                "lugar de nacimiento",
                "edad",
                "estado civil",
                "dni",
                "nie",
                "nacionalidad",
                "sexo",
                "permiso de conducir",
                "date of birth",
                "nationality",
                "marital status",
                "gender",
            ],
            "sensitive",
        ),
    },
}

# Fields that may span several lines: unlabeled lines are appended to them.
MULTILINE = {
    "bullets",
    "sector",
    "name",
    "issuer",
    "degree",
    "title",
    "institution",
    "level",
    "detail",
    "address",
    "certificate",
    "technologies",
}


def normalize_label(text: str) -> str:
    text = fold(text).replace("nº", "no").replace("n.º", "no").replace("°", "o")
    text = re.sub(r"[.:]+$", "", text.strip()).replace(",", " ")
    text = re.sub(r"[–—]", "-", text)
    text = re.sub(r"\s*-\s*", " - ", text)
    return re.sub(r"\s+", " ", text).strip()


def split_label(line: str, kind: str) -> tuple[str, str] | None:
    """(field, value) when the line starts with a known label of ``kind``."""
    labels = LABELS.get(kind, {})
    candidates = []
    if "\t" in line:
        head, _, rest = line.partition("\t")
        candidates.append((head, rest.replace("\t", " ")))
    flat = line.replace("\t", " ")
    if ":" in flat[:50]:
        head, _, rest = flat.partition(":")
        candidates.append((head, rest))
    for head, rest in candidates:
        key = normalize_label(head)
        if key in labels:
            return labels[key], rest.strip()
    return None


def looks_labeled(lines: list[str], kind: str) -> bool:
    return sum(1 for line in lines if split_label(line, kind)) >= 2


@dataclass
class Record:
    fields: dict[str, list[str]] = field(default_factory=dict)

    def add(self, name: str, value: str) -> None:
        self.fields.setdefault(name, [])
        if value:
            self.fields[name].append(value)

    def get(self, name: str, sep: str = " ") -> str:
        return sep.join(self.fields.get(name, [])).strip()


def parse_records(lines: list[str], kind: str) -> tuple[list[Record], list[str]]:
    """Records of a labeled section plus the lines that came before the first label."""
    records: list[Record] = []
    preamble: list[str] = []
    current: Record | None = None
    last_field = ""
    for line in lines:
        if not line.strip() or line == "\x00skills":
            continue
        labeled = split_label(line, kind)
        if labeled:
            name, value = labeled
            if current is None or (name in current.fields and name not in ("bullets",)):
                current = Record()
                records.append(current)
            current.add(name, value)
            last_field = name
        elif current is not None and last_field in MULTILINE:
            current.add(last_field, line.replace("\t", " ").strip())
        elif current is not None:
            current.add("extra", line.replace("\t", " ").strip())
        else:
            preamble.append(line.replace("\t", " ").strip())
    return records, preamble


# --- Dates ------------------------------------------------------------------------------------------

DMY_RE = re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})\b")
MY_RE = re.compile(r"\b(\d{1,2})[/.-](\d{4})\b")
YEAR_RANGE_RE = re.compile(r"\b((?:19|20)\d{2})\s*[/–—-]\s*((?:19|20)\d{2})\b")
YEAR_RE = re.compile(r"\b((?:19|20)\d{2})\b")
PRESENT_RE = re.compile(r"\b(actualidad|actualmente|hoy|presente|la fecha|present|now|current|today)\b", re.IGNORECASE)


def parse_dates(text: str, month_name_parser) -> tuple[str, str, bool]:
    """(start, end, current) from things like 'Del 1/05/2005 a 31/12/2005', '2002/2004', 'jun 2020 - hoy'."""
    text = text or ""
    found: list[tuple[int, str]] = []
    for m in DMY_RE.finditer(text):
        month = int(m.group(2))
        if 1 <= month <= 12:
            found.append((m.start(), f"{m.group(3)}-{month:02d}"))
    covered = [m.span() for m in DMY_RE.finditer(text)]
    for m in MY_RE.finditer(text):
        if any(a <= m.start() < b for a, b in covered):
            continue
        month = int(m.group(1))
        if 1 <= month <= 12:
            found.append((m.start(), f"{m.group(2)}-{month:02d}"))
    if not found:
        named = month_name_parser(text)
        found.extend(named)
    if not found:
        if m := YEAR_RANGE_RE.search(text):
            return f"{m.group(1)}-01", f"{m.group(2)}-12", False
        years = [m for m in YEAR_RE.finditer(text)]
        found = [(m.start(), f"{m.group(1)}-01") for m in years]
        if len(found) >= 2:
            found[1] = (found[1][0], f"{found[1][1][:4]}-12")
    found.sort()
    start = found[0][1] if found else ""
    end = found[1][1] if len(found) > 1 else ""
    current = bool(PRESENT_RE.search(text)) and not end
    return start, end, current
