"""PDF import: parser, labeled format, unknown formats and the AI safety nets."""

import json
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse

from .. import ai, importer
from ..models import CV
from ..schema import normalize
from ..structures import empty_item
from .helpers import LABELED_CV_LINES, SAMPLE_CV_LINES, UNKNOWN_FORMAT_LINES, User, make_pdf


class ImporterUnitTests(TestCase):
    def test_parse_month(self):
        self.assertEqual(importer.parse_month("jun 2020"), ("2020-06", False))
        self.assertEqual(importer.parse_month("Septiembre de 2019"), ("2019-09", False))
        self.assertEqual(importer.parse_month("03/2021"), ("2021-03", False))
        self.assertEqual(importer.parse_month("2017", is_end=True), ("2017-12", False))
        self.assertEqual(importer.parse_month("Actualidad"), ("", True))

    def test_headings(self):
        self.assertEqual(importer.heading_kind("EXPERIENCIA/CARRERA"), "experience")
        self.assertEqual(importer.heading_kind("Certiﬁcados"), "certifications")
        self.assertIsNone(importer.heading_kind("proyectos."))
        self.assertIsNone(importer.heading_kind("Experiencia en Python durante 5 años"))

    def test_two_columns_are_linearised(self):
        rows = [
            f"{left:<40}{right}"
            for left, right in [
                ("Ana Pérez", "Perfil"),
                ("CONTACTO", "Ingeniera con 5 años de experiencia en datos."),
                ("ana@mail.com", "Especializada en SQL y Python para retail."),
                ("600 000 000", "Logros"),
                ("Idiomas", "Reduje costes un 10%."),
                ("Inglés C1", "Automaticé informes semanales."),
            ]
        ] + [" " * 40 + "Más texto del perfil en la columna derecha."] * 3
        lines = importer.linearize_page("\n".join(rows))
        cleaned = [ln.strip() for ln in lines if ln.strip()]
        self.assertEqual(cleaned[:6], ["Ana Pérez", "CONTACTO", "ana@mail.com", "600 000 000", "Idiomas", "Inglés C1"])
        self.assertEqual(cleaned[6], "Perfil")

    def test_single_column_is_untouched(self):
        text = "\n".join(["Juan López", "Experiencia", "Camarero en Bar Pepe", "2019 - 2020"] * 3)
        self.assertEqual(importer.linearize_page(text), text.splitlines())


