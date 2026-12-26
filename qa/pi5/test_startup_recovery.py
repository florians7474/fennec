"""Offline recovery and architecture contract checks.

Only the reviewed import guard is extracted from app.py. All imports of
feature modules are replaced with inert placeholders; the actual launcher
and operational engines are never loaded. The recovery WSGI callable is
invoked in memory and its server constructor is mocked.
"""
import ast
import importlib.util
import io
import types
import unittest
from unittest.mock import Mock, patch

import test_launcher as launcher

ROOT = launcher.ROOT
FEATURES = ('raton_engine', 'vigie_monitor', 'mole_engine',
            'scoutchi_engine', 'hugin', 'hugin_msf')

spec = importlib.util.spec_from_file_location('startup_recovery_under_test',
                                             ROOT / 'startup_recovery.py')
recovery = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recovery)


class ImportGuard(unittest.TestCase):
    def fixture(self, *, missing=None, error=None, main=True):
        # Only compile the reviewed guard with an explicitly restricted
        # namespace. Unexpected declarations must be reviewed first.
        nodes = [n for n in launcher.tree.body if isinstance(n, ast.Try)
                 and any(isinstance(i, ast.Import) and
                         any(a.name in FEATURES for a in i.names) for i in n.body)]
        self.assertEqual(len(nodes), 1)
        node = nodes[0]
        self.assertEqual(
            [a.name for n in node.body if isinstance(n, ast.Import) for a in n.names],
            list(FEATURES))
        self.assertTrue(all(isinstance(n, ast.Import) for n in node.body))
        self.assertEqual(set(launcher.calls(node)), {'print', 'serve', 'SystemExit'})
        self.assertFalse(node.finalbody or node.orelse)
        expected = []
        server, logger = Mock(), Mock()
        fake_sys = types.SimpleNamespace(stderr=io.StringIO())

        def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
            expected.append(name)
            if name in FEATURES:
                if missing == name:
                    raise error if error is not None else ModuleNotFoundError(name)
                return types.ModuleType(name)
            if name == 'startup_recovery':
                return types.SimpleNamespace(serve=server)
            if name == 'sys':
                return fake_sys
            raise AssertionError('Unexpected import: ' + name)

        env = {
            '__name__': '__main__' if main else 'app',
            '__builtins__': {
                '__import__': fake_import, 'Exception': Exception,
                'SystemExit': SystemExit, 'print': logger,
            },
        }
        code = compile(ast.Module([node], []), '<inert-feature-import-guard>', 'exec')
        return lambda: exec(code, env), expected, server, logger, env

    def test_normal_import_order_and_no_fallback(self):
        run, observed, server, logger, env = self.fixture()
        run()
        self.assertEqual(observed, list(FEATURES))
        self.assertTrue(all(isinstance(env[n], types.ModuleType) for n in FEATURES))
        server.assert_not_called()
        logger.assert_not_called()

    def test_each_missing_component_enters_recovery_and_exits(self):
        for index, name in enumerate(FEATURES):
            with self.subTest(component=name):
                run, observed, server, logger, _ = self.fixture(missing=name)
                with self.assertRaises(SystemExit) as exc:
                    run()
                self.assertEqual(exc.exception.code, 1)
                self.assertEqual(observed, list(FEATURES[:index + 1])
                                 + ['startup_recovery', 'sys'])
                server.assert_called_once_with()
                logger.assert_called_once()
                self.assertNotIn(name, logger.call_args.args[0])

    def test_initialization_failure_is_not_treated_as_healthy(self):
        run, _, server, logger, _ = self.fixture(
            missing=FEATURES[0], error=RuntimeError('synthetic private detail'))
        with self.assertRaises(SystemExit):
            run()
        server.assert_called_once()
        self.assertNotIn('synthetic private detail', logger.call_args.args[0])

    def test_library_import_preserves_exception(self):
        for name in FEATURES:
            with self.subTest(component=name):
                error = ModuleNotFoundError(name)
                run, _, server, logger, _ = self.fixture(missing=name,
                                                       error=error, main=False)
                with self.assertRaises(ModuleNotFoundError) as caught:
                    run()
                self.assertIs(caught.exception, error)
                server.assert_not_called()
                logger.assert_not_called()

    def test_interrupt_not_swallowed(self):
        run, _, server, _, _ = self.fixture(missing=FEATURES[0],
                                            error=KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):
            run()
        server.assert_not_called()


