"""Test the inert recovery page using synthetic display/provider failures.

No app import, backend, system command, secrets or real settings changes.
"""
from html.parser import HTMLParser
import unittest
from jinja2 import StrictUndefined
from jinja2.sandbox import SandboxedEnvironment
from test_launcher import home, source


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.tags = []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        if tag == 'a':
            self.links.append(dict(attrs).get('href'))


class RecoverySettings(unittest.TestCase):
    def check_view(self, **context):
        template = SandboxedEnvironment(autoescape=True, undefined=StrictUndefined).from_string(
            source('templates/home.html'))
        page = template.render(**context)
        parsed = Links()
        parsed.feed(page)
        self.assertIn('Home summary unavailable.', page)
        self.assertNotIn('script', parsed.tags)
        self.assertNotIn('form', parsed.tags)
        self.assertNotIn('iframe', parsed.tags)
        return parsed.links

    def test_connection_failure(self):
        values, count, state = home(trouble='connection_state', active='scoutchi')
        self.assertEqual(count, 1)
        self.assertEqual(state['active_mode'], 'scoutchi')
        self.assertTrue(values['summary_unavailable'])
        self.assertEqual(self.check_view(**values), ['/', '/pin', '/settings/password'])

    def test_local_settings_on_summary_failure(self):
        for provider in ('load_wardrive', 'refresh_crashed'):
            with self.subTest(provider=provider):
                values, _, _ = home(trouble=provider)
                self.assertEqual(self.check_view(**values), ['/', '/pin', '/settings/password'])

    def test_remote_settings_hidden(self):
        self.assertEqual(self.check_view(summary_unavailable=True, local=False), ['/'])

    def test_missing_local_flag_defaults_closed(self):
        self.assertEqual(self.check_view(summary_unavailable=True), ['/'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
