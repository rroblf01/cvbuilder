import json
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from pydantic import ValidationError

from . import ai, checks, fixes, importer, keywords, offers, photos, verbs
from .models import CV
from .schema import normalize
from .structures import STRUCTURES, initial_data

User = get_user_model()


class SchemaTests(TestCase):
    def test_initial_data_is_valid_for_every_structure(self):
        for key in STRUCTURES:
            data = initial_data(key)
            self.assertEqual(normalize(data)["sections"][0]["type"], "summary")

    def test_unsafe_urls_are_removed(self):
        data = initial_data("chronological")
        data["personal"]["links"] = [
            {"label": "x", "url": "javascript:alert(1)"},
            {"label": "li", "url": "linkedin.com/in/ana"},
        ]
        clean = normalize(data)
        self.assertEqual(clean["personal"]["links"][0]["url"], "")
        self.assertEqual(clean["personal"]["links"][1]["url"], "https://linkedin.com/in/ana")

    def test_invalid_months_are_dropped(self):
        data = initial_data("chronological")
        data["sections"][1]["items"][0]["start"] = "2021-13"
        self.assertEqual(normalize(data)["sections"][1]["items"][0]["start"], "")


class ChecksTests(TestCase):
    def test_empty_cv_has_critical_findings(self):
        result = checks.review(initial_data("chronological"))
        ids = {f["id"] for f in result["findings"]}
        self.assertIn("personal:name", ids)
        self.assertIn("skills:missing", ids)
        self.assertLess(result["score"], 50)

    def test_dismissed_findings_do_not_penalise(self):
        data = initial_data("chronological")
        before = checks.review(data)["score"]
        data["dismissed"] = ["personal:name"]
        after = checks.review(data)["score"]
        self.assertEqual(after - before, checks.PENALTY[checks.HIGH])

    def test_weak_openers_and_metrics(self):
        data = initial_data("chronological")
        exp = data["sections"][1]["items"][0]
        exp.update(
            role="Dependienta",
            organization="Tienda",
            start="2020-01",
            bullets="Me encargaba de las ventas\nAtendía clientes",
        )
        ids = {f.id for f in checks.run_checks(data)}
        self.assertIn(f"exp:weak:{exp['id']}", ids)
        self.assertIn("exp:metrics", ids)


class KeywordTests(TestCase):
    def test_match_ignores_accents_and_case(self):
        result = keywords.match("Experiencia con Python y gestión de PostgreSQL", ["python", "Gestion", "AWS"])
        self.assertEqual(result["missing"], ["AWS"])
        self.assertEqual(result["coverage"], 67)

    def test_offer_candidates(self):
        merged = keywords.merge_keywords([], "Buscamos perfil con Python, Django y AWS. Inglés B2.")
        self.assertIn("Django", merged)
        self.assertIn("AWS", merged)


class RewriteValidatorTests(TestCase):
    def test_accepts_result_clause(self):
        self.assertTrue(
            ai.validate_rewrite(
                "Coordiné un equipo de 5 personas",
                "Coordiné un equipo de 5 personas, reduciendo errores un [X]%.",
                "es",
            )
        )

    def test_rejects_lost_numbers_and_invented_facts(self):
        self.assertFalse(
            ai.validate_rewrite("Coordiné un equipo de 5 personas", "Coordiné un equipo de [X] personas.", "es")
        )
        self.assertFalse(
            ai.validate_rewrite(
                "Programé en Python cosas del backend", "Programé APIs en Python con Kubernetes y AWS.", "es"
            )
        )
        self.assertFalse(ai.validate_rewrite("Hice informes", "Hací informes mensuales para la dirección.", "es"))

    def test_rejects_dropped_content(self):
        base = "Los microservicios están desplegados con Kubernetes y usamos Celery junto a RabbitMQ"
        self.assertFalse(
            ai.validate_rewrite(
                base, "Los microservicios están desplegados con Kubernetes, reduciendo el tiempo un [X]%.", "es"
            )
        )
        self.assertTrue(ai.validate_rewrite(base, base + ", reduciendo el tiempo de despliegue un [X]%.", "es"))

    def test_rejects_nonsense_direction(self):
        self.assertFalse(
            ai.validate_rewrite(
                "Gestioné las redes sociales", "Gestioné las redes sociales, reduciendo los seguidores un [X]%.", "es"
            )
        )
        self.assertFalse(
            ai.validate_rewrite("Gestioné los pedidos", "Gestioné los pedidos, aumentando los errores un [X]%.", "es")
        )

    def test_grounding(self):
        self.assertEqual(ai.grounded_spans("Python, Kubernetes", "Programé en Python"), ["Python"])
        self.assertEqual(ai.grounded_spans("NONE", "lo que sea"), [])


class VerbTests(TestCase):
    def test_spanish_openers(self):
        cases = {
            "me encargaba de las ventas de la tienda": "Gestioné las ventas de la tienda",
            "programaba en Python": "Programé en Python",
            "Hacía informes mensuales": "Hice informes mensuales",
            "era responsable de atender a los clientes": "Atendí a los clientes",
            "Gestión de redes sociales": "Gestioné redes sociales",
            "buscaba proveedores": "Busqué proveedores",
            "organizaba eventos": "Organicé eventos",
            "Responsable del taller": "Gestioné el taller",
            "Lideré un equipo": "Lideré un equipo",
        }
        for line, expected in cases.items():
            self.assertEqual(verbs.to_action_line(line), expected)

    def test_english_openers(self):
        self.assertEqual(verbs.to_action_line("responsible for the payroll", "en"), "Managed the payroll")


