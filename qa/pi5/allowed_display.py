"""Offline touchscreen checks; all routes are intercepted, no actual data or device."""
import os
import subprocess
import unittest
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from playwright.sync_api import sync_playwright

ROOT = Path(os.environ.get("FENNEC_ROOT", ".")).resolve()
BASE = "https://allowed-display.invalid"
PAGES = {"/whitelist": "whitelist_page.html", "/scan": "scan.html"}


def render(page, angle, scenario):
    return subprocess.check_output([os.getenv("JINJA_PYTHON", "/usr/bin/python3"), "-B", "-c", """
import ast,sys
from pathlib import Path
from jinja2 import Environment
root=Path(sys.argv[1]);page=sys.argv[2];angle=int(sys.argv[3]);scenario=sys.argv[4]
nets=[dict(name='Fixture one',bssid='02:00:00:00:00:01',key='neutral fixture'),
      dict(name='Fixture two',bssid='02:00:00:00:00:02',key=None),
      dict(name='M'*32,bssid='02:00:00:00:00:03',key=None)]
if scenario in ('empty','unavailable'):nets=[]
if scenario=='long':nets.extend(dict(name='Fixture '+str(i),bssid=f'02:00:00:00:01:{i:02X}',key=None) for i in range(20))
ctx=dict(networks=nets,seen={'02:00:00:00:00:01'},source='captures' if scenario=='captures' else 'direct',
         asset_v=0,available=scenario!='unavailable',message='Unavailable' if scenario=='unavailable' else None,
         allowed_token='a'*64)
html=Environment(autoescape=True).from_string((root/'templates'/page).read_text()).render(**ctx)
if angle:
 p=ast.parse((root/'app.py').read_text());nodes=[n for n in p.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id in ('_PORTRAIT_BASE','_ROTATION_CSS') for t in n.targets)];e={};exec(compile(ast.Module(nodes,[]),'<css-only>','exec'),e)
 html=html.replace('</head>','<style>'+e['_ROTATION_CSS'][angle]+'</style></head>',1)
 if angle in (90,270):html=html.replace('<html',f'<html data-portrait="1" data-rot="{angle}"',1)
print(html)
""", str(ROOT), page, str(angle), scenario], text=True)


class AllowedDisplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"), headless=True,
                                           args=["--disable-gpu"])
        cls.html = {}

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def open(self, path="/whitelist", angle=0, scenario="normal", width=480, height=320):
        ctx = self.browser.new_context(viewport={"width": width, "height": height}, offline=True,
                                       has_touch=True, service_workers="block")
        self.addCleanup(ctx.close)
        requests = []
        unexpected = []
        self.addCleanup(lambda: self.assertEqual(unexpected, []))

        def route(r):
            u = urlparse(r.request.url)
            method = r.request.method
            if u.netloc != "allowed-display.invalid":
                unexpected.append("external")
                r.abort()
                return
            if u.path in PAGES and method == "GET":
                requests.append(("GET", u.path, u.query))
                mode = "captures" if parse_qs(u.query).get("source") == ["captures"] else scenario
                key = (u.path, angle, mode)
                if key not in self.html:
                    self.html[key] = render(PAGES[u.path], angle, mode)
                r.fulfill(status=200, content_type="text/html", body=self.html[key])
            elif u.path.startswith("/static/") and method == "GET":
                f = ROOT / "static" / u.path.split("/")[-1]
                if f.is_file(): r.fulfill(path=f)
                else: r.fulfill(status=200, body="")
            elif method == "POST" and (u.path.startswith("/whitelist/") or u.path.startswith("/scan/vider/")):
                fields = parse_qs(r.request.post_data or "", keep_blank_values=True)
                # Record only names of dummy form fields, never any field values.
                requests.append(("POST", u.path, sorted(fields)))
                r.fulfill(status=200, content_type="text/html", body=render("whitelist_page.html", angle, scenario))
            else:
                unexpected.append((method, u.path))
                r.abort()

        ctx.route("**/*", route)
        ctx.route("**/static/kiosk-scroll.css", lambda r: r.fulfill(status=200,content_type="text/css",path=ROOT/"static/kiosk-scroll.css"));ctx.route("**/static/kiosk-scroll.js", lambda r: r.fulfill(status=200,content_type="application/javascript",path=ROOT/"static/kiosk-scroll.js"))
        p = ctx.new_page()
        p.set_default_timeout(3500)
        p.goto(BASE + path)
        return p, requests

    def test_manual_add(self):
        p, requests = self.open()
        p.locator('.ajout input[name="bssid"]').fill("02:00:00:00:00:04")
        p.get_by_text("Done", exact=True).click()
        p.locator(".ajout button").click()
        self.assertEqual(requests[-1], ("POST", "/whitelist/add", ["allowed_token", "bssid", "key", "name"]))

    def test_cancel_edit_and_save(self):
        p, requests = self.open()
        p.locator(".editer").first.click()
        self.assertTrue(p.locator("#modalEdit").is_visible())
        p.locator("#modalEdit .annuler").click()
        self.assertEqual(len(requests), 1)
        p.locator(".editer").first.click()
        p.locator("#editNom").fill("Updated fixture")
        p.get_by_text("Done", exact=True).click()
        p.locator("#modalEdit .valider").click()
        self.assertEqual(requests[-1], ("POST", "/whitelist/edit", ["allowed_token", "bssid", "key", "name"]))

    def test_single_removal_requires_confirmation(self):
        p, requests = self.open()
        p.locator(".retirer").first.click()
        self.assertEqual(len(requests), 1)
        self.assertTrue(p.locator("#modalConfirm").is_visible())
        p.locator("#modalConfirm .annuler").click()
        self.assertEqual(len(requests), 1)
        p.locator(".retirer").first.click()
        p.locator("#modalConfirm .danger").click()
        self.assertEqual(requests[-1][0], "POST")
        self.assertTrue(requests[-1][1].startswith("/whitelist/remove/"))
        self.assertEqual(requests[-1][2], ["allowed_token"])

    def test_clear_all_prompts_and_preserves_cancel(self):
        p, requests = self.open()
        p.locator(".pied button").click()
        self.assertIn("allowed networks", p.locator("#confirmTitle").inner_text())
        p.locator("#modalConfirm .annuler").click()
        self.assertEqual(len(requests), 1)
        p.locator(".pied button").click()
        p.locator("#modalConfirm .danger").click()
        self.assertEqual(requests[-1], ("POST", "/whitelist/reset", ["allowed_token"]))

    def test_scan_tabs_and_add(self):
        p, requests = self.open()
        p.locator(".scan-btn").click()
        self.assertEqual(requests[-1][1], "/scan")
        self.assertEqual(p.locator(".seen").count(), 1)
        p.locator(".plus").first.click()
        self.assertEqual(requests[-1], ("POST", "/whitelist/add", ["allowed_token", "back", "bssid", "name", "source"]))

    def test_scan_clear_source_is_explicit(self):
        for source in ("direct", "captures"):
            with self.subTest(source=source):
                p, requests = self.open("/scan?source=" + source)
                p.locator(".pied button").click()
                self.assertIn("captures" if source == "captures" else "direct scan", p.locator("#modalConfirm h3").inner_text())
                p.locator("#modalConfirm .annuler").click()
                self.assertEqual(len(requests), 1)
                p.locator(".pied button").click()
                p.locator("#modalConfirm .valider").click()
                self.assertEqual(requests[-1], ("POST", "/scan/vider/" + source, ["allowed_token"]))

    def test_empty_and_unavailable_states(self):
        p, _ = self.open("/scan", scenario="empty")
        self.assertIn("No networks", p.locator(".list").inner_text())
        p, _ = self.open(scenario="unavailable")
        self.assertIn("could not be read", p.locator(".list").inner_text())
        self.assertEqual(p.locator(".ajout").count(), 0)
        self.assertEqual(p.locator(".pied button").count(), 0)

    def test_scroll_and_touch_targets(self):
        p, _ = self.open(scenario="long")
        p.locator(".list").evaluate("e=>e.scrollTop=e.scrollHeight")
        self.assertTrue(p.locator(".list").evaluate("e=>e.scrollTop>0"))
        for selector in (".retirer", ".editer", ".pied button", ".scan-btn"):
            r = p.locator(selector).first.bounding_box()
            self.assertGreaterEqual(r["height"], 39)
            self.assertGreaterEqual(r["width"], 39)

    def test_all_rotations_actual_confirmation_and_keyboard_done(self):
        for angle in (0, 90, 180, 270):
            with self.subTest(angle=angle):
                p, requests = self.open(angle=angle)
                p.locator(".editer").first.click()
                p.locator("#editNom").fill("Fixture updated")
                p.get_by_text("Done", exact=True).click()
                p.locator("#modalEdit .valider").click()
                self.assertEqual(requests[-1][0], "POST")
                p, requests = self.open("/scan", angle=angle)
                p.locator(".pied button").click()
                p.locator("#modalConfirm .valider").click()
                self.assertEqual(requests[-1], ("POST", "/scan/vider/direct", ["allowed_token"]))

    def test_other_viewports_confirmation(self):
        for width, height in ((640, 480), (1280, 720)):
            p, requests = self.open(width=width, height=height)
            p.locator(".pied button").click()
            p.locator("#modalConfirm .annuler").click()
            self.assertEqual(len(requests), 1)


if __name__ == "__main__":
    unittest.main()