class RecoverySurface(unittest.TestCase):
    @staticmethod
    def request(method='GET', path='/', remote='127.0.0.1'):
        response = Mock()
        body = b''.join(recovery.recovery_app({
            'REQUEST_METHOD': method, 'PATH_INFO': path,
            'REMOTE_ADDR': remote,
        }, response))
        response.assert_called_once()
        status, headers = response.call_args.args
        return status, dict(headers), body

    def test_local_root_is_explicitly_unavailable(self):
        status, headers, body = self.request()
        self.assertEqual(status, '503 Service Unavailable')
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertEqual(headers['Content-Length'], str(len(body)))
        self.assertIn(b'Application controls are unavailable', body)
        self.assertIn(b'href="/"', body)
        self.assertNotIn(b'<script', body)
        self.assertNotIn(b'<form', body)

    def test_head_matches_status_and_has_no_body(self):
        status, headers, body = self.request('HEAD')
        self.assertEqual((status, headers), self.request()[:2])
        self.assertEqual(body, b'')

    def test_all_other_paths_are_closed(self):
        for path in ('/dummy', '/journal', '/map', '/static/test', '/scoutchi'):
            with self.subTest(path=path):
                self.assertEqual(self.request(path=path)[0], '404 Not Found')

    def test_independent_maintenance_status_never_exposes_records(self):
        for available in (True, False):
            with patch.object(recovery, "journal_available", return_value=available):
                status, headers, body = self.request(path="/maintenance")
                self.assertEqual(status, "200 OK")
                self.assertEqual(headers["Cache-Control"], "no-store")
                self.assertIn(b"Journal readable." if available else b"Journal unavailable.", body)
                self.assertNotIn(b"<form", body)
                self.assertEqual(self.request(path="/maintenance", method="POST")[0], "405 Method Not Allowed")
                self.assertEqual(self.request(path="/maintenance", remote="192.0.2.10")[0], "403 Forbidden")

    def test_no_mutating_requests(self):
        for method in ('POST', 'PUT', 'PATCH', 'DELETE'):
            with self.subTest(method=method):
                status, headers, _ = self.request(method)
                self.assertEqual(status, '405 Method Not Allowed')
                self.assertEqual(headers['Allow'], 'GET, HEAD')

    def test_remote_and_missing_address_are_refused(self):
        for address in ('192.0.2.10', '', None):
            with self.subTest(address=address):
                self.assertEqual(self.request(remote=address)[0], '403 Forbidden')

    def test_service_binds_only_loopback(self):
        with patch.object(recovery, 'make_server') as make_server:
            recovery.serve()
        make_server.assert_called_once_with('127.0.0.1', 5000,
                                            recovery.recovery_app)
        make_server.return_value.__enter__.return_value.serve_forever.assert_called_once()


class PolicySensitivity(unittest.TestCase):
    def test_current_shared_stop_contract(self):
        launcher.Independence(
            'test_shared_stop_confined_to_serialized_transitions'
        ).test_shared_stop_confined_to_serialized_transitions()

    def test_fake_unserialized_caller_is_detected(self):
        # Negative control: synthetic inert AST only, not a new route.
        fake = ast.parse("def dummy_view():\n    stop('dummy')\n").body[0]
        with patch.object(launcher, 'defs', {**launcher.defs, 'dummy_view': fake}):
            with self.assertRaises(AssertionError):
                launcher.Independence(
                    'test_shared_stop_confined_to_serialized_transitions'
                ).test_shared_stop_confined_to_serialized_transitions()


if __name__ == '__main__':
    unittest.main(verbosity=2)
