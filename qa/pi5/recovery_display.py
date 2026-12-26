"""Offline touch/focus checks for the inert recovery page, with mock destinations."""
import os
from pathlib import Path
import subprocess
import sys
import unittest
from playwright.sync_api import sync_playwright

ROOT = Path(os.environ.get('FENNEC_ROOT', '.')).resolve()
JINJA = os.environ.get('JINJA_PYTHON', sys.executable)
BASE = 'https://recovery.invalid'


def render(local):
    return subprocess.check_output([JINJA, '-B', '-c', '''
import sys
from pathlib import Path
from jinja2 import StrictUndefined
from jinja2.sandbox import SandboxedEnvironment
page = SandboxedEnvironment(autoescape=True, undefined=StrictUndefined).from_string(
    (Path(sys.argv[1]) / 'templates/home.html').read_text(encoding='utf-8'))
print(page.render(summary_unavailable=True, local=sys.argv[2] == 'local'))
''', str(ROOT), 'local' if local else 'remote'], text=True)


class RecoveryDisplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'),
                                             args=['--disable-gpu'], headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def check_viewport(self, width, height, local):
        html = render(local)
        targets = ['/', '/pin', '/settings/password'] if local else ['/']
        ctx = self.browser.new_context(viewport={'width': width, 'height': height},
                                       offline=True, java_script_enabled=False,
                                       has_touch=True, service_workers='block')
        self.addCleanup(ctx.close)
        unexpected = []
        def fixture(route):
            request = route.request
            if request.method == 'GET' and request.url == BASE + '/':
                route.fulfill(status=200, content_type='text/html', body=html)
            elif request.method == 'GET' and request.url in [BASE + t for t in targets[1:]]:
                route.fulfill(status=200, content_type='text/html', body='<p>Mock settings destination</p>')
            elif request.url == BASE + '/static/fennec.png':
                route.fulfill(status=200, content_type='image/png', path=ROOT/'static/fennec.png')
            else:
                unexpected.append((request.method, request.url))
                route.abort()
        ctx.route('**/*', fixture)
        ctx.route("**/static/kiosk-scroll.css", lambda r: r.fulfill(status=200,content_type="text/css",path=ROOT/"static/kiosk-scroll.css"));ctx.route("**/static/kiosk-scroll.js", lambda r: r.fulfill(status=200,content_type="application/javascript",path=ROOT/"static/kiosk-scroll.js"))
        page = ctx.new_page()
        page.goto(BASE + '/')
        links = page.locator('nav a')
        self.assertEqual(links.count(), len(targets))
        for i, path in enumerate(targets):
            link = links.nth(i)
            self.assertEqual(link.get_attribute('href'), path)
            self.assertTrue(link.is_visible())
            rect = link.bounding_box()
            self.assertGreaterEqual(rect['height'], 44)
            self.assertGreaterEqual(rect['width'], 44)
            self.assertGreaterEqual(rect['x'], 0)
            self.assertGreaterEqual(rect['y'], 0)
            self.assertLessEqual(rect['x'] + rect['width'], width + 0.5)
            self.assertLessEqual(rect['y'] + rect['height'], height + 0.5)
            page.keyboard.press('Tab')
            self.assertTrue(link.evaluate('e => e === document.activeElement'))
        for i, path in enumerate(targets):
            page.goto(BASE + '/')
            page.locator('nav a').nth(i).tap()
            page.wait_for_url(BASE + path)
            if path != '/':
                self.assertIn('Mock settings destination', page.locator('body').inner_text())
        self.assertFalse(unexpected)

    def test_local_spi(self): self.check_viewport(480, 320, True)
    def test_remote_spi(self): self.check_viewport(480, 320, False)
    def test_local_dsi(self): self.check_viewport(640, 480, True)
    def test_remote_dsi(self): self.check_viewport(640, 480, False)
    def test_local_desktop(self): self.check_viewport(1280, 720, True)
    def test_remote_desktop(self): self.check_viewport(1280, 720, False)


if __name__ == '__main__':
    unittest.main(verbosity=2)
