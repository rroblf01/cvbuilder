"""Shared test data: minimal PDFs and sample CV text."""

from django.contrib.auth import get_user_model

User = get_user_model()


def gradient_pixels(width: int, height: int) -> bytes:
    """RGB pixels with many intermediate tones (looks like a photo to the extractor)."""
    return bytes(
        (x * 2 + y) % 256 if c == 0 else (y * 2) % 200 + 30 if c == 1 else 120
        for y in range(height)
        for x in range(width)
        for c in range(3)
    )


def make_pdf(
    lines: list[str], image: tuple[int, int, bytes] | None = None, draw_at: tuple[int, int, int, int] | None = None
) -> bytes:
    """Minimal one-page PDF with the given lines (Helvetica, WinAnsi) and optional RGB image, for import tests."""

    def esc(text: str) -> str:
        return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    ops = [f"q {draw_at[2]} 0 0 {draw_at[3]} {draw_at[0]} {draw_at[1]} cm /Im1 Do Q"] if draw_at and image else []
    ops += ["BT", "/F1 10 Tf", "12 TL", "50 800 Td"]
    for line in lines:
        ops.append(f"({esc(line)}) Tj T*")
    ops.append("ET")
    stream = "\n".join(ops).encode("cp1252")
    xobject = b" /XObject << /Im1 6 0 R >>" if image else b""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 5 0 R >>"
        + xobject
        + b" >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    ]
    if image:
        import zlib

        width, height, pixels = image
        data = zlib.compress(pixels)
        objects.append(
            f"<< /Type /XObject /Subtype /Image /Width {width} /Height {height} /ColorSpace /DeviceRGB "
            f"/BitsPerComponent 8 /Filter /FlateDecode /Length {len(data)} >>\nstream\n".encode()
            + data
            + b"\nendstream"
        )
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


SAMPLE_CV_LINES = [
    "Laura Martín Gómez",
    "Desarrolladora Backend",
    "laura@example.com | +34 600 123 456 | Valencia, España",
    "linkedin.com/in/lauramartin",
    "PERFIL",
    "Desarrolladora backend con 6 años de experiencia en Python y Django para el sector fintech.",
    "EXPERIENCIA",
    "Acme Fintech",
    "Senior Backend Developer",
    "mar 2021 - actualidad",
    "- Reduje la latencia de la API un 40% migrando a Redis.",
    "- Lideré un equipo de 4 personas.",
    "Startup SL",
    "Programadora junior",
    "01/2018 - 02/2021",
    "- Desarrollé la API de pagos con Django.",
    "FORMACIÓN",
    "Grado en Ingeniería Informática",
    "Universidad de Valencia",
    "2013 - 2017",
    "HABILIDADES",
    "Python, Django, PostgreSQL, Docker",
    "IDIOMAS",
    "Inglés - C1",
    "Español - Nativo",
]


LABELED_CV_LINES = [
    "Ejemplo de un Curriculum Vitae",
    "Datos personales",
    "Nombre y apellidos: Ana López Martín",
    "Fecha de nacimiento: 1/01/1990",
    "Estado civil: Soltera",
    "e-mail: ana.lopez@example.com",
    "Experiencia profesional",
    "Empresa: Acme Asesores",
    "Puesto: Contable",
    "Funciones: Contabilidad y cierres fiscales.",
    "Duración: Del 1/03/2018 a 30/06/2020",
    "Empresa: Beta Consultores",
    "Puesto: Responsable de nóminas",
    "Duración: Desde 1/07/2020 hasta la actualidad",
    "Formación académica",
    "Fechas: 2010/2014",
    "Estudios: Grado en ADE",
    "Centro: Universidad de Sevilla",
    "Conocimientos de idiomas",
    "Idioma: Inglés",
    "Nivel: C1",
    "Fecha",
    "25 de noviembre de 2006",
]


UNKNOWN_FORMAT_LINES = [
    "María Sánchez Ruiz",
    "maria.sanchez@example.com  ·  600 123 456  ·  Málaga",
    "Me gusta trabajar de cara al público y aprendo rápido. Busco un puesto estable",
    "en hostelería o turismo donde pueda crecer profesionalmente.",
    "2019 - 2023",
    "Camarera en Restaurante El Puerto, Málaga",
    "Atención a mesas, gestión de reservas y cobro en caja.",
    "Formé a cuatro compañeros nuevos durante la temporada alta.",
    "2017 - 2019",
    "Recepcionista en Hotel Miramar",
    "Check-in y check-out de clientes, atención telefónica en inglés.",
    "2013 - 2017",
    "Grado en Turismo, Universidad de Málaga",
]
