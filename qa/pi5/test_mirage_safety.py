"""Defensive checks only; isolated functions, mock observations and dummy records.
No live app import, device/service command, portal runtime or real database.
"""
import ast
import io
import json
import os
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT=Path(os.environ.get("FENNEC_ROOT",".")).resolve()
TREE=ast.parse((ROOT/"app.py").read_text())
DEFS={node.name:node for node in TREE.body if isinstance(node,ast.FunctionDef)}

def isolated(names,env):
    nodes=[]
    for name in names:
        node=ast.parse(ast.unparse(DEFS[name])).body[0]
        node.decorator_list=[]
        nodes.append(node)
    exec(compile(ast.Module(body=nodes,type_ignores=[]),"<isolated-mirage>","exec"),env)
    return env

def called(name):
    return {ast.unparse(c.func) for c in ast.walk(DEFS[name]) if isinstance(c,ast.Call)}

class Observation(unittest.TestCase):
    def fixture(self,states):
        return isolated(["mirage_observations","mirage_portal_locked"],
                        {"read_unit_states":Mock(return_value=states)})
    def test_idle_only_when_both_known(self):
        env=self.fixture({"fennec-mirage.service":"idle","fennec-mirage-deauth.service":"idle"})
        self.assertFalse(env["mirage_portal_locked"]())
    def test_unknown_unit_locks_changes(self):
        for state in [{},{"fennec-mirage.service":"idle"},
                      {"fennec-mirage.service":"unknown","fennec-mirage-deauth.service":"idle"},
                      {"fennec-mirage.service":"idle","fennec-mirage-deauth.service":"busy"}]:
            with self.subTest(state=state):
                self.assertTrue(self.fixture(state)["mirage_portal_locked"]())
    def test_existing_change_handlers_have_restrictive_gate(self):
        for name in ("mirage_portal_apply","mirage_portal_upload","mirage_portal_reset"):
            self.assertIn("mirage_portal_locked",called(name))
            self.assertIn("is_active",called(name))
    def test_existing_preview_does_not_mutate_services(self):
        self.assertFalse(called("mirage_portal_content") & {"_systemctl","start","stop","subprocess.run"})
        self.assertFalse(called("mirage_portal_library_content") & {"_systemctl","start","stop","subprocess.run"})

class StopAcknowledgement(unittest.TestCase):
    def fixture(self,results,locked):
        return isolated(["mirage_stop","mirage_deauth_stop"],dict(
            _systemctl=Mock(side_effect=results),mirage_portal_locked=Mock(return_value=locked),
            mirage_observations=Mock(return_value={"fennec-mirage-deauth.service":"unknown"}),
            app_state={"active_mode":"mirage"},redirect=lambda x:x,url_for=lambda page,**kw:kw))
    def test_failed_first_stop_still_attempts_existing_second_stop(self):
        env=self.fixture([False,True],False)
        self.assertEqual(env["mirage_stop"]()["err"],"stop_unconfirmed")
        self.assertEqual(env["_systemctl"].call_count,2)
        self.assertEqual(env["app_state"]["active_mode"],"mirage")
    def test_successful_command_does_not_prove_exit(self):
        env=self.fixture([True,True],True)
        self.assertEqual(env["mirage_stop"]()["err"],"stop_unconfirmed")
        self.assertEqual(env["app_state"]["active_mode"],"mirage")
    def test_confirmed_idle_preserves_old_clear(self):
        env=self.fixture([True,True],False)
        self.assertNotIn("err",env["mirage_stop"]())
        self.assertIsNone(env["app_state"]["active_mode"])
    def test_secondary_stop_unknown(self):
        env=self.fixture([True],True)
        self.assertEqual(env["mirage_deauth_stop"]()["err"],"deauth_stop_unconfirmed")