@override_settings(AI_ENABLED=True)
class ViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ana", password="clave-segura-123")
        self.other = User.objects.create_user("luis", password="clave-segura-123")
        self.cv = CV.build(self.user, "Mi CV", "chronological")
        self.cv.save()

    async def test_login_required(self):
        response = await self.async_client.get(reverse("cvs:list"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("accounts:login"), response["Location"])

    async def test_login_and_list(self):
        response = await self.async_client.post(
            reverse("accounts:login"), {"username": "ana", "password": "clave-segura-123"}
        )
        self.assertEqual(response.status_code, 302)
        response = await self.async_client.get(reverse("cvs:list"))
        self.assertContains(response, "Mi CV")

    async def test_wrong_password(self):
        response = await self.async_client.post(reverse("accounts:login"), {"username": "ana", "password": "nope"})
        self.assertEqual(response.status_code, 400)

    async def test_signup(self):
        response = await self.async_client.post(
            reverse("accounts:signup"),
            {"username": "nueva", "email": "", "password1": "otra-clave-larga-9", "password2": "otra-clave-larga-9"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(await User.objects.filter(username="nueva").aexists())
        await self.async_client.alogout()
        response = await self.async_client.post(
            reverse("accounts:signup"), {"username": "nueva2", "password1": "123", "password2": "123"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(await User.objects.filter(username="nueva2").aexists())

    async def test_create_edit_save_and_conflict(self):
        await self.async_client.aforce_login(self.user)
        response = await self.async_client.post(reverse("cvs:create"), {"structure": "technical", "title": "Tec"})
        cv = await CV.objects.aget(title="Tec")
        self.assertRedirects(response, reverse("cvs:edit", args=[cv.pk]), fetch_redirect_response=False)
        response = await self.async_client.get(reverse("cvs:edit", args=[cv.pk]))
        self.assertEqual(response.status_code, 200)

        data = cv.data
        data["personal"]["full_name"] = "Ana Pérez"
        url = reverse("cvs:save", args=[cv.pk])
        payload = {"version": cv.version, "title": "Tec 2", "language": "es", "data": data}
        response = await self.async_client.post(url, json.dumps(payload), content_type="application/json")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["version"], cv.version + 1)
        self.assertIn("score", body["review"])
        await cv.arefresh_from_db()
        self.assertEqual(cv.data["personal"]["full_name"], "Ana Pérez")
        self.assertEqual(cv.title, "Tec 2")

        # Same (stale) version again -> conflict
        response = await self.async_client.post(url, json.dumps(payload), content_type="application/json")
        self.assertEqual(response.status_code, 409)

    async def test_other_users_cannot_access(self):
        await self.async_client.aforce_login(self.other)
        # Not found (and not revealed): redirected to the home page.
        for name in ("cvs:edit", "cvs:preview", "cvs:text", "cvs:export"):
            response = await self.async_client.get(reverse(name, args=[self.cv.pk]))
            self.assertRedirects(response, "/", fetch_redirect_response=False)
        response = await self.async_client.post(reverse("cvs:delete", args=[self.cv.pk]))
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertTrue(await CV.objects.filter(pk=self.cv.pk).aexists())

    async def test_duplicate_and_delete(self):
        await self.async_client.aforce_login(self.user)
        await self.async_client.post(reverse("cvs:duplicate", args=[self.cv.pk]))
        self.assertEqual(await CV.objects.filter(owner=self.user).acount(), 2)
        await self.async_client.post(reverse("cvs:delete", args=[self.cv.pk]))
        self.assertFalse(await CV.objects.filter(pk=self.cv.pk).aexists())

    async def test_preview_and_text(self):
        await self.async_client.aforce_login(self.user)
        self.cv.data["personal"]["full_name"] = "Ana <b>Pérez</b>"
        await self.cv.asave()
        response = await self.async_client.get(reverse("cvs:preview", args=[self.cv.pk]))
        self.assertContains(response, "Ana &lt;b&gt;Pérez&lt;/b&gt;")
        response = await self.async_client.get(reverse("cvs:text", args=[self.cv.pk]))
        self.assertIn("ANA <B>PÉREZ</B>", response.content.decode())

    async def test_ai_review_with_mocked_model(self):
        await self.async_client.aforce_login(self.user)
        data = self.cv.data
        data["sections"][0]["text"] = "Soy una persona trabajadora que busca trabajo."
        await self.cv.asave()

        async def fake_extract(sem, task, text):
            return "NONE"

        with mock.patch.object(ai, "_extract", fake_extract):
            response = await self.async_client.post(reverse("cvs:ai_review", args=[self.cv.pk]))
        body = response.json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual([f["title"] for f in body["findings"]], ["Tu perfil suena genérico"])

    async def test_offer_match_without_ai(self):
        await self.async_client.aforce_login(self.user)
        self.cv.data["target"]["offer"] = "Buscamos desarrollador con Python, Django y AWS para un proyecto."
        self.cv.data["sections"][3]["items"][0]["keywords"] = "Python, Django"
        await self.cv.asave()
        with mock.patch.object(ai, "extract_keywords", mock.AsyncMock(return_value=[])):
            response = await self.async_client.post(reverse("cvs:ai_offer", args=[self.cv.pk]))
        body = response.json()
        self.assertIn("AWS", body["missing"])
        self.assertIn("Django", body["present"])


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


class DesignTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ana", password="clave-segura-123")
        self.cv = CV.build(self.user, "Mi CV", "chronological")
        self.cv.save()

    def test_new_cvs_use_the_modern_theme(self):
        self.assertEqual(self.cv.data["design"], {"theme": "modern", "accent": "blue"})

    async def test_preview_uses_design_classes(self):
        await self.async_client.aforce_login(self.user)
        self.cv.data["design"] = {"theme": "elegant", "accent": "teal"}
        await self.cv.asave()
        response = await self.async_client.get(reverse("cvs:preview", args=[self.cv.pk]))
        self.assertContains(response, 'class="cv theme-elegant accent-teal"')

    async def test_legacy_cv_without_design_gets_defaults(self):
        await self.async_client.aforce_login(self.user)
        del self.cv.data["design"]
        await self.cv.asave()
        response = await self.async_client.get(reverse("cvs:preview", args=[self.cv.pk]))
        self.assertContains(response, "theme-modern accent-blue")

    async def test_unknown_theme_is_rejected(self):
        await self.async_client.aforce_login(self.user)
        data = dict(self.cv.data, design={"theme": "neon", "accent": "blue"})
        payload = {"version": self.cv.version, "title": "x", "language": "es", "data": data}
        response = await self.async_client.post(
            reverse("cvs:save", args=[self.cv.pk]), json.dumps(payload), content_type="application/json"
        )
        self.assertEqual(response.status_code, 400)


class PhotoTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ana", password="clave-segura-123")
        self.other = User.objects.create_user("luis", password="clave-segura-123")
        self.cv = CV.build(self.user, "Mi CV", "chronological")
        self.cv.save()
        self.png = photos.encode_png(120, 120, 3, gradient_pixels(120, 120))

    def test_png_encoder_and_sniffing(self):
        self.assertEqual(photos.sniff(self.png), "image/png")
        self.assertEqual(photos.sniff(b"\xff\xd8\xff\xe0rest"), "image/jpeg")
        self.assertIsNone(photos.sniff(b"<svg></svg>"))

    def test_downscale(self):
        width, height, pixels = photos.downscale(1300, 1000, 3, bytes(1300 * 1000 * 3))
        self.assertEqual((width, height), (434, 334))
        self.assertEqual(len(pixels), width * height * 3)

    @override_settings(AI_ENABLED=False)
    async def test_import_extracts_photo(self):
        pdf = make_pdf(SAMPLE_CV_LINES, image=(120, 120, gradient_pixels(120, 120)))
        _, report = await importer.import_pdf(pdf)
        assert report.photo is not None
        self.assertEqual(report.photo[1], "image/png")
        self.assertEqual(photos.sniff(report.photo[0]), "image/png")

    @override_settings(AI_ENABLED=False)
    async def test_flat_images_are_not_photos(self):
        flat = bytes([0, 0, 0] * 60 * 120 + [255, 255, 255] * 60 * 120)  # QR-like black and white
        _, report = await importer.import_pdf(make_pdf(SAMPLE_CV_LINES, image=(120, 120, flat)))
        self.assertIsNone(report.photo)

    async def test_upload_serve_and_delete(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        await self.async_client.aforce_login(self.user)
        upload = SimpleUploadedFile("foto.png", self.png, content_type="image/png")
        response = await self.async_client.post(reverse("cvs:photo_upload", args=[self.cv.pk]), {"photo": upload})
        self.assertEqual(response.status_code, 200)
        response = await self.async_client.get(reverse("cvs:photo", args=[self.cv.pk]))
        self.assertEqual((response.status_code, response["Content-Type"]), (200, "image/png"))
        self.assertEqual(response.content, self.png)
        preview = await self.async_client.get(reverse("cvs:preview", args=[self.cv.pk]))
        self.assertContains(preview, 'class="cv-photo"')

        # Hidden with the checkbox
        self.cv.data["personal"]["show_photo"] = False
        await CV.objects.filter(pk=self.cv.pk).aupdate(data=self.cv.data)
        preview = await self.async_client.get(reverse("cvs:preview", args=[self.cv.pk]))
        self.assertNotContains(preview, 'class="cv-photo"')

        await self.async_client.aforce_login(self.other)
        response = await self.async_client.get(reverse("cvs:photo", args=[self.cv.pk]))
        self.assertEqual(response.status_code, 404)

        await self.async_client.aforce_login(self.user)
        await self.async_client.post(reverse("cvs:photo_delete", args=[self.cv.pk]))
        response = await self.async_client.get(reverse("cvs:photo", args=[self.cv.pk]))
        self.assertEqual(response.status_code, 404)

    async def test_rejects_non_images(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        await self.async_client.aforce_login(self.user)
        upload = SimpleUploadedFile("x.svg", b"<svg onload=alert(1)>", content_type="image/svg+xml")
        response = await self.async_client.post(reverse("cvs:photo_upload", args=[self.cv.pk]), {"photo": upload})
        self.assertEqual(response.status_code, 400)

    async def test_duplicate_copies_photo(self):
        await CV.objects.filter(pk=self.cv.pk).aupdate(photo=self.png, photo_type="image/png")
        await self.async_client.aforce_login(self.user)
        await self.async_client.post(reverse("cvs:duplicate", args=[self.cv.pk]))
        clone = await CV.objects.defer(None).exclude(pk=self.cv.pk).aget(owner=self.user)
        self.assertEqual(bytes(clone.photo), self.png)


class ShareTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ana", password="clave-segura-123")
        self.other = User.objects.create_user("luis", password="clave-segura-123")
        self.cv = CV.build(self.user, "Mi CV", "chronological")
        self.cv.data["personal"]["full_name"] = "Ana Pérez"
        self.cv.save()

    async def share(self, user, cv, **payload):
        await self.async_client.aforce_login(user)
        return await self.async_client.post(
            reverse("cvs:share", args=[cv.pk]), json.dumps(payload), content_type="application/json"
        )

    async def test_publish_view_and_unpublish(self):
        response = await self.share(self.user, self.cv, public=True, slug="ana-perez")
        self.assertEqual(response.json()["url"], "http://testserver/preview/ana-perez/")
        await self.async_client.alogout()
        response = await self.async_client.get("/preview/ana-perez/")
        self.assertContains(response, "Ana Pérez")
        self.assertContains(response, "Descargar PDF")
        self.assertEqual(response["X-Robots-Tag"], "noindex, nofollow")
        self.assertNotContains(response, "dismissed")

        await self.share(self.user, self.cv, public=False, slug="ana-perez")
        await self.async_client.alogout()
        response = await self.async_client.get("/preview/ana-perez/")
        self.assertEqual(response.status_code, 404)

    async def test_slug_rules(self):
        for bad in ("Ana Pérez", "a", "-ana", "ana_perez", "x" * 60):
            response = await self.share(self.user, self.cv, public=True, slug=bad)
            self.assertEqual(response.status_code, 400, bad)
        other_cv = await CV.objects.acreate(owner=self.other, title="Otro", data=self.cv.data)
        await self.share(self.other, other_cv, public=True, slug="ana-perez")
        response = await self.share(self.user, self.cv, public=True, slug="ana-perez")
        self.assertEqual(response.status_code, 409)

    async def test_only_owner_can_share(self):
        response = await self.share(self.other, self.cv, public=True, slug="robado")
        self.assertEqual(response.status_code, 404)

    async def test_public_photo(self):
        png = photos.encode_png(120, 120, 3, gradient_pixels(120, 120))
        await CV.objects.filter(pk=self.cv.pk).aupdate(photo=png, photo_type="image/png")
        await self.share(self.user, self.cv, public=True, slug="ana-perez")
        await self.async_client.alogout()
        page = await self.async_client.get("/preview/ana-perez/")
        self.assertContains(page, "/preview/ana-perez/foto/")
        response = await self.async_client.get("/preview/ana-perez/foto/")
        self.assertEqual(response.content, png)
        # Hidden photo is not served publicly
        self.cv.data["personal"]["show_photo"] = False
        await CV.objects.filter(pk=self.cv.pk).aupdate(data=self.cv.data)
        response = await self.async_client.get("/preview/ana-perez/foto/")
        self.assertEqual(response.status_code, 404)

    async def test_duplicate_does_not_copy_link(self):
        await self.share(self.user, self.cv, public=True, slug="ana-perez")
        await self.async_client.post(reverse("cvs:duplicate", args=[self.cv.pk]))
        clone = await CV.objects.exclude(pk=self.cv.pk).aget(owner=self.user)
        self.assertIsNone(clone.public_slug)
        self.assertFalse(clone.is_public)


class ErrorPageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ana", password="clave-segura-123")
        self.other = User.objects.create_user("luis", password="clave-segura-123")
        self.cv = CV.build(self.user, "Mi CV", "chronological")
        self.cv.save()

    async def messages_after(self, response):
        follow = await self.async_client.get(response["Location"])
        return [str(m) for m in follow.context["messages"]] if follow.context else follow.content.decode()

    async def test_unknown_url_redirects_home(self):
        await self.async_client.aforce_login(self.user)
        response = await self.async_client.get("/no-existe/")
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertIn("La página que buscabas no existe", str(await self.messages_after(response)))

    async def test_missing_trailing_slash_still_works(self):
        response = await self.async_client.get("/cuenta/login")
        self.assertEqual((response.status_code, response["Location"]), (308, "/cuenta/login/"))
        response = await self.async_client.get("/preview")
        self.assertEqual(response["Location"], "/preview/")

    async def test_public_link_not_found_page(self):
        for url in ("/preview/nadie/", "/preview/", "/preview/a/b/c/", "/preview/nadie/foto/"):
            response = await self.async_client.get(url)
            self.assertContains(response, "Este CV no está disponible", status_code=404, msg_prefix=url)
            self.assertEqual(response["X-Robots-Tag"], "noindex")

    @override_settings(DEBUG=True)
    async def test_policy_is_the_same_with_debug(self):
        response = await self.async_client.get("/preview/nadie/")
        self.assertContains(response, "Este CV no está disponible", status_code=404)
        await self.async_client.aforce_login(self.other)
        response = await self.async_client.get(reverse("cvs:edit", args=[self.cv.pk]))
        self.assertRedirects(response, "/", fetch_redirect_response=False)

    async def test_cv_of_another_user_redirects_like_a_missing_one(self):
        await self.async_client.aforce_login(self.other)
        foreign = await self.async_client.get(reverse("cvs:edit", args=[self.cv.pk]))
        missing = await self.async_client.get(reverse("cvs:edit", args=[999999]))
        self.assertRedirects(foreign, "/", fetch_redirect_response=False)
        self.assertRedirects(missing, "/", fetch_redirect_response=False)
        self.assertIn("No encontramos ese CV", str(await self.messages_after(foreign)))

    async def test_images_and_static_keep_plain_404(self):
        await self.async_client.aforce_login(self.other)
        response = await self.async_client.get(reverse("cvs:photo", args=[self.cv.pk]))
        self.assertEqual(response.status_code, 404)
        response = await self.async_client.get("/static/no-existe.css")
        self.assertEqual(response.status_code, 404)

    @override_settings(ALLOW_SIGNUP=False)
    async def test_signup_disabled_redirects_to_login(self):
        response = await self.async_client.get(reverse("accounts:signup"))
        self.assertRedirects(response, reverse("accounts:login"), fetch_redirect_response=False)

    @override_settings(DEBUG=True)
    async def test_api_404_is_json_even_in_debug(self):
        await self.async_client.aforce_login(self.user)
        url = reverse("cvs:save", args=[self.cv.pk])
        await self.cv.adelete()
        response = await self.async_client.post(
            url, json.dumps({"version": 1, "data": {}}), content_type="application/json"
        )
        self.assertEqual(response.status_code, 404)
        self.assertIn("eliminado", response.json()["detail"])

    async def test_json_404_for_fetch_requests(self):
        response = await self.async_client.get("/no-existe/", headers={"Accept": "application/json"})
        self.assertEqual((response.status_code, response.json()["error"]), (404, "not_found"))

    async def test_csrf_failure(self):
        from django.test import AsyncClient

        client = AsyncClient(enforce_csrf_checks=True)
        response = await client.post(reverse("accounts:login"), {"username": "a", "password": "b"})
        self.assertContains(response, "La sesión ha caducado", status_code=403)
        response = await client.post(reverse("accounts:login"), "{}", content_type="application/json")
        self.assertEqual(response.json()["error"], "La sesión ha caducado")


@override_settings(AI_ENABLED=False)
class FixTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ana", password="clave-segura-123")
        self.other = User.objects.create_user("luis", password="clave-segura-123")
        self.data = initial_data("chronological")
        sections = {s["type"]: s for s in self.data["sections"]}
        sections["summary"]["text"] = (
            "Yo soy una persona trabajadora, responsable y proactiva. "
            "Me llamo Ana y soy desarrolladora backend con Python."
        )
        self.exp = sections["experience"]["items"][0]
        self.exp.update(
            role="Desarrolladora backend",
            organization="Acme",
            start="2019-01",
            current=True,
            bullets="Me encargaba de las APIs con Django\nReduje costes un 20% con caché",
        )
        sections["skills"]["items"][0]["keywords"] = "Python, Django, python"
        self.cv = CV.objects.create(owner=self.user, title="CV", data=self.data)

    async def propose(self, finding_id):
        finding = next(f for f in checks.run_checks(self.data, "es") if f.id == finding_id)
        return await fixes.propose(vars(finding), self.data, "es")

    async def test_first_person(self):
        proposal = await self.propose("summary:first-person")
        afters = [c.after for c in proposal.changes]
        self.assertIn("Persona trabajadora, responsable y proactiva.", afters)
        self.assertIn("Desarrolladora backend con Python.", afters)

    async def test_cliche_only_sentence_is_removed(self):
        proposal = await self.propose("summary:cliches")
        self.assertEqual(
            [(c.op, c.before) for c in proposal.changes],
            [("remove", "Yo soy una persona trabajadora, responsable y proactiva.")],
        )

    async def test_weak_opener_rewritten_with_rules(self):
        proposal = await self.propose(f"exp:weak:{self.exp['id']}")
        change = proposal.changes[0]
        self.assertEqual((change.op, change.before), ("modify", "Me encargaba de las APIs con Django"))
        self.assertTrue(change.after.startswith("Gestioné las APIs con Django"))
        self.assertEqual(
            change.target, {"kind": "bullet", "section": self.data["sections"][1]["id"], "item": self.exp["id"]}
        )

    async def test_duplicate_skills_and_languages(self):
        proposal = await self.propose("skills:dupes")
        self.assertEqual([(c.op, c.before) for c in proposal.changes], [("remove", "python")])
        proposal = await self.propose("languages:missing")
        self.assertEqual(proposal.changes[0].target["fields"], {"language": "Español", "level": "Nativo"})

    async def test_headline_from_latest_role(self):
        proposal = await self.propose("personal:headline")
        self.assertEqual(proposal.changes[0].after, "Desarrolladora backend | Python, Django, python")

    def test_not_fixable_findings(self):
        self.assertFalse(fixes.is_fixable("personal:phone"))
        review = checks.review(self.data)
        flags = {f["id"]: f["fixable"] for f in review["findings"]}
        self.assertFalse(flags["personal:name"])
        self.assertTrue(flags["summary:cliches"])

    async def test_endpoint(self):
        url = reverse("cvs:ai_fix", args=[self.cv.pk])
        await self.async_client.aforce_login(self.user)
        response = await self.async_client.post(
            url, json.dumps({"finding": "summary:first-person"}), content_type="application/json"
        )
        body = response.json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(body["changes"][0]["op"], "modify")
        response = await self.async_client.post(
            url, json.dumps({"finding": "summary:missing"}), content_type="application/json"
        )
        self.assertEqual(response.json()["note"], "Este punto ya está resuelto.")
        await self.async_client.aforce_login(self.other)
        response = await self.async_client.post(
            url, json.dumps({"finding": "summary:first-person"}), content_type="application/json"
        )
        self.assertEqual(response.status_code, 404)


class LimitTests(TestCase):
    def setUp(self):
        from django.core.cache import cache

        cache.clear()
        self.user = User.objects.create_user("ana", password="clave-segura-123")

    async def test_cv_quota(self):
        await self.async_client.aforce_login(self.user)
        for n in range(3):
            await self.async_client.post(reverse("cvs:create"), {"title": f"CV {n}"})
        self.assertEqual(await CV.objects.filter(owner=self.user).acount(), 3)
        response = await self.async_client.post(reverse("cvs:create"), {"title": "Uno más"})
        self.assertRedirects(response, reverse("cvs:list"), fetch_redirect_response=False)
        first = await CV.objects.filter(owner=self.user).afirst()
        await self.async_client.post(reverse("cvs:duplicate", args=[first.pk]))
        from django.core.files.uploadedfile import SimpleUploadedFile

        upload = SimpleUploadedFile("cv.pdf", make_pdf(SAMPLE_CV_LINES), content_type="application/pdf")
        await self.async_client.post(reverse("cvs:import"), {"file": upload})
        self.assertEqual(await CV.objects.filter(owner=self.user).acount(), 3)
        page = await self.async_client.get(reverse("cvs:list"))
        self.assertContains(page, "3 de 3")

    async def test_quota_holds_under_concurrent_requests(self):
        from . import views

        for n in range(3):
            await CV.objects.acreate(owner=self.user, title=f"CV {n}", data={})
        extra = CV.build(self.user, "Carrera", "chronological")  # passed the pre-check concurrently
        self.assertFalse(await views._save_within_quota(extra))
        self.assertEqual(await CV.objects.filter(owner=self.user).acount(), 3)

    async def test_cv_size_limit(self):
        cv = await CV.objects.acreate(owner=self.user, title="CV", data=initial_data("chronological"))
        await self.async_client.aforce_login(self.user)
        data = initial_data("chronological")
        # 20 sections x 2 items x 5000 characters: every field is valid, the whole CV is too big.
        data["sections"] = [
            {"type": "experience", "title": "Experiencia", "items": [{"bullets": "x" * 5000}, {"bullets": "y" * 5000}]}
            for _ in range(20)
        ]
        response = await self.async_client.post(
            reverse("cvs:save", args=[cv.pk]),
            json.dumps({"version": cv.version, "data": data}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 413)

    def test_image_size_and_photo_validation(self):
        png = photos.encode_png(30, 20, 3, bytes(30 * 20 * 3))
        self.assertEqual(photos.image_size(png), (30, 20))
        jpeg = (
            b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
            b"\xff\xc0\x00\x11\x08\x01\x2c\x00\xc8\x03\x01\x22\x00\x02\x11\x01\x03\x11\x01"
        )
        self.assertEqual(photos.image_size(jpeg), (200, 300))
        webp = b"RIFF\x00\x00\x00\x00WEBPVP8X\x0a\x00\x00\x00\x00\x00\x00\x00\x8f\x01\x00\x2b\x01\x00"
        self.assertEqual(photos.image_size(webp), (400, 300))
        huge = photos.encode_png(2100, 20, 1, bytes(2100 * 20))
        self.assertIsNone(photos.validate_photo(huge, 1_000_000, 2000)[0])
        self.assertIsNone(photos.validate_photo(png, 10, 2000)[0])
        self.assertEqual(photos.validate_photo(png, 1_000_000, 2000)[0], "image/png")

    async def test_body_size_limit_middleware(self):
        from cvbuilder.limits import BodySizeLimit

        called = []

        async def inner(scope, receive, send):
            called.append(True)
            while True:  # read like Django does
                message = await receive()
                if message["type"] == "http.disconnect" or not message.get("more_body"):
                    break

        sent = []

        async def send(message):
            sent.append(message)

        app = BodySizeLimit(inner)
        scope = {"type": "http", "path": "/1/guardar/", "headers": [(b"content-length", b"999999999")]}
        await app(scope, None, send)
        self.assertEqual((called, sent[0]["status"]), ([], 413))

        # Without Content-Length (chunked): counted while streaming.
        chunks = iter(
            [
                {"type": "http.request", "body": b"x" * 200_000, "more_body": True},
                {"type": "http.request", "body": b"x" * 200_000, "more_body": False},
            ]
        )

        async def receive():
            return next(chunks)

        sent.clear()
        await app({"type": "http", "path": "/1/guardar/", "headers": []}, receive, send)
        self.assertEqual(sent[0]["status"], 413)

    @override_settings(CV_RATE_LIMITS=True)
    async def test_login_rate_limits(self):
        url = reverse("accounts:login")
        statuses = [
            (await self.async_client.post(url, {"username": "ana", "password": "mal"})).status_code for _ in range(11)
        ]
        self.assertEqual(statuses[:10], [400] * 10)
        self.assertEqual(statuses[10], 429)  # 10 attempts per username
        statuses = [
            (await self.async_client.post(url, {"username": f"u{n}", "password": "x"})).status_code for n in range(10)
        ]
        self.assertEqual(statuses[-1], 429)  # 20 attempts per IP

    async def test_ai_busy(self):
        with override_settings(CV_AI_MAX_JOBS=1):
            ai._slots.clear()
            async with ai.ai_slot():
                with self.assertRaises(ai.AIBusy):
                    async with ai.ai_slot(wait=0.05):
                        pass
        ai._slots.clear()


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


class FaviconTests(TestCase):
    async def test_favicon_redirects_to_static_logo(self):
        response = await self.async_client.get("/favicon.ico")
        self.assertEqual((response.status_code, response["Location"]), (302, "/static/img/favicon.jpg"))


class DurationTests(TestCase):
    def test_months_are_counted_like_linkedin(self):
        from datetime import date

        from .render import duration

        self.assertEqual(duration({"start": "2020-06", "end": "2022-02"}), "1 año y 9 meses")
        self.assertEqual(duration({"start": "2022-02", "end": "2026-06"}), "4 años y 5 meses")
        self.assertEqual(duration({"start": "2021-02", "end": "2021-06"}), "5 meses")
        self.assertEqual(duration({"start": "2021-03", "end": "2021-03"}), "1 mes")
        self.assertEqual(duration({"start": "2020-01", "end": "2021-12"}), "2 años")
        self.assertEqual(duration({"start": "2026-06", "current": True}, today=date(2026, 11, 30)), "6 meses")
        self.assertEqual(duration({"start": "2020-06", "end": "2022-02"}, "en"), "1 yr 9 mos")
        self.assertEqual(duration({"start": "2022-02", "end": "2020-01"}), "")
        self.assertEqual(duration({"start": "", "end": "2020-01"}), "")

    async def test_preview_and_text_show_duration(self):
        user = await User.objects.acreate_user("ana", password="clave-segura-123")
        data = initial_data("chronological")
        data["sections"][1]["items"][0].update(role="Dev", organization="Acme", start="2020-06", end="2022-02")
        cv = await CV.objects.acreate(owner=user, title="CV", data=data)
        await self.async_client.aforce_login(user)
        response = await self.async_client.get(reverse("cvs:preview", args=[cv.pk]))
        self.assertContains(response, '<span class="duration"><span class="dur-sep"> · </span>1 año y 9 meses</span>')
        response = await self.async_client.get(reverse("cvs:text", args=[cv.pk]))
        self.assertIn("(jun. 2020 – feb. 2022, 1 año y 9 meses)", response.content.decode())


class TechnologiesTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ana", password="clave-segura-123")
        self.data = initial_data("chronological")
        self.job = self.data["sections"][1]["items"][0]
        self.job.update(
            role="Dev",
            organization="Acme",
            start="2020-01",
            end="2021-01",
            bullets="Desarrollé la API de pagos",
            technologies="Python, Django, Redis",
        )
        self.data["sections"][3]["items"][0]["keywords"] = "Python"

    def test_field_is_kept_and_limited(self):
        self.assertEqual(normalize(self.data)["sections"][1]["items"][0]["technologies"], "Python, Django, Redis")
        self.data["sections"][1]["items"][0]["technologies"] = "x" * 601
        with self.assertRaises(ValidationError):
            normalize(self.data)

    async def test_shown_in_preview_and_text(self):
        cv = await CV.objects.acreate(owner=self.user, title="CV", data=self.data)
        await self.async_client.aforce_login(self.user)
        response = await self.async_client.get(reverse("cvs:preview", args=[cv.pk]))
        self.assertContains(response, '<span class="tag">Redis</span>')
        response = await self.async_client.get(reverse("cvs:text", args=[cv.pk]))
        self.assertIn("Tecnologías: Python, Django, Redis", response.content.decode())

    @override_settings(AI_ENABLED=False)
    async def test_missing_technologies_are_proposed_as_skills(self):
        proposal = await fixes._fix_skills_add(self.data, "es")
        added = [c.after for c in proposal.changes]
        self.assertEqual(added[:2], ["Django", "Redis"])
        self.assertNotIn("Python", added)

    @override_settings(AI_ENABLED=False)
    async def test_import_fills_technologies_per_job(self):
        lines = [*SAMPLE_CV_LINES[:12], "TECNOLOGÍAS Y HERRAMIENTAS", "Python / Redis / Docker", *SAMPLE_CV_LINES[12:]]
        data, _ = await importer.import_pdf(make_pdf(lines))
        job = next(s for s in data["sections"] if s["type"] == "experience")["items"][0]
        self.assertEqual(job["technologies"], "Python, Redis, Docker")


class AccountTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ana", email="ana@example.com", password="clave-segura-123")
        self.other = User.objects.create_user("luis", password="clave-segura-123")
        self.cv = CV.build(self.user, "Mi CV", "chronological")
        self.cv.photo, self.cv.photo_type = b"\x89PNG\r\n\x1a\nfake", "image/png"
        self.cv.save()
        CV.build(self.other, "Ajeno", "chronological").save()

    async def test_export_contains_only_own_data(self):
        await self.async_client.aforce_login(self.user)
        response = await self.async_client.get(reverse("accounts:export"))
        self.assertIn("attachment", response["Content-Disposition"])
        payload = json.loads(response.content)
        self.assertEqual(payload["account"]["email"], "ana@example.com")
        self.assertEqual([c["title"] for c in payload["cvs"]], ["Mi CV"])
        self.assertEqual(payload["cvs"][0]["photo"]["content_type"], "image/png")

    async def test_delete_requires_password_and_confirmation(self):
        await self.async_client.aforce_login(self.user)
        url = reverse("accounts:delete")
        await self.async_client.post(url, {"password": "mal", "confirm": "BORRAR"})
        await self.async_client.post(url, {"password": "clave-segura-123", "confirm": "no"})
        self.assertTrue(await User.objects.filter(pk=self.user.pk).aexists())
        response = await self.async_client.post(url, {"password": "clave-segura-123", "confirm": "borrar"})
        self.assertRedirects(response, reverse("accounts:login"), fetch_redirect_response=False)
        self.assertFalse(await User.objects.filter(pk=self.user.pk).aexists())
        self.assertFalse(await CV.objects.filter(title="Mi CV").aexists())
        self.assertTrue(await CV.objects.filter(title="Ajeno").aexists())

    async def test_account_page(self):
        await self.async_client.aforce_login(self.user)
        response = await self.async_client.get(reverse("accounts:account"))
        self.assertContains(response, "Borrar mi cuenta")


class VersionTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ana", password="clave-segura-123")
        self.cv = CV.build(self.user, "Mi CV", "chronological")
        self.cv.data["personal"]["full_name"] = "Original"
        self.cv.save()

    async def save_name(self, name):
        cv = await CV.objects.aget(pk=self.cv.pk)
        data = cv.data
        data["personal"]["full_name"] = name
        return await self.async_client.post(
            reverse("cvs:save", args=[cv.pk]),
            json.dumps({"version": cv.version, "data": data}),
            content_type="application/json",
        )

    async def test_first_save_of_a_session_keeps_previous_version(self):
        await self.async_client.aforce_login(self.user)
        first = (await self.save_name("Primera")).json()
        self.assertIn("previous", first)
        second = (await self.save_name("Segunda")).json()
        self.assertNotIn("previous", second)  # same session: the snapshot is not overwritten
        cv = await CV.objects.aget(pk=self.cv.pk)
        self.assertEqual(cv.previous_data["personal"]["full_name"], "Original")

        # After a pause, the next save snapshots again.
        from datetime import timedelta

        from django.utils import timezone

        await CV.objects.filter(pk=cv.pk).aupdate(previous_saved_at=timezone.now() - timedelta(hours=1))
        await self.save_name("Tercera")
        cv = await CV.objects.aget(pk=self.cv.pk)
        self.assertEqual(cv.previous_data["personal"]["full_name"], "Segunda")

    async def test_checkpoint_restore_and_undo(self):
        await self.async_client.aforce_login(self.user)
        await self.async_client.post(reverse("cvs:version_save", args=[self.cv.pk]))
        await CV.objects.filter(pk=self.cv.pk).aupdate(previous_saved_at=None)
        await self.save_name("Cambiado")  # snapshots "Original" again, then saves
        restore = reverse("cvs:version_restore", args=[self.cv.pk])
        await self.async_client.post(restore)
        cv = await CV.objects.aget(pk=self.cv.pk)
        self.assertEqual(
            (cv.data["personal"]["full_name"], cv.previous_data["personal"]["full_name"]), ("Original", "Cambiado")
        )
        await self.async_client.post(restore)  # undo the restore
        cv = await CV.objects.aget(pk=self.cv.pk)
        self.assertEqual(cv.data["personal"]["full_name"], "Cambiado")
        response = await self.async_client.get(reverse("cvs:version_preview", args=[cv.pk]))
        self.assertContains(response, "Versión anterior")

    async def test_restore_without_version(self):
        await self.async_client.aforce_login(self.user)
        response = await self.async_client.post(reverse("cvs:version_restore", args=[self.cv.pk]))
        self.assertEqual(response.status_code, 400)


class DatedSectionsTests(TestCase):
    def test_projects_and_education_have_dates_and_technologies(self):
        from .structures import ITEM_FIELDS

        for kind in ("experience", "education", "projects"):
            keys = {f["key"] for f in ITEM_FIELDS[kind]}
            self.assertTrue({"start", "end", "current", "technologies"} <= keys, kind)

    async def test_duration_and_technologies_in_education_preview(self):
        user = await User.objects.acreate_user("ana", password="clave-segura-123")
        data = initial_data("chronological")
        data["sections"][2]["items"][0].update(
            degree="Grado", institution="Uni", start="2016-09", end="2021-06", technologies="Java, C++"
        )
        cv = await CV.objects.acreate(owner=user, title="CV", data=data)
        await self.async_client.aforce_login(user)
        response = await self.async_client.get(reverse("cvs:preview", args=[cv.pk]))
        self.assertContains(response, "4 años y 10 meses")
        self.assertContains(response, '<span class="tag">C++</span>')


@override_settings(AI_ENABLED=False)
class OfferToolsTests(TestCase):
    OFFER = (
        "En Acme Fintech buscamos un/a Senior Backend Developer para nuestro equipo de pagos. "
        "Requisitos: Python, Django, PostgreSQL y AWS. Valorable Kubernetes."
    )

    def setUp(self):
        self.user = User.objects.create_user("ana", email="ana@example.com", password="clave-segura-123")
        data = initial_data("chronological")
        data["personal"].update(full_name="Ana Pérez", headline="Backend Developer", email="ana@example.com")
        sections = {s["type"]: s for s in data["sections"]}
        sections["experience"]["items"][0].update(
            role="Backend Developer",
            organization="Startup SL",
            start="2019-01",
            current=True,
            bullets="Mantuve la web corporativa\nReduje la latencia de la API de PostgreSQL un 40%",
        )
        sections["skills"]["items"][0]["keywords"] = "Docker, Python, Django, PostgreSQL"
        data["target"]["offer"] = self.OFFER
        self.data = data
        self.cv = CV.objects.create(owner=self.user, title="CV", data=data)

    def test_non_skills_are_not_requirements(self):
        offer = "En Glovo buscamos un/a Senior Python Engineer en Barcelona. Requisitos: Python, Kafka. Inglés B2."
        for word in ("Glovo", "Barcelona", "B2", "Senior Python Engineer", "Developer"):
            self.assertFalse(offers.is_requirement(word, offer, "Glovo", "Senior Python Engineer"), word)
        for word in ("Python", "Kafka"):
            self.assertTrue(offers.is_requirement(word, offer, "Glovo", "Senior Python Engineer"), word)

    def test_offer_analysis_rules(self):
        self.assertEqual(offers.title_from_rules(self.OFFER), "Senior Backend Developer")
        self.assertEqual(offers.company_from_rules(self.OFFER), "Acme Fintech")
        self.assertEqual(
            offers.title_from_rules("Telefónica selecciona Técnico/a de Soporte IT para Madrid."),
            "Técnico/a de Soporte IT",
        )

    async def test_cover_letter(self):
        await self.async_client.aforce_login(self.user)
        body = (await self.async_client.post(reverse("cvs:ai_letter", args=[self.cv.pk]))).json()
        letter = body["letter"]
        self.assertTrue(letter.startswith("Estimado equipo de selección de Acme Fintech:"))
        self.assertIn("puesto de Senior Backend Developer en Acme Fintech", letter)
        self.assertIn("Python, Django y PostgreSQL", letter)
        self.assertIn("en Startup SL: reduje la latencia", letter)
        self.assertIn("[Explica en 2-3 frases", letter)
        self.assertIn("Ana Pérez\nana@example.com", letter)
        self.assertTrue(any("AWS" in n for n in body["notes"]))

    async def test_tailoring_proposal(self):
        await self.async_client.aforce_login(self.user)
        body = (await self.async_client.post(reverse("cvs:ai_tailor", args=[self.cv.pk]))).json()
        changes = {(c["where"], c["op"]): c for c in body["changes"]}
        headline = changes[("Datos personales · Titular", "modify")]
        self.assertEqual(headline["after"], "Senior Backend Developer | Python, Django, PostgreSQL")
        order = next(c for c in body["changes"] if c["where"].endswith("· orden"))
        self.assertEqual(order["after"], "Python, Django, PostgreSQL, Docker")
        added = [c["after"] for c in body["changes"] if c["target"]["kind"] == "skill"]
        self.assertIn("AWS", added)
        self.assertNotIn("Python", added)
        bullets = next(c for c in body["changes"] if "orden de logros" in c["where"])
        self.assertTrue(bullets["after"].startswith("Reduje la latencia"))

    async def test_requires_an_offer(self):
        self.data["target"]["offer"] = ""
        await CV.objects.filter(pk=self.cv.pk).aupdate(data=self.data)
        await self.async_client.aforce_login(self.user)
        response = await self.async_client.post(reverse("cvs:ai_letter", args=[self.cv.pk]))
        self.assertEqual(response.status_code, 400)


class ReviewRegressionTests(TestCase):
    """Regressions for the issues found in the code review."""

    def setUp(self):
        from django.core.cache import cache

        cache.clear()
        self.user = User.objects.create_user("ana", password="clave-segura-123")
        self.cv = CV.objects.create(
            owner=self.user, title="CV privado para Empresa X", data=initial_data("chronological")
        )

    def test_hostile_text_is_parsed_in_linear_time(self):
        import time

        started = time.perf_counter()
        importer.parse_lines(importer.PdfContent(lines=["a." * 100_000, "x@" * 50_000, "1-" * 50_000]))
        self.assertLess(time.perf_counter() - started, 2)

    @override_settings(AI_ENABLED=False)
    async def test_import_with_many_entries_is_clamped_to_the_schema(self):
        lines = ["Ana Pérez", "ana@example.com", "CURSOS"]
        lines += [x for i in range(60) for x in (f"Curso número {i}", f"0{1 + i % 9}/20{10 + i % 10}")]
        data, _ = await importer.import_pdf(make_pdf(lines))
        clean = normalize(data)
        courses = next(s for s in clean["sections"] if s["type"] == "certifications")
        self.assertEqual(len(courses["items"]), 50)

    async def test_whole_cv_limits(self):
        await self.async_client.aforce_login(self.user)
        data = initial_data("chronological")
        data["sections"][3]["items"] = [{"keywords": ", ".join(f"s{n}x{i}" for i in range(80))} for n in range(5)]
        response = await self.async_client.post(
            reverse("cvs:save", args=[self.cv.pk]),
            json.dumps({"version": self.cv.version, "data": data}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("300 habilidades", response.json()["detail"])

    async def test_infinity_version_is_a_400(self):
        await self.async_client.aforce_login(self.user)
        response = await self.async_client.post(
            reverse("cvs:save", args=[self.cv.pk]), '{"version": Infinity, "data": {}}', content_type="application/json"
        )
        self.assertEqual(response.status_code, 400)

    async def test_public_page_never_shows_internal_title(self):
        await CV.objects.filter(pk=self.cv.pk).aupdate(public_slug="ana", is_public=True)
        response = await self.async_client.get("/preview/ana/")
        self.assertNotContains(response, "Empresa X")
        self.assertContains(response, "<title>CV</title>")

    async def test_dismissed_list_never_blocks_saving(self):
        await self.async_client.aforce_login(self.user)
        data = initial_data("chronological")
        data["dismissed"] = [f"exp:weak:gone{n}" for n in range(300)] + ["personal:name", "guide:tailor"]
        response = await self.async_client.post(
            reverse("cvs:save", args=[self.cv.pk]),
            json.dumps({"version": self.cv.version, "data": data}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        await self.cv.arefresh_from_db()
        self.assertEqual(self.cv.data["dismissed"], ["personal:name", "guide:tailor"])

    @override_settings(CV_RATE_LIMITS=True)
    async def test_failed_logins_from_one_ip_do_not_lock_out_other_ips(self):
        url = reverse("accounts:login")
        ip = {"value": "10.0.0.66"}
        with mock.patch("accounts.views.client_ip", lambda request: ip["value"]):
            for _ in range(12):
                await self.async_client.post(url, {"username": "ana", "password": "mal"})
            response = await self.async_client.post(url, {"username": "ana", "password": "mal"})
            self.assertEqual(response.status_code, 429)  # the attacker's IP is blocked for this user
            ip["value"] = "10.0.0.7"
            response = await self.async_client.post(url, {"username": "ana", "password": "clave-segura-123"})
            self.assertEqual(response.status_code, 302)  # the real user can still log in


class SidebarThemeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ana", password="clave-segura-123")
        data = initial_data("chronological")
        data["design"] = {"theme": "sidebar", "accent": "teal"}
        data["personal"].update(
            full_name="Ana Pérez", email="ana@example.com", links=[{"label": "", "url": "https://linkedin.com/in/ana"}]
        )
        sections = {s["type"]: s for s in data["sections"]}
        sections["summary"]["text"] = "Desarrolladora backend con Python."
        sections["experience"]["items"][0].update(role="Dev", organization="Acme", start="2020-01", end="2021-01")
        sections["languages"]["items"][0].update(language="Inglés", level="C1")
        self.cv = CV.objects.create(owner=self.user, title="CV", data=data)

    async def test_layout_and_reading_order(self):
        await self.async_client.aforce_login(self.user)
        html = (await self.async_client.get(reverse("cvs:preview", args=[self.cv.pk]))).content.decode()
        self.assertIn("theme-sidebar", html)
        side = html[html.index('<aside class="cv-side">') : html.index("</aside>")]
        self.assertIn("Ana Pérez", side)
        self.assertIn("Inglés", side)  # languages go to the side column
        self.assertIn('data-level="4"', side)
        top = html[html.index('<div class="cv-main-top">') : html.index('<div class="cv-body">')]
        self.assertIn("Desarrolladora backend", top)
        body = html[html.index('<div class="cv-body">') :]
        self.assertIn("Acme", body)
        # Reading order for parsers: side column, then summary, then experience.
        self.assertLess(html.index("Ana Pérez"), html.index("Desarrolladora backend"))
        self.assertLess(html.index("Desarrolladora backend"), html.index("Acme"))

    def test_level_score(self):
        from .templatetags.cv_tags import level_score

        self.assertEqual(
            [level_score(v) for v in ("C2", "Nativo", "B2", "Intermedio", "A1", "", "xyz")], [5, 5, 3, 3, 1, 0, 0]
        )


class LogoTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ana", password="clave-segura-123")
        self.other = User.objects.create_user("luis", password="clave-segura-123")
        self.data = initial_data("chronological")
        self.job = self.data["sections"][1]["items"][0]
        self.job.update(role="Dev", organization="Acme", start="2020-01", end="2021-01")
        self.cv = CV.objects.create(owner=self.user, title="CV", data=self.data)
        self.png = photos.encode_png(120, 60, 3, gradient_pixels(120, 60))

    async def upload(self, item_id=None, data=None):
        from django.core.files.uploadedfile import SimpleUploadedFile

        url = reverse("cvs:logo_upload", args=[self.cv.pk, item_id or self.job["id"]])
        upload = SimpleUploadedFile("logo.png", data or self.png, content_type="image/png")
        return await self.async_client.post(url, {"logo": upload}, headers={"Accept": "application/json"})

    async def test_upload_show_and_serve(self):
        await self.async_client.aforce_login(self.user)
        response = await self.upload()
        self.assertEqual(response.status_code, 200)
        preview = await self.async_client.get(reverse("cvs:preview", args=[self.cv.pk]))
        self.assertContains(preview, 'class="org-logo"')
        logo = await self.async_client.get(reverse("cvs:logo", args=[self.cv.pk, self.job["id"]]))
        self.assertEqual(logo.content, self.png)
        # public page uses the public URL; another user gets a 404 on the private one
        await CV.objects.filter(pk=self.cv.pk).aupdate(public_slug="ana", is_public=True)
        await self.async_client.aforce_login(self.other)
        self.assertEqual(
            (await self.async_client.get(reverse("cvs:logo", args=[self.cv.pk, self.job["id"]]))).status_code, 404
        )
        await self.async_client.alogout()
        page = await self.async_client.get("/preview/ana/")
        self.assertContains(page, f"/preview/ana/logo/{self.job['id']}/")
        self.assertEqual((await self.async_client.get(f"/preview/ana/logo/{self.job['id']}/")).content, self.png)

    async def test_rejects_unknown_entries_and_bad_images(self):
        await self.async_client.aforce_login(self.user)
        self.assertEqual((await self.upload(item_id="noexiste")).status_code, 400)
        self.assertEqual((await self.upload(data=b"<svg/>")).status_code, 400)
        huge = photos.encode_png(1200, 10, 1, bytes(1200 * 10))
        self.assertEqual((await self.upload(data=huge)).status_code, 400)

    async def test_deleting_the_entry_deletes_its_logo_and_duplicates_copy_it(self):
        from .models import CompanyLogo

        await self.async_client.aforce_login(self.user)
        await self.upload()
        await self.async_client.post(reverse("cvs:duplicate", args=[self.cv.pk]))
        self.assertEqual(await CompanyLogo.objects.acount(), 2)
        data = dict(self.data)
        data["sections"] = [s for s in data["sections"] if s["type"] != "experience"]
        await self.async_client.post(
            reverse("cvs:save", args=[self.cv.pk]),
            json.dumps({"version": self.cv.version, "data": data}),
            content_type="application/json",
        )
        self.assertFalse(await CompanyLogo.objects.filter(cv_id=self.cv.pk).aexists())
        self.assertEqual(await CompanyLogo.objects.acount(), 1)  # the duplicate keeps its copy


@override_settings(AI_ENABLED=False)
class LogoImportTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ana", password="clave-segura-123")

    def logo_pdf(self) -> bytes:
        # "Acme Fintech" is line 8 of SAMPLE_CV_LINES: baseline y = 800 - 7 * 12 = 716, text starts at x = 50.
        # A 24x24 pt image right before it (x 20..44) is its logo.
        return make_pdf(SAMPLE_CV_LINES, image=(60, 60, gradient_pixels(60, 60)), draw_at=(20, 710, 24, 24))

    async def test_logo_next_to_company_is_attached_to_its_entry(self):
        data, report = await importer.import_pdf(self.logo_pdf())
        jobs = next(s for s in data["sections"] if s["type"] == "experience")["items"]
        acme = next(j for j in jobs if j["organization"] == "Acme Fintech")
        self.assertEqual(list(report.logos), [acme["id"]])
        self.assertEqual(photos.sniff(report.logos[acme["id"]][0]), "image/png")

    async def test_images_without_text_beside_are_ignored(self):
        pdf = make_pdf(SAMPLE_CV_LINES, image=(60, 60, gradient_pixels(60, 60)), draw_at=(400, 100, 24, 24))
        _, report = await importer.import_pdf(pdf)
        self.assertEqual(report.logos, {})

    async def test_import_view_saves_logos(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        from .models import CompanyLogo

        await self.async_client.aforce_login(self.user)
        upload = SimpleUploadedFile("cv.pdf", self.logo_pdf(), content_type="application/pdf")
        await self.async_client.post(reverse("cvs:import"), {"file": upload})
        cv = await CV.objects.aget(owner=self.user)
        logo = await CompanyLogo.objects.aget(cv=cv)
        self.assertEqual(photos.sniff(bytes(logo.image)), "image/png")

    def test_png_with_alpha(self):
        rgba = photos.add_alpha(3, bytes([10, 20, 30] * 4), bytes([0, 128, 255, 255]))
        self.assertEqual(rgba[:8], bytes([10, 20, 30, 0, 10, 20, 30, 128]))
        self.assertEqual(photos.image_size(photos.encode_png(2, 2, 4, rgba)), (2, 2))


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


class LabeledFormatTests(TestCase):
    def test_parse_records_splits_entries_on_repeated_labels(self):
        from . import labeled

        records, _ = labeled.parse_records(
            ["Empresa: A", "Puesto: X", "Funciones: uno", "dos (continuación)", "Empresa: B", "Puesto: Y"],
            "experience",
        )
        self.assertEqual([(r.get("organization"), r.get("role")) for r in records], [("A", "X"), ("B", "Y")])
        self.assertEqual(records[0].fields["bullets"], ["uno", "dos (continuación)"])

    def test_labels_as_layout_cells(self):
        from . import labeled

        self.assertEqual(labeled.split_label("Estado civil\tSoltero", "personal"), ("sensitive", "Soltero"))
        self.assertEqual(labeled.split_label("Calle, nº, piso\tMayor 1", "personal"), ("address", "Mayor 1"))
        self.assertIsNone(labeled.split_label("Me encargué de la contabilidad: cierres", "experience"))

    def test_parse_dates(self):
        from . import labeled

        def named(text):
            return importer._named_dates(text)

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
        kept = importer._strip_page_furniture(content)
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

        with mock.patch.object(ai, "_extract", fake_extract):
            data, _ = await importer.import_pdf(make_pdf(SAMPLE_CV_LINES[:6] + lines))
        jobs = next(s for s in data["sections"] if s["type"] == "experience")["items"]
        self.assertEqual([j["organization"] for j in jobs], ["", "Bar Pepe"])  # the job title is rejected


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

        with mock.patch.object(ai, "_extract", fake_extract):
            data, _ = await importer.import_pdf(make_pdf(UNKNOWN_FORMAT_LINES))
        sections = self._sections(data)
        self.assertEqual(
            [(j["role"], j["organization"]) for j in sections["experience"]["items"]],
            [("Camarera", "Restaurante El Puerto"), ("Recepcionista", "Hotel Miramar")],
        )
        self.assertEqual(len(sections["education"]["items"]), 1)

    def test_audit_moves_nonsense_out_of_the_fields_and_asks_again(self):
        item = importer.empty_item("experience")
        item.update(
            role="Fechas: del 1/05/2005 a 31/12/2005",
            organization="Me encargaba de la contabilidad y de las nóminas de toda la plantilla.",
        )
        data = {"sections": [{"type": "experience", "title": "Experiencia", "items": [item]}]}
        source = "Puesto: Administrativo\nEmpresa: Gestoría López\nFechas: del 1/05/2005 a 31/12/2005"
        prepared = importer.Prepared(top=[], dated=[], labeled={}, personal={}, jobs=[])
        prepared.sources[item["id"]] = source
        jobs = importer._audit(data, prepared)
        self.assertEqual((item["role"], item["organization"]), ("", ""))
        self.assertIn("contabilidad", item["bullets"])  # the sentence is kept as a description
        self.assertEqual(sorted(task for task, _, _ in jobs), ["employer", "role"])

        report = importer.ImportReport()
        found = {"employer": "Administrativo", "role": "Administrativo"}  # the company answer is a job title
        importer._apply_repairs(data, jobs, [found[task] for task, _, _ in jobs], report)
        self.assertEqual((item["role"], item["organization"]), ("Administrativo", ""))
        self.assertTrue(report.warnings)  # still missing the company: the user is told

    def test_repair_splits_role_and_company(self):
        item = importer.empty_item("experience")
        item.update(role="Camarero en Bar Pepe")
        data = {"sections": [{"type": "experience", "title": "Experiencia", "items": [item]}]}
        prepared = importer.Prepared(top=[], dated=[], labeled={}, personal={}, jobs=[])
        prepared.sources[item["id"]] = "Camarero en Bar Pepe\nAtención en barra"
        jobs = importer._audit(data, prepared)
        self.assertEqual([task for task, _, _ in jobs], ["employer"])
        report = importer.ImportReport()
        importer._apply_repairs(data, jobs, ["Bar Pepe"], report)
        self.assertEqual((item["role"], item["organization"]), ("Camarero", "Bar Pepe"))
        self.assertEqual(report.warnings, [])

    def test_questions_are_never_repeated(self):
        item = importer.empty_item("education")
        item.update(degree="Grado en Derecho")
        data = {"sections": [{"type": "education", "title": "Formación", "items": [item]}]}
        prepared = importer.Prepared(top=[], dated=[], labeled={}, personal={}, jobs=[])
        prepared.sources[item["id"]] = "Grado en Derecho"
        prepared.asked.add(("school", "Grado en Derecho"))  # already asked in round 1
        self.assertEqual(importer._audit(data, prepared), [])
