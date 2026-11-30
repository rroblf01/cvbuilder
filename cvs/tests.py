import json
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from . import ai, checks, keywords, verbs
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
        data["personal"]["links"] = [{"label": "x", "url": "javascript:alert(1)"},
                                     {"label": "li", "url": "linkedin.com/in/ana"}]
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
        exp.update(role="Dependienta", organization="Tienda", start="2020-01",
                   bullets="Me encargaba de las ventas\nAtendía clientes")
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
        self.assertTrue(ai.validate_rewrite("Coordiné un equipo de 5 personas",
                                            "Coordiné un equipo de 5 personas, reduciendo errores un [X]%.", "es"))

    def test_rejects_lost_numbers_and_invented_facts(self):
        self.assertFalse(ai.validate_rewrite("Coordiné un equipo de 5 personas",
                                             "Coordiné un equipo de [X] personas.", "es"))
        self.assertFalse(ai.validate_rewrite("Programé en Python cosas del backend",
                                             "Programé APIs en Python con Kubernetes y AWS.", "es"))
        self.assertFalse(ai.validate_rewrite("Hice informes", "Hací informes mensuales para la dirección.", "es"))

    def test_rejects_nonsense_direction(self):
        self.assertFalse(ai.validate_rewrite("Gestioné las redes sociales",
                                             "Gestioné las redes sociales, reduciendo los seguidores un [X]%.", "es"))
        self.assertFalse(ai.validate_rewrite("Gestioné los pedidos",
                                             "Gestioné los pedidos, aumentando los errores un [X]%.", "es"))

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
        response = await self.async_client.post(reverse("accounts:login"),
                                                {"username": "ana", "password": "clave-segura-123"})
        self.assertEqual(response.status_code, 302)
        response = await self.async_client.get(reverse("cvs:list"))
        self.assertContains(response, "Mi CV")

    async def test_wrong_password(self):
        response = await self.async_client.post(reverse("accounts:login"),
                                                {"username": "ana", "password": "nope"})
        self.assertEqual(response.status_code, 400)

    async def test_signup(self):
        response = await self.async_client.post(reverse("accounts:signup"), {
            "username": "nueva", "email": "", "password1": "otra-clave-larga-9", "password2": "otra-clave-larga-9"})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(await User.objects.filter(username="nueva").aexists())
        await self.async_client.alogout()
        response = await self.async_client.post(reverse("accounts:signup"), {
            "username": "nueva2", "password1": "123", "password2": "123"})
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
        for name in ("cvs:edit", "cvs:preview", "cvs:text"):
            response = await self.async_client.get(reverse(name, args=[self.cv.pk]))
            self.assertEqual(response.status_code, 404)
        response = await self.async_client.post(reverse("cvs:delete", args=[self.cv.pk]))
        self.assertEqual(response.status_code, 404)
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