class Metadata(unittest.TestCase):
    def test_invalid_metadata_is_unavailable(self):
        for value in (None,[],{"bssid":[]},{"security":123},{"pmf":{}}):
            env=isolated(["mirage_metadata"],dict(open=lambda *a,**k:io.StringIO(json.dumps(value)),json=json))
            self.assertIsNone(env["mirage_metadata"]())
    def test_missing_metadata_is_unavailable(self):
        env=isolated(["mirage_metadata"],dict(open=Mock(side_effect=OSError),json=json))
        self.assertIsNone(env["mirage_metadata"]())
    def test_portal_summary_invalid_slug_cannot_crash(self):
        env=isolated(["mirage_portal_info"],dict(
            open=lambda *a,**k:io.StringIO('{"kind":"builtin","slug":[],"label":{}}'),
            json=json,os=SimpleNamespace(walk=lambda _:[],path=SimpleNamespace(
                isfile=lambda _:True,join=lambda *p:"/".join(p))),
            MIRAGE_PORTAL_META="fixture",MIRAGE_PORTAL_DIR="fixture",
            MIRAGE_PORTAL_LABELS={},_human_bytes=str))
        self.assertIsNone(env["mirage_portal_info"]()["slug"])

class PreviewBoundary(unittest.TestCase):
    def test_preview_security_headers_and_scoped_source(self):
        env=isolated(["mirage_preview_headers"],dict(request=SimpleNamespace(host_url="http://fixture.invalid:5000/"),re=re))
        response=env["mirage_preview_headers"](SimpleNamespace(headers={}),"/mirage/portal/content/")
        csp=response.headers["Content-Security-Policy"]
        self.assertIn("default-src http://fixture.invalid:5000/mirage/portal/content/ data:",csp)
        for value in ("sandbox;","script-src 'none'","form-action 'none'","frame-src 'none'","connect-src 'none'"):
            self.assertIn(value,csp)
        self.assertNotIn("default-src 'self'",csp)
        self.assertEqual(response.headers["Cache-Control"],"no-store")
        self.assertEqual(response.headers["Referrer-Policy"],"no-referrer")
    def test_invalid_origin_fails_closed(self):
        env=isolated(["mirage_preview_headers"],dict(request=SimpleNamespace(host_url="http://[invalid/"),re=re))
        response=env["mirage_preview_headers"](SimpleNamespace(headers={}),"/mirage/portal/content/")
        self.assertIn("default-src 'none';",response.headers["Content-Security-Policy"])
    def test_both_content_routes_use_same_boundary(self):
        self.assertIn("mirage_preview_headers",called("mirage_portal_content"))
        self.assertIn("mirage_preview_headers",called("mirage_portal_library_content"))

class ReadSafety(unittest.TestCase):
    def fixture(self,opener):
        return isolated(["mirage_read_response","mirage_clients","mirage_credentials","mirage_handshake"],
                        dict(open=opener,jsonify=lambda payload:SimpleNamespace(payload=payload,headers={}),
                             mirage_metadata=lambda:None))
    def test_missing_lease_read_is_not_empty_and_cached(self):
        response,status=self.fixture(Mock(side_effect=OSError))["mirage_clients"]()
        self.assertEqual(status,503)
        self.assertEqual(response.headers["Cache-Control"],"no-store")
        self.assertNotEqual(response.payload,[])
    def test_missing_target_never_opens_database(self):
        fake=SimpleNamespace(connect=Mock(side_effect=AssertionError("No database read")),Error=OSError)
        with patch.dict(sys.modules,sqlite3=fake):
            response,status=self.fixture(Mock(side_effect=OSError))["mirage_credentials"]()
        fake.connect.assert_not_called()
        self.assertEqual(status,503)
        self.assertEqual(response.headers["Cache-Control"],"no-store")
    def test_legacy_schema_no_unscoped_fallback(self):
        class MockDBError(Exception):pass
        connection=Mock();connection.cursor.return_value.execute.side_effect=MockDBError()
        fake=SimpleNamespace(connect=Mock(return_value=connection),Error=MockDBError)
        with patch.dict(sys.modules,sqlite3=fake):
            response,status=self.fixture(lambda *a,**k:io.StringIO("fixture\n"))["mirage_credentials"]()
        self.assertEqual(status,503)
        self.assertEqual(connection.cursor.return_value.execute.call_count,1)
        self.assertIn("WHERE essid = ?",connection.cursor.return_value.execute.call_args.args[0])
        connection.close.assert_called_once()
        self.assertEqual(response.headers["Cache-Control"],"no-store")
    def test_unknown_metadata_does_not_run_existing_capture_inspection(self):
        response,status=self.fixture(lambda *a,**k:io.StringIO("fixture\n"))["mirage_handshake"]()
        self.assertEqual(status,503)
        self.assertNotIn("captured",response.payload)

if __name__=="__main__":
    unittest.main(verbosity=2)