@override_settings(AI_ENABLED=False)
class ImportTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ana", password="clave-segura-123")

    async def test_import_pdf_builds_sections(self):
        data, report = await importer.import_pdf(make_pdf(SAMPLE_CV_LINES))
        clean = normalize(data)
        personal = clean["personal"]
        self.assertEqual(personal["full_name"], "Laura Martín Gómez")
        self.assertEqual(personal["headline"], "Desarrolladora Backend")
        self.assertEqual(personal["email"], "laura@example.com")
        self.assertEqual(personal["phone"], "+34 600 123 456")
        self.assertEqual(personal["links"][0]["url"], "https://linkedin.com/in/lauramartin")
        sections = {s["type"]: s for s in clean["sections"]}
        self.assertIn("fintech", sections["summary"]["text"])
        jobs = sections["experience"]["items"]
        self.assertEqual(
            [(j["role"], j["organization"]) for j in jobs],
            [("Senior Backend Developer", "Acme Fintech"), ("Programadora junior", "Startup SL")],
        )
        self.assertTrue(jobs[0]["current"])
        self.assertEqual((jobs[1]["start"], jobs[1]["end"]), ("2018-01", "2021-02"))
        self.assertEqual(jobs[0]["bullets"].splitlines()[0], "Reduje la latencia de la API un 40% migrando a Redis.")
        education = sections["education"]["items"][0]
        self.assertEqual(
            (education["degree"], education["institution"]),
            ("Grado en Ingeniería Informática", "Universidad de Valencia"),
        )
        self.assertEqual(sections["skills"]["items"][0]["keywords"], "Python, Django, PostgreSQL, Docker")
        self.assertEqual(
            [(ln["language"], ln["level"]) for ln in sections["languages"]["items"]],
            [("Inglés", "C1"), ("Español", "Nativo")],
        )
        self.assertFalse(report.ai_used)

    async def test_rejects_non_pdf_and_empty_pdf(self):
        with self.assertRaises(importer.ImportError_):
            await importer.import_pdf(b"hola")
        with self.assertRaises(importer.ImportError_):
            await importer.import_pdf(make_pdf(["Hola"]))

    async def test_import_view(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        await self.async_client.aforce_login(self.user)
        upload = SimpleUploadedFile("mi-cv.pdf", make_pdf(SAMPLE_CV_LINES), content_type="application/pdf")
        response = await self.async_client.post(reverse("cvs:import"), {"file": upload, "language": "es"})
        cv = await CV.objects.aget(owner=self.user)
        self.assertRedirects(response, reverse("cvs:edit", args=[cv.pk]), fetch_redirect_response=False)
        self.assertEqual(cv.title, "Importado: mi-cv")
        self.assertEqual(cv.data["personal"]["full_name"], "Laura Martín Gómez")

        bad = SimpleUploadedFile("x.pdf", b"not a pdf", content_type="application/pdf")
        response = await self.async_client.post(reverse("cvs:import"), {"file": bad})
        self.assertRedirects(response, reverse("cvs:list"), fetch_redirect_response=False)
        self.assertEqual(await CV.objects.filter(owner=self.user).acount(), 1)


@override_settings(AI_ENABLED=False)
class MaliciousPdfTests(TestCase):
    async def test_decompression_bomb_is_rejected(self):
        import zlib

        bomb = zlib.compress(b" " * 40_000_000, 9)  # ~40 KB that inflate to 40 MB (limit: 30 MB)
        base = make_pdf(SAMPLE_CV_LINES)
        start = base.index(b"4 0 obj")
        end = base.index(b"endobj", start) + 6
        pdf = (
            base[:start] + b"4 0 obj\n<< /Length " + str(len(bomb)).encode() + b" /Filter /FlateDecode >>\n"
            b"stream\n" + bomb + b"\nendstream\nendobj" + base[end:]
        )
        with self.assertRaisesMessage(importer.ImportError_, "demasiado complejo"):
            await importer.import_pdf(pdf)

    async def test_garbage_is_rejected_without_server_error(self):
        with self.assertRaises(importer.ImportError_):
            await importer.import_pdf(b"%PDF-1.7\n1 0 obj << /Type /Catalog /Pages 9 0 R >> endobj")


class LabeledFormatTests(TestCase):
    def test_parse_records_splits_entries_on_repeated_labels(self):
        from .. import labeled

        records, _ = labeled.parse_records(
            ["Empresa: A", "Puesto: X", "Funciones: uno", "dos (continuación)", "Empresa: B", "Puesto: Y"],
            "experience",
        )
        self.assertEqual([(r.get("organization"), r.get("role")) for r in records], [("A", "X"), ("B", "Y")])
        self.assertEqual(records[0].fields["bullets"], ["uno", "dos (continuación)"])

    def test_labels_as_layout_cells(self):
        from .. import labeled

        self.assertEqual(labeled.split_label("Estado civil\tSoltero", "personal"), ("sensitive", "Soltero"))
        self.assertEqual(labeled.split_label("Calle, nº, piso\tMayor 1", "personal"), ("address", "Mayor 1"))
        self.assertIsNone(labeled.split_label("Me encargué de la contabilidad: cierres", "experience"))

    def test_parse_dates(self):
        from .. import labeled

        def named(text):
            return importer.named_dates(text)

        self.assertEqual(labeled.parse_dates("Del 1/05/2005 a 31/12/2005", named), ("2005-05", "2005-12", False))
        self.assertEqual(labeled.parse_dates("2002/2004", named), ("2002-01", "2004-12", False))
        self.assertEqual(labeled.parse_dates("Desde 03/2021 hasta la actualidad", named), ("2021-03", "", True))
        self.assertEqual(labeled.parse_dates("enero de 2019 - marzo de 2020", named), ("2019-01", "2020-03", False))

    def test_running_headers_and_footers_are_removed(self):
        content = importer.PdfContent(
            lines=[
                "La búsqueda de empleo",
                "Pag. 1 de 2",
                "Experiencia",
                "Tecnologías",
                "Pie común",
                "La búsqueda de empleo",
                "Pag. 2 de 2",
                "Tecnologías",
                "Formación",
                "Tecnologías",
                "Pie común",
            ],
            page_starts=[0, 5],
        )
        kept = importer.strip_page_furniture(content)
        self.assertNotIn("La búsqueda de empleo", kept)
        self.assertNotIn("Pie común", kept)
        self.assertNotIn("Pag. 1 de 2", kept)
        self.assertEqual(kept.count("Tecnologías"), 3)  # also in the middle of a page: a real sub-heading

    @override_settings(AI_ENABLED=False)
    async def test_import_labeled_cv(self):
        data, _ = await importer.import_pdf(make_pdf(LABELED_CV_LINES))
        clean = normalize(data)
        self.assertEqual(clean["personal"]["full_name"], "Ana López Martín")
        self.assertEqual(clean["personal"]["email"], "ana.lopez@example.com")
        text = json.dumps(clean, ensure_ascii=False)
        self.assertNotIn("1990", text)  # birth date and marital status are not imported
        self.assertNotIn("Soltera", text)
        self.assertNotIn("noviembre", text)  # the signature date ("Fecha") is ignored
        sections = {s["type"]: s for s in clean["sections"]}
        jobs = [
            (j["organization"], j["role"], j["start"], j["end"], j["current"]) for j in sections["experience"]["items"]
        ]
        self.assertEqual(
            jobs,
            [
                ("Acme Asesores", "Contable", "2018-03", "2020-06", False),
                ("Beta Consultores", "Responsable de nóminas", "2020-07", "", True),
            ],
        )
        school = sections["education"]["items"][0]
        self.assertEqual(
            (school["degree"], school["institution"], school["start"]),
            ("Grado en ADE", "Universidad de Sevilla", "2010-01"),
        )
        self.assertEqual([(i["language"], i["level"]) for i in sections["languages"]["items"]], [("Inglés", "C1")])

    @override_settings(AI_ENABLED=True)
    async def test_ai_fills_missing_fields_but_never_swaps_them(self):
        lines = [
            "Experiencia profesional",
            "Puesto: Dependienta",
            "Funciones: venta y caja en Zara Gran Vía",
            "Duración: Del 1/03/2018 a 30/06/2019",
            "Puesto: Camarero en Bar Pepe",
            "Duración: 2015 - 2016",
            *SAMPLE_CV_LINES[16:],
        ]

        async def fake_extract(sem, task, text):
            if task == "employer":
                return "Dependienta" if "Dependienta" in text else "Bar Pepe"  # first answer is wrong
            return "NONE"

        with mock.patch.object(ai, "extract", fake_extract):
            data, _ = await importer.import_pdf(make_pdf(SAMPLE_CV_LINES[:6] + lines))
        jobs = next(s for s in data["sections"] if s["type"] == "experience")["items"]
        self.assertEqual([j["organization"] for j in jobs], ["", "Bar Pepe"])  # the job title is rejected


class ImportSafetyNetTests(TestCase):
    """Plan B for unknown formats and the checks after assembling an import."""

    def _sections(self, data):
        return {s["type"]: s for s in data["sections"]}

    @override_settings(AI_ENABLED=False)
    async def test_unknown_format_is_split_at_dates_with_rules_only(self):
        data, report = await importer.import_pdf(make_pdf(UNKNOWN_FORMAT_LINES))
        sections = self._sections(data)
        self.assertNotIn("custom", sections)  # nothing is dumped into «Otros»
        self.assertEqual(
            [(j["role"], j["start"], j["end"]) for j in sections["experience"]["items"]],
            [
                ("Camarera en Restaurante El Puerto, Málaga", "2019-01", "2023-12"),
                ("Recepcionista en Hotel Miramar", "2017-01", "2019-12"),
            ],
        )
        school = sections["education"]["items"][0]
        self.assertEqual((school["degree"], school["institution"]), ("Grado en Turismo", "Universidad de Málaga"))
        self.assertIn("hostelería", sections["summary"]["text"])
        self.assertEqual(data["personal"]["full_name"], "María Sánchez Ruiz")
        self.assertEqual(data["personal"]["location"], "")  # a job line is not a location
        self.assertTrue(any("fechas" in w for w in report.warnings))

    @override_settings(AI_ENABLED=True)
    async def test_unknown_format_with_ai_answers(self):
        answers = {
            ("employer", "Camarera"): "Restaurante El Puerto",
            ("role", "Camarera"): "Camarera",
            ("employer", "Recepcionista"): "Hotel Miramar",
            ("role", "Recepcionista"): "Recepcionista",
            ("school", "Grado"): "Universidad de Málaga",
            ("degree", "Grado"): "Grado en Turismo",
            ("employer", "Grado"): "Universidad de Málaga",  # wrong kind of answer: the rules still win
        }

        async def fake_extract(sem, task, text):
            first = text.split()[0]
            return answers.get((task, first), "NONE")

        with mock.patch.object(ai, "extract", fake_extract):
            data, _ = await importer.import_pdf(make_pdf(UNKNOWN_FORMAT_LINES))
        sections = self._sections(data)
        self.assertEqual(
            [(j["role"], j["organization"]) for j in sections["experience"]["items"]],
            [("Camarera", "Restaurante El Puerto"), ("Recepcionista", "Hotel Miramar")],
        )
        self.assertEqual(len(sections["education"]["items"]), 1)

    def test_audit_moves_nonsense_out_of_the_fields_and_asks_again(self):
        item = empty_item("experience")
        item.update(
            role="Fechas: del 1/05/2005 a 31/12/2005",
            organization="Me encargaba de la contabilidad y de las nóminas de toda la plantilla.",
        )
        data = {"sections": [{"type": "experience", "title": "Experiencia", "items": [item]}]}
        source = "Puesto: Administrativo\nEmpresa: Gestoría López\nFechas: del 1/05/2005 a 31/12/2005"
        prepared = importer.Prepared(top=[], dated=[], labeled={}, personal={}, jobs=[])
        prepared.sources[item["id"]] = source
        jobs = importer.audit(data, prepared)
        self.assertEqual((item["role"], item["organization"]), ("", ""))
        self.assertIn("contabilidad", item["bullets"])  # the sentence is kept as a description
        self.assertEqual(sorted(task for task, _, _ in jobs), ["employer", "role"])

        report = importer.ImportReport()
        found = {"employer": "Administrativo", "role": "Administrativo"}  # the company answer is a job title
        importer.apply_repairs(data, jobs, [found[task] for task, _, _ in jobs], report)
        self.assertEqual((item["role"], item["organization"]), ("Administrativo", ""))
        self.assertTrue(report.warnings)  # still missing the company: the user is told

    def test_repair_splits_role_and_company(self):
        item = empty_item("experience")
        item.update(role="Camarero en Bar Pepe")
        data = {"sections": [{"type": "experience", "title": "Experiencia", "items": [item]}]}
        prepared = importer.Prepared(top=[], dated=[], labeled={}, personal={}, jobs=[])
        prepared.sources[item["id"]] = "Camarero en Bar Pepe\nAtención en barra"
        jobs = importer.audit(data, prepared)
        self.assertEqual([task for task, _, _ in jobs], ["employer"])
        report = importer.ImportReport()
        importer.apply_repairs(data, jobs, ["Bar Pepe"], report)
        self.assertEqual((item["role"], item["organization"]), ("Camarero", "Bar Pepe"))
        self.assertEqual(report.warnings, [])

    def test_questions_are_never_repeated(self):
        item = empty_item("education")
        item.update(degree="Grado en Derecho")
        data = {"sections": [{"type": "education", "title": "Formación", "items": [item]}]}
        prepared = importer.Prepared(top=[], dated=[], labeled={}, personal={}, jobs=[])
        prepared.sources[item["id"]] = "Grado en Derecho"
        prepared.asked.add(("school", "Grado en Derecho"))  # already asked in round 1
        self.assertEqual(importer.audit(data, prepared), [])


class LinkedInFormatTests(TestCase):
    """The layout of LinkedIn's "Save to PDF": side column first, then name and headline, wrapped lines."""

    LINES = (
        "     Contactar",
        "     ana@example.com",
        "     Aptitudes principales",
        "     Gestión de equipos",
        "     Excel avanzado",
        "     Certifications",
        "     Curso Práctico de Bases de Datos",
        "     en AWS",
        "     Ciberseguridad: Criptografía,",
        "     Protección de datos",
        *[""] * 20,  # the side column ends: the main column starts on the same page
        "Ana Torres Gil",
        "Jefa de proyectos",
        "Sevilla y alrededores, España",
        "Extracto",
        "Coordino proyectos de software desde hace diez años con equipos distribuidos.",
        "Experiencia",
        "Globex",
        "Jefa de proyectos",
        "marzo de 2019\xa0-\xa0Present\xa0(5 años)",
        "Sevilla, Andalucía, España",
        "Coordino un equipo de ocho personas y la relación con los clientes.",
        "Educación",
        "Universidad de Sevilla",
        "Grado en Ingeniería, Ingeniería informática\xa0·\xa0(2010\xa0-\xa02014)",
    )

    async def test_linkedin_layout(self):
        content = importer.PdfContent(
            lines=list(self.LINES),
            links=["https://www.linkedin.com/in/anatorres?lipi=urn%3Ali%3Apage&licu=urn%3Ali%3Acontrol"],
            page_starts=[0],
        )
        data, _ = await importer.build_cv_data(importer.parse_lines(content), "es", use_ai=False)
        personal = data["personal"]
        self.assertEqual(
            (personal["full_name"], personal["headline"], personal["location"]),
            ("Ana Torres Gil", "Jefa de proyectos", "Sevilla y alrededores, España"),
        )
        self.assertEqual(personal["links"][0]["url"], "https://www.linkedin.com/in/anatorres")  # no tracking
        sections = {s["type"]: s for s in data["sections"]}
        self.assertEqual(
            [c["name"] for c in sections["certifications"]["items"]],
            ["Curso Práctico de Bases de Datos en AWS", "Ciberseguridad: Criptografía, Protección de datos"],
        )
        self.assertIn("Gestión de equipos", sections["skills"]["items"][0]["keywords"])
        job = sections["experience"]["items"][0]
        self.assertEqual(
            (job["role"], job["organization"], job["location"], job["current"]),
            ("Jefa de proyectos", "Globex", "Sevilla, Andalucía, España", True),
        )
        self.assertTrue(job["bullets"].startswith("Coordino"))
        school = sections["education"]["items"][0]
        self.assertEqual(
            (school["degree"], school["institution"], school["start"]),
            ("Grado en Ingeniería, Ingeniería informática", "Universidad de Sevilla", "2010-01"),
        )
