"""Offline regression: only registry routes, synthetic records and mocked providers."""
import ast
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace
import sys
import re
import hmac
import secrets

ROOT = Path(os.environ.get("FENNEC_ROOT", Path(__file__).resolve().parents[2])).resolve()
sys.path.insert(0, str(ROOT))
import allowed_store
import power_store
from flask import Flask, request, session, abort, redirect, url_for, render_template

A = "02:00:00:00:00:01"
B = "02:00:00:00:00:02"
C = "02:00:00:00:00:03"
TOKEN = "a" * 64
NAMES = {
    "load_whitelist", "save_whitelist", "load_scan", "save_scan",
    "_allowed_unavailable", "_allowed_token", "_check_allowed_token",
    "_allowed_view", "_allowed_destination", "whitelist_page", "whitelist_add",
    "whitelist_edit", "whitelist_remove", "whitelist_reset", "scan", "scan_clear",
    "direct_scan",
}


class AllowedNetworks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "allowed.json"
        self.cache = Path(self.temp.name) / "scan.json"
        self.app = Flask(__name__, template_folder=str(ROOT / "templates"))
        self.app.secret_key = "isolated-test-fixture"
        self.app.testing = True
        self.client = self.app.test_client()
        self.state = {"network": {"bssid": A}, "active_mode": "fixture"}
        self.provider = Mock(return_value=[])
        self.commands = Mock(side_effect=AssertionError("External command not allowed"))
        source = ast.parse((ROOT / "app.py").read_text())
        nodes = [n for n in source.body if
                 (isinstance(n, ast.FunctionDef) and n.name in NAMES) or
                 (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and
                   t.id == "_ALLOWED_MESSAGES" for t in n.targets))]
        self.env = dict(app=self.app, request=request, session=session, abort=abort,
                        redirect=redirect, url_for=url_for, render_template=render_template,
                        allowed_store=allowed_store, power_store=power_store,
                        WHITELIST_FILE=self.path, SCAN_FILE=self.cache, app_state=self.state,
                        re=re, hmac=hmac, secrets=secrets, _whitelist_lock=threading.RLock(),
                        _scan_lock=threading.RLock(), subprocess=SimpleNamespace(run=self.commands),
                        read_handshakes=Mock(return_value=[]))
        exec(compile(ast.Module(body=nodes, type_ignores=[]), "<isolated-network-routes>", "exec"), self.env)
        self.scan_boundary = self.env["direct_scan"]
        self.env["direct_scan"] = self.provider
        with self.client.session_transaction() as s:
            s["allowed_token"] = TOKEN

    def post(self, url, **data):
        return self.client.post(url, data=dict(allowed_token=TOKEN, **data))

    def seed(self, rows=None):
        rows = rows if rows is not None else [{"name": "Fixture", "bssid": A, "key": " neutral "}]
        self.path.write_text(json.dumps(rows))

    def test_initial_and_token(self):
        response = self.client.get("/whitelist")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"No allowed network", response.data)
        self.assertIn(TOKEN.encode(), response.data)

    def test_valid_identifier_and_exact_values(self):
        self.assertEqual(self.post("/whitelist/add", name=" Label ", bssid=" 02:00:00:00:00:ab ",
                                   key=" neutral ").status_code, 303)
        self.assertEqual(allowed_store.read(self.path), [{"name": " Label ", "bssid": "02:00:00:00:00:AB", "key": " neutral "}])

    def test_invalid_identifier_no_write(self):
        for v in ("", "not-an-id", "01:02:03", "02:00:00:00:ZZ:01"):
            self.assertEqual(self.post("/whitelist/add", bssid=v).status_code, 400)
        self.assertFalse(self.path.exists())

    def test_duplicate_feedback_and_no_rewrite(self):
        self.seed()
        before = self.path.read_bytes()
        r = self.post("/whitelist/add", bssid=A, name="Other")
        self.assertIn("duplicate", r.location)
        self.assertEqual(self.path.read_bytes(), before)

    def test_omitted_field_is_not_deletion(self):
        self.seed()
        self.assertEqual(self.post("/whitelist/edit", bssid=A, name=" Renamed ").status_code, 303)
        self.assertEqual(allowed_store.read(self.path)[0], {"name": " Renamed ", "bssid": A, "key": " neutral "})

    def test_explicit_blank_field_still_removes_value(self):
        self.seed()
        self.post("/whitelist/edit", bssid=A, key="")
        self.assertNotIn("key", allowed_store.read(self.path)[0])

    def test_missing_entry_feedback_no_write(self):
        self.seed()
        before = self.path.read_bytes()
        self.assertEqual(self.post("/whitelist/edit", bssid=B).status_code, 404)
        self.assertEqual(self.post("/whitelist/remove/" + B).status_code, 404)
        self.assertEqual(self.path.read_bytes(), before)

    def test_corruption_never_replaced(self):
        for raw in ("{", "{}", "[1]", '[{"bssid": 1}]',
                    json.dumps([{"bssid": A, "key": []}]),
                    json.dumps([{"bssid": A}, {"bssid": A}])):
            self.path.write_text(raw)
            self.assertEqual(self.client.get("/whitelist").status_code, 503)
            for url in ("/whitelist/add", "/whitelist/edit", "/whitelist/remove/" + A, "/whitelist/reset"):
                self.assertEqual(self.post(url, bssid=A).status_code, 503)
                self.assertEqual(self.path.read_text(), raw)

    def test_atomic_failure_retains_original(self):
        self.seed()
        before = self.path.read_bytes()
        with patch.object(power_store.os, "replace", side_effect=OSError("fixture")):
            r = self.post("/whitelist/add", bssid=B)
            self.assertEqual(r.status_code, 503)
            self.assertIn(b"not confirmed", r.data)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse(list(self.path.parent.glob(".fennec-state-*")))

    def test_concurrent_updates_keep_both(self):
        self.seed()
        barrier = threading.Barrier(2)
        results = []
        def add(value):
            with self.app.test_client() as c:
                with c.session_transaction() as s:
                    s["allowed_token"] = TOKEN
                barrier.wait(timeout=3)
                results.append(c.post("/whitelist/add", data={"bssid": value, "allowed_token": TOKEN}).status_code)
        threads = [threading.Thread(target=add, args=(value,)) for value in (B, C)]
        for t in threads: t.start()
        for t in threads: t.join(timeout=5)
        self.assertEqual(sorted(results), [303, 303])
        self.assertEqual({r["bssid"] for r in allowed_store.read(self.path)}, {A, B, C})

    def test_destructive_routes_require_post_and_token(self):
        self.seed()
        before = self.path.read_bytes()
        for url in ("/whitelist/remove/" + A, "/whitelist/reset", "/scan/vider/direct"):
            self.assertEqual(self.client.get(url).status_code, 405)
            self.assertEqual(self.client.post(url).status_code, 403)
            self.assertEqual(self.client.post(url, data={"allowed_token": "é"}).status_code, 403)
        self.assertEqual(self.path.read_bytes(), before)
        self.commands.assert_not_called()

    def test_selected_entry_removal_only_and_existing_activity_untouched(self):
        self.seed([{"bssid": A}, {"bssid": B}])
        self.assertEqual(self.post("/whitelist/remove/" + A).status_code, 303)
        self.assertEqual(allowed_store.read(self.path), [{"bssid": B}])
        self.assertIsNone(self.state["network"])
        self.assertEqual(self.state["active_mode"], "fixture")

    def test_reset_preserves_other_data(self):
        self.seed()
        self.cache.write_text('[{"bssid":"fixture"}]')
        before = self.cache.read_bytes()
        self.assertEqual(self.post("/whitelist/reset").status_code, 303)
        self.assertEqual(allowed_store.read(self.path), [])
        self.assertEqual(self.cache.read_bytes(), before)

    def test_scan_error_keeps_prior_cache_and_successful_empty_clears(self):
        self.cache.write_text(json.dumps([{"name": "Fixture", "bssid": A}]))
        before = self.cache.read_bytes()
        self.provider.side_effect = power_store.Unavailable()
        response = self.client.get("/scan?rescan=1", follow_redirects=True)
        self.assertIn(b"Scan not confirmed", response.data)
        self.assertEqual(self.cache.read_bytes(), before)
        self.provider.side_effect = None
        self.client.get("/scan?rescan=1")
        self.assertEqual(json.loads(self.cache.read_text()), [])

    def test_scan_boundary_failure_not_empty_success(self):
        self.commands.side_effect = OSError("fixture")
        with self.assertRaises(power_store.Unavailable):
            self.scan_boundary()
        self.commands.side_effect = None
        self.commands.return_value = SimpleNamespace(returncode=1, stdout="")
        with self.assertRaises(power_store.Unavailable):
            self.scan_boundary()
        self.commands.return_value.returncode = 0
        self.assertEqual(self.scan_boundary(), [])
        self.commands.return_value.stdout = "unrecognized fixture"
        with self.assertRaises(power_store.Unavailable):
            self.scan_boundary()

    def test_cached_and_saved_views_do_not_call_provider(self):
        for source in ("direct", "captures"):
            self.assertEqual(self.client.get("/scan?source=" + source).status_code, 200)
        self.provider.assert_not_called()
        self.commands.assert_not_called()

    def test_scan_clear_direct_only(self):
        self.seed()
        before = self.path.read_bytes()
        self.cache.write_text(json.dumps([{"name": "Fixture", "bssid": A}]))
        self.assertEqual(self.post("/scan/vider/direct").status_code, 303)
        self.assertEqual(json.loads(self.cache.read_text()), [])
        self.assertEqual(self.path.read_bytes(), before)
        self.commands.assert_not_called()

    def test_unknown_scan_source_no_clear(self):
        self.cache.write_text(json.dumps([{"bssid": A}]))
        before = self.cache.read_bytes()
        self.assertEqual(self.post("/scan/vider/unknown").status_code, 404)
        self.assertEqual(self.cache.read_bytes(), before)

    def test_saved_list_clear_only_mocked_and_reports_failure(self):
        self.commands.side_effect = OSError("fixture")
        response = self.post("/scan/vider/captures")
        self.assertIn("clear-failed", response.location)

    def test_existing_fixture_display_unchanged(self):
        self.seed()
        html = self.client.get("/whitelist").data
        self.assertIn(b"key saved", html)
        self.assertIn(b" neutral ", html)
        self.assertIn(b'name="key"', html)


if __name__ == "__main__":
    unittest.main()
