"""Rules that check and rewrite CV content (schema, checks, keywords, verbs, durations...)."""

from django.test import TestCase, override_settings
from django.urls import reverse
from pydantic import ValidationError

from .. import ai, checks, fixes, importer, keywords, verbs
from ..models import CV
from ..schema import normalize
from ..structures import STRUCTURES, initial_data
from .helpers import SAMPLE_CV_LINES, User, make_pdf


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


class DurationTests(TestCase):
    def test_months_are_counted_like_linkedin(self):
        from datetime import date

        from ..render import duration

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


class DatedSectionsTests(TestCase):
    def test_projects_and_education_have_dates_and_technologies(self):
        from ..structures import ITEM_FIELDS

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
