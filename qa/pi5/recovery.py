"""Offline v1.4 checks. Run with FENNEC_ROOT pointing at a trusted checkout."""
import ast
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
from urllib.parse import unquote

from jinja2 import StrictUndefined
from jinja2.sandbox import SandboxedEnvironment
from test_launcher import ROOT, defs, home, source


class Recovery(unittest.TestCase):
    def power(self, action, error=None):
        fn = ast.parse(ast.unparse(defs['power'])).body[0]
        fn.decorator_list = []
        fake = SimpleNamespace(run=Mock(side_effect=error),
                               SubprocessError=subprocess.SubprocessError)
        env = dict(subprocess=fake, abort=Mock(side_effect=ValueError),
                   __builtins__=dict(OSError=OSError, Exception=Exception))
        exec(compile(ast.Module([fn], []), '<isolated-power>', 'exec'), env)
        if action == 'invalid':
            with self.assertRaises(ValueError):
                env['power'](action)
            fake.run.assert_not_called()
            return
        response = env['power'](action)
        fake.run.assert_called_once()
        return response[1]

    def test_denied(self):
        self.assertEqual(self.power('reboot', PermissionError()), 503)

    def test_nonzero(self):
        self.assertEqual(self.power('poweroff', subprocess.CalledProcessError(1, 'fake')), 503)

    def test_unconfirmed(self):
        self.assertEqual(self.power('poweroff', subprocess.TimeoutExpired('fake', 20)), 503)

    def test_accepted(self):
        self.assertEqual(self.power('reboot'), 204)

    def test_invalid_action(self):
        self.power('invalid')

    def test_incomplete_snapshot(self):
        template = SandboxedEnvironment(autoescape=True, undefined=StrictUndefined).from_string(
            source('templates/home.html'))
        for missing in ('load_wardrive', 'refresh_crashed'):
            with self.subTest(missing=missing):
                values, _, _ = home(trouble=missing)
                page = template.render(**values)
                self.assertIn('Home summary unavailable', page)
                self.assertIn('href="/"', page)
                self.assertNotIn('<script', page)
                self.assertNotIn(' mapped', page)
                self.assertNotIn('class="app', page)

    def test_snapshot_caption(self):
        from render import render
        self.assertIn('at load', render(ROOT, 'local'))

    def kiosk(self, code, rc):
        # Replace every external command. Never run Chromium, X or real HTTP.
        with tempfile.TemporaryDirectory() as tmp:
            scripts = {
                'curl': 'echo "$@" >> "$TRACE"; echo "$CODE"; exit "$RC"',
                'seq': 'echo 1 2 3',
                'xset': 'exit 0',
                'sleep': 'exit 0',
                'chromium': 'for arg do last=$arg; done; echo "$last"',
            }
            for name, body in scripts.items():
                target = Path(tmp, name)
                target.write_text('#!/bin/sh\n' + body + '\n')
                target.chmod(0o700)
            for path in ('system/xinitrc', 'system/display-profiles/hdmi/xinitrc'):
                with self.subTest(profile=path):
                    trace = Path(tmp, 'trace')
                    trace.write_text('')
                    result = subprocess.run(['/bin/sh', str(ROOT / path)], check=True,
                        timeout=5, capture_output=True, text=True,
                        env=dict(PATH=tmp, CODE=str(code), RC=str(rc), TRACE=str(trace)))
                    attempts = trace.read_text().splitlines()
                    self.assertTrue(attempts)
                    for args in attempts:
                        self.assertIn('--fail', args.split())
                        self.assertIn('--max-time', args.split())
                    url = result.stdout.strip()
                    if rc or code >= 400:
                        self.assertEqual(len(attempts), 3)
                        self.assertTrue(url.startswith('data:text/html,'))
                        self.assertIn('Retry', unquote(url))
                    else:
                        self.assertEqual(len(attempts), 1)
                        self.assertEqual(url, 'http://localhost:5000')

    def test_valid(self):
        self.kiosk(200, 0)

    def test_setup_redirect(self):
        self.kiosk(302, 0)

    def test_service_unavailable(self):
        self.kiosk(503, 22)

    def test_no_response(self):
        self.kiosk(0, 28)

    def test_first_boot_boundary(self):
        text = source('system/fennec-firstboot')
        guard = text.index('if [ ! -f "$CONF" ]; then')
        self.assertLess(text.index('if [ -f "$LCD_CONF" ]; then'), guard)
        self.assertLess(text.index('exit 0', guard), text.index('raspi-config'))


if __name__ == '__main__':
    unittest.main(verbosity=2)
