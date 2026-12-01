"""Photos and company logos (upload, validation and import from PDFs)."""

import json

from django.test import TestCase, override_settings
from django.urls import reverse

from .. import importer, photos
from ..models import CV
from ..structures import initial_data
from .helpers import SAMPLE_CV_LINES, User, gradient_pixels, make_pdf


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
        from ..models import CompanyLogo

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

        from ..models import CompanyLogo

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
