"""Views: CV list and editor, design, sharing, errors, versions, accounts and limits."""

import json
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse

from .. import ai, photos
from ..models import CV
from ..structures import initial_data
from .helpers import SAMPLE_CV_LINES, User, gradient_pixels, make_pdf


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

        with mock.patch.object(ai, "extract", fake_extract):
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


class DesignTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ana", password="clave-segura-123")
        self.cv = CV.build(self.user, "Mi CV", "chronological")
        self.cv.save()

    def test_new_cvs_use_the_sidebar_theme(self):
        self.assertEqual(self.cv.data["design"], {"theme": "sidebar", "accent": "blue"})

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
        self.assertContains(response, "theme-sidebar accent-blue")

    async def test_unknown_theme_is_rejected(self):
        await self.async_client.aforce_login(self.user)
        data = dict(self.cv.data, design={"theme": "neon", "accent": "blue"})
        payload = {"version": self.cv.version, "title": "x", "language": "es", "data": data}
        response = await self.async_client.post(
            reverse("cvs:save", args=[self.cv.pk]), json.dumps(payload), content_type="application/json"
        )
        self.assertEqual(response.status_code, 400)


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
        from .. import views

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


class FaviconTests(TestCase):
    async def test_favicon_redirects_to_static_logo(self):
        response = await self.async_client.get("/favicon.ico")
        self.assertEqual((response.status_code, response["Location"]), (302, "/static/img/favicon.jpg"))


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
        from ..templatetags.cv_tags import level_score

        self.assertEqual(
            [level_score(v) for v in ("C2", "Nativo", "B2", "Intermedio", "A1", "", "xyz")], [5, 5, 3, 3, 1, 0, 0]
        )
