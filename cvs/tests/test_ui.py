"""
Browser tests for the editor's JavaScript.

They drive a real headless Firefox through Marionette, the automation
protocol built into Firefox (length-prefixed JSON over TCP), so no extra
package or driver is needed. They are skipped when Firefox is not installed
or when CV_SKIP_UI_TESTS=1.
"""

import contextlib
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
import unittest

from django.contrib.auth import get_user_model
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings

from ..models import CV
from ..structures import initial_data

FIREFOX = shutil.which("firefox")
User = get_user_model()


class MarionetteError(RuntimeError):
    pass


class Marionette:
    """Minimal Marionette client: enough to navigate, run scripts and read results."""

    def __init__(self, binary: str):
        self.profile = tempfile.mkdtemp(prefix="cvbuilder-ui-")
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        with open(os.path.join(self.profile, "user.js"), "w") as prefs:
            prefs.write(f'user_pref("marionette.port", {self.port});\n')
            prefs.write('user_pref("browser.shell.checkDefaultBrowser", false);\n')
            prefs.write('user_pref("datareporting.policy.dataSubmissionEnabled", false);\n')
        self.process = subprocess.Popen(
            [binary, "--headless", "--marionette", "--no-remote", "--profile", self.profile],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.sock = self._connect()
        self.buffer = b""
        self.message_id = 0
        self._read()  # handshake
        self.command("WebDriver:NewSession", {"capabilities": {"alwaysMatch": {"acceptInsecureCerts": True}}})
        self.command("WebDriver:SetWindowRect", {"width": 1400, "height": 1000})

    def _connect(self) -> socket.socket:
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            try:
                return socket.create_connection(("127.0.0.1", self.port), timeout=60)
            except OSError:
                time.sleep(0.3)
        self.close()
        raise MarionetteError("Firefox did not start Marionette")

    def _read(self):
        while b":" not in self.buffer:
            self.buffer += self._recv()
        length, _, rest = self.buffer.partition(b":")
        size = int(length)
        while len(rest) < size:
            rest += self._recv()
        self.buffer = rest[size:]
        return json.loads(rest[:size])

    def _recv(self) -> bytes:
        chunk = self.sock.recv(65536)
        if not chunk:
            raise MarionetteError("Marionette closed the connection")
        return chunk

    def command(self, name: str, params: dict | None = None):
        self.message_id += 1
        payload = json.dumps([0, self.message_id, name, params or {}]).encode()
        self.sock.sendall(str(len(payload)).encode() + b":" + payload)
        while True:
            message = self._read()
            if message[0] == 1 and message[1] == self.message_id:
                if message[2]:
                    raise MarionetteError(f"{name}: {message[2]}")
                return (message[3] or {}).get("value") if isinstance(message[3], dict) else message[3]

    def go(self, url: str):
        self.command("WebDriver:Navigate", {"url": url})
        # Native dialogs would block the test: accept them.
        self.js("window.confirm = () => true; window.alert = () => {};")

    def js(self, script: str, *args):
        return self.command("WebDriver:ExecuteScript", {"script": script, "args": list(args)})

    def wait(self, condition: str, timeout: float = 15, *args):
        """Wait until a JS expression is truthy; returns its value."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                value = self.js(f"return ({condition});", *args)
            except MarionetteError:
                value = None  # page navigating
            if value:
                return value
            time.sleep(0.2)
        raise AssertionError(f"Timed out waiting for: {condition}")

    def add_cookie(self, name: str, value: str):
        self.command("WebDriver:AddCookie", {"cookie": {"name": name, "value": value, "path": "/"}})

    def close(self):
        with contextlib.suppress(Exception):
            self.command("WebDriver:DeleteSession")
        self.process.terminate()
        try:
            self.process.wait(10)
        except subprocess.TimeoutExpired:
            self.process.kill()
        shutil.rmtree(self.profile, ignore_errors=True)


# Small helpers run in the page.
SET_VALUE = """
const [selector, value] = arguments;
const el = typeof selector === 'string' ? document.querySelector(selector) : selector;
el.value = value;
el.dispatchEvent(new Event('input', {bubbles: true}));
el.dispatchEvent(new Event('change', {bubbles: true}));
return true;
"""
CLICK_TEXT = """
const [selector, text] = arguments;
const el = [...document.querySelectorAll(selector)].find((e) => e.textContent.includes(text));
if (!el) return false;
el.click();
return true;
"""


@unittest.skipUnless(FIREFOX and not os.environ.get("CV_SKIP_UI_TESTS"), "Firefox is not available")
@override_settings(AI_ENABLED=False, CV_RATE_LIMITS=False)
class EditorUITests(StaticLiveServerTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        assert FIREFOX is not None  # the class is skipped otherwise
        cls.browser = Marionette(FIREFOX)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        super().tearDownClass()

    def setUp(self):
        self.user = User.objects.create_user("ana", email="ana@example.com", password="clave-segura-123")

    def login(self):
        self.client.force_login(self.user)
        self.browser.go(self.live_server_url + "/cuenta/login/")
        self.browser.command("WebDriver:DeleteAllCookies")
        self.browser.add_cookie("sessionid", self.client.cookies["sessionid"].value)

    def open_editor(self, cv: CV):
        self.browser.go(f"{self.live_server_url}/{cv.pk}/")
        self.browser.wait("document.querySelector('#editor .card')")

    def wait_db(self, cv: CV, check, timeout: float = 15):
        """Wait until the saved CV satisfies ``check`` (autosave is asynchronous and debounced)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            cv.refresh_from_db()
            if check(cv):
                return
            time.sleep(0.25)
        raise AssertionError("The change was not saved")

    def test_signup_create_and_autosave(self):
        b = self.browser
        b.go(self.live_server_url + "/cuenta/registro/")
        b.js(SET_VALUE, "input[name=username]", "nuevo")
        b.js(SET_VALUE, "input[name=password1]", "otra-clave-larga-9")
        b.js(SET_VALUE, "input[name=password2]", "otra-clave-larga-9")
        b.js("document.querySelector('form.stack').submit()")
        b.wait("location.pathname === '/' && document.querySelector('[data-open-dialog=new-cv-dialog]')")

        b.js("document.querySelector('[data-open-dialog=new-cv-dialog]').click()")
        b.js(SET_VALUE, "#new-cv-dialog input[name=title]", "Mi CV de prueba")
        b.js("document.querySelector('#new-cv-dialog input[value=technical]').click()")
        b.js("document.querySelector('#new-cv-dialog form').submit()")
        b.wait("document.querySelector('#editor .card')")
        self.assertEqual(b.js("return document.getElementById('cv-title').value"), "Mi CV de prueba")

        b.js(SET_VALUE, "#sec-personal input[autocomplete=name]", "Laura Martín")
        cv = CV.objects.get(owner__username="nuevo")
        self.wait_db(cv, lambda c: c.data["personal"]["full_name"] == "Laura Martín")
        b.go(b.js("return location.href"))
        b.wait("document.querySelector('#sec-personal input[autocomplete=name]')")
        self.assertEqual(
            b.js("return document.querySelector('#sec-personal input[autocomplete=name]').value"), "Laura Martín"
        )

    def test_fix_proposal_edit_and_apply(self):
        data = initial_data("chronological")
        data["sections"][0]["text"] = "Yo soy desarrolladora backend con Python y Django en el sector fintech."
        cv = CV.objects.create(owner=self.user, title="CV", data=data)
        self.login()
        self.open_editor(cv)
        b = self.browser
        b.wait(
            "[...document.querySelectorAll('#findings .finding')].some((li) => "
            "li.textContent.includes('primera persona'))"
        )
        self.assertTrue(
            b.js("""
            const li = [...document.querySelectorAll('#findings .finding')]
              .find((e) => e.textContent.includes('primera persona'));
            li.querySelector('.btn-ai').click(); return true;""")
        )
        b.wait("document.querySelector('.proposal .change textarea')")
        b.js(SET_VALUE, ".proposal .change textarea", "Desarrolladora backend especializada en pagos.")
        b.js("document.querySelector('.proposal .change .btn-primary').click()")
        self.wait_db(cv, lambda c: c.data["sections"][0]["text"] == "Desarrolladora backend especializada en pagos.")
        # The editor shows the applied text and the recommendation is gone.
        self.assertEqual(
            b.js("return document.querySelector('[data-section] textarea').value"),
            "Desarrolladora backend especializada en pagos.",
        )
        b.wait(
            "![...document.querySelectorAll('#findings .finding')].some((li) => "
            "li.textContent.includes('primera persona'))"
        )

    def test_offer_letter_and_tailoring_keep_previous_version(self):
        data = initial_data("chronological")
        data["personal"].update(full_name="Ana Pérez", headline="Backend Developer")
        data["sections"][3]["items"][0]["keywords"] = "Docker, Python"
        data["target"]["offer"] = (
            "En Acme Fintech buscamos un/a Senior Backend Developer para el equipo de "
            "pagos. Requisitos: Python, Django y AWS."
        )
        cv = CV.objects.create(owner=self.user, title="CV", data=data)
        self.login()
        self.open_editor(cv)
        b = self.browser
        b.js(CLICK_TEXT, ".tab", "Oferta")
        b.js("document.getElementById('letter-btn').click()")
        letter = b.wait("document.getElementById('letter-text').value")
        self.assertIn("Acme Fintech", letter)
        self.wait_db(cv, lambda c: "Acme Fintech" in c.data["target"].get("letter", ""))

        b.js("document.getElementById('tailor-btn').click()")
        b.wait("document.querySelector('#tailor-result .change')")
        self.assertTrue(b.js(CLICK_TEXT, "#tailor-result button", "Aplicar los"))
        b.wait("document.querySelectorAll('#tailor-result .change.applied').length > 1")
        self.wait_db(cv, lambda c: c.data["personal"]["headline"].startswith("Senior Backend Developer"))
        self.assertIn("Acme Fintech", cv.data["target"]["letter"])
        self.assertEqual(cv.previous_data["personal"]["headline"], "Backend Developer")  # checkpoint before batch
        self.assertFalse(b.js("return document.getElementById('version-btn').disabled"))

    def test_design_and_page_estimate(self):
        cv = CV.objects.create(owner=self.user, title="CV", data=initial_data("chronological"))
        self.login()
        self.open_editor(cv)
        b = self.browser
        pages = b.wait(
            "!document.getElementById('pages-indicator').hidden && "
            "document.getElementById('pages-indicator').textContent",
            20,
        )
        self.assertIn("1 página", pages)
        b.js(CLICK_TEXT, ".tab", "Diseño")
        b.js(CLICK_TEXT, ".theme-option", "Elegante")
        self.wait_db(cv, lambda c: c.data["design"]["theme"] == "elegant")
        b.wait("document.getElementById('preview-frame').contentDocument.querySelector('.cv.theme-elegant')", 20)

    def test_delete_account(self):
        CV.objects.create(owner=self.user, title="CV", data=initial_data("chronological"))
        self.login()
        b = self.browser
        b.go(self.live_server_url + "/cuenta/")
        b.js(SET_VALUE, ".account-delete input[name=password]", "clave-segura-123")
        b.js(SET_VALUE, ".account-delete input[name=confirm]", "BORRAR")
        b.js("document.querySelector('.account-delete').requestSubmit()")
        b.wait("location.pathname === '/cuenta/login/'")
        self.assertFalse(User.objects.filter(username="ana").exists())
        self.assertFalse(CV.objects.exists())

    def test_stale_proposal_does_not_overwrite_newer_edits(self):
        data = initial_data("chronological")
        job = data["sections"][1]["items"][0]
        job.update(
            role="Dev",
            organization="Acme",
            start="2020-01",
            current=True,
            bullets="Mantuve la web\nMigré la base de datos a PostgreSQL",
        )
        data["target"]["offer"] = "En Acme buscamos un/a Backend Developer. Requisitos: PostgreSQL y Python."
        cv = CV.objects.create(owner=self.user, title="CV", data=data)
        self.login()
        self.open_editor(cv)
        b = self.browser
        b.js(CLICK_TEXT, ".tab", "Oferta")
        b.js("document.getElementById('tailor-btn').click()")
        b.wait(
            "[...document.querySelectorAll('#tailor-result .change')].some((c) => "
            "c.textContent.includes('orden de logros'))"
        )
        # The user edits the achievements after asking for the proposal...
        b.js(f"document.querySelector('[data-item=\"{job['id']}\"]').open = true; return true;")
        b.js(SET_VALUE, f'[data-item="{job["id"]}"] textarea', "Logro nuevo escrito a mano")
        self.wait_db(cv, lambda c: c.data["sections"][1]["items"][0]["bullets"] == "Logro nuevo escrito a mano")
        # ...so applying the old reorder must not bring the old text back.
        b.js("""const card = [...document.querySelectorAll('#tailor-result .change')]
                  .find((c) => c.textContent.includes('orden de logros'));
                card.querySelector('.btn-primary').click(); return true;""")
        b.wait(
            "[...document.querySelectorAll('#tailor-result .change')].some((c) => "
            "c.textContent.includes('ya ha cambiado'))"
        )
        time.sleep(1.5)
        cv.refresh_from_db()
        self.assertEqual(cv.data["sections"][1]["items"][0]["bullets"], "Logro nuevo escrito a mano")

    def test_company_logo_upload_and_scaled_preview(self):
        data = initial_data("chronological")
        job = data["sections"][1]["items"][0]
        job.update(role="Dev", organization="Acme", start="2020-01", end="2021-01")
        data["design"] = {"theme": "sidebar", "accent": "teal"}
        cv = CV.objects.create(owner=self.user, title="CV", data=data)
        self.login()
        self.open_editor(cv)
        b = self.browser
        b.js(f"document.querySelector('[data-item=\"{job['id']}\"]').open = true; return true;")
        # Simulate choosing a file: draw a small image and put it in the file input.
        b.js(f"""
            const canvas = document.createElement('canvas'); canvas.width = 80; canvas.height = 40;
            const ctx = canvas.getContext('2d'); ctx.fillStyle = '#0a7'; ctx.fillRect(0, 0, 80, 40);
            canvas.toBlob((blob) => {{
              const input = document.querySelector('[data-item="{job["id"]}"] .logo-box input[type=file]');
              const transfer = new DataTransfer();
              transfer.items.add(new File([blob], 'logo.png', {{type: 'image/png'}}));
              input.files = transfer.files;
              input.dispatchEvent(new Event('change'));
            }}, 'image/png');
            return true;""")
        b.wait(f"document.querySelector('[data-item=\"{job['id']}\"] img.logo-thumb')", 15)
        from ..models import CompanyLogo

        self.assertTrue(CompanyLogo.objects.filter(cv=cv, item_id=job["id"]).exists())
        # Design tab: the preview is rendered at desktop width and scaled, so the sidebar layout is kept.
        b.js(CLICK_TEXT, ".tab", "Diseño")
        b.wait("document.getElementById('preview-frame').contentDocument.querySelector('.cv-top .cv-side')", 20)
        columns = b.wait(
            "getComputedStyle(document.getElementById('preview-frame').contentDocument"
            ".querySelector('.cv-top')).gridTemplateColumns",
            10,
        )
        self.assertEqual(len(columns.split()), 2)
        self.assertTrue(
            b.js("return !!document.getElementById('preview-frame').contentDocument.querySelector('img.org-logo')")
        )

    def test_svg_logo_is_uploaded_as_png(self):
        data = initial_data("chronological")
        job = data["sections"][1]["items"][0]
        job.update(role="Dev", organization="Acme")
        cv = CV.objects.create(owner=self.user, title="CV", data=data)
        self.login()
        self.open_editor(cv)
        b = self.browser
        b.js(f"document.querySelector('[data-item=\"{job['id']}\"]').open = true; return true;")
        # No width/height and a script inside: drawn as a square, the script never runs or reaches the server.
        b.js(f"""
            const svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 5">'
              + '<script>window.svgRan = true</script><rect width="10" height="5" fill="#a40"/></svg>';
            const input = document.querySelector('[data-item="{job["id"]}"] .logo-box input[type=file]');
            const transfer = new DataTransfer();
            transfer.items.add(new File([svg], 'logo.svg', {{type: 'image/svg+xml'}}));
            input.files = transfer.files;
            input.dispatchEvent(new Event('change'));
            return true;""")
        b.wait(f"document.querySelector('[data-item=\"{job['id']}\"] img.logo-thumb')", 15)
        self.assertFalse(b.js("return Boolean(window.svgRan)"))
        from ..models import CompanyLogo

        logo = CompanyLogo.objects.get(cv=cv, item_id=job["id"])
        self.assertEqual(logo.content_type, "image/png")
        self.assertTrue(bytes(logo.image).startswith(b"\x89PNG"))
        self.assertNotIn(b"<script", bytes(logo.image))

    def test_sidebar_theme_keeps_two_columns_when_printed(self):
        import base64
        import io

        from pypdf import PdfReader

        data = initial_data("chronological")
        data["personal"]["full_name"] = "Laura Columna"
        summary = next(s for s in data["sections"] if s["type"] == "summary")
        summary.update(title="Columnaprincipal", text="Texto del perfil.")
        data["design"] = {"theme": "sidebar", "accent": "teal"}
        cv = CV.objects.create(owner=self.user, title="CV", data=data)
        self.login()
        b = self.browser
        b.go(f"{self.live_server_url}/{cv.pk}/vista/")
        b.wait("document.querySelector('.cv-side')")
        # An A4 page is narrower than the narrow-screen breakpoint: the sidebar must not collapse.
        pdf = base64.b64decode(b.command("WebDriver:Print", {"page": {"width": 21.0, "height": 29.7}}))
        text = PdfReader(io.BytesIO(pdf)).pages[0].extract_text(extraction_mode="layout")
        self.assertTrue(
            any("Laura" in line and "Columnaprincipal" in line for line in text.splitlines()),
            text[:1500],
        )
