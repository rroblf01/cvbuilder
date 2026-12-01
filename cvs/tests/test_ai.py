"""AI-assisted tools: fix proposals, offers, cover letters and review regressions."""

import json
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse

from .. import checks, fixes, importer, offers
from ..models import CV
from ..schema import normalize
from ..structures import initial_data
from .helpers import User, make_pdf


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
