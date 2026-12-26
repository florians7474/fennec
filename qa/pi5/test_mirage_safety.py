"""Defensive checks only; isolated functions, mock observations and dummy records.
No live app import, device/service command, portal runtime or real database.
"""
import ast
import io
import json
import os
import re
import sys
import subprocess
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
            _mirage_reset_failed_after_stop=Mock(return_value=False),
            _activity_transition=SimpleNamespace(confirm_stop=Mock()),
            _activity_states=Mock(return_value={"mirage":"idle"}),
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
    def test_failed_mirage_unit_is_recovered_only_after_both_stop_commands(self):
        env=self.fixture([True,True],True)
        env["mirage_observations"].return_value={"fennec-mirage-deauth.service":"idle","fennec-mirage.service":"unknown"}
        env["mirage_portal_locked"].side_effect=[True,False]
        env["_mirage_reset_failed_after_stop"].return_value=True
        self.assertNotIn("err",env["mirage_stop"]())
        env["_mirage_reset_failed_after_stop"].assert_called_once_with("fennec-mirage.service")
        env["_activity_transition"].confirm_stop.assert_called_once_with("mirage",{"mirage":"idle"})
        self.assertIsNone(env["app_state"]["active_mode"])

    def test_failed_stop_command_never_resets(self):
        env=self.fixture([True,False],True)
        self.assertEqual(env["mirage_stop"]()["err"],"stop_unconfirmed")
        env["_mirage_reset_failed_after_stop"].assert_not_called()
        env["_activity_transition"].confirm_stop.assert_not_called()

    def test_secondary_stop_unknown(self):
        env=self.fixture([True],True)
        self.assertEqual(env["mirage_deauth_stop"]()["err"],"deauth_stop_unconfirmed")


class FailedStopRecovery(unittest.TestCase):
    unit="fennec-mirage.service"
    def fixture(self, **overrides):
        values=dict(Id=self.unit,LoadState="loaded",ActiveState="failed",SubState="failed",
            MainPID="0",ControlPID="0",ControlGroup="",TasksCurrent="[not set]",
            KillMode="control-group",Slice="system.slice")
        values.update(overrides)
        text="\n".join(f"{key}={value}" for key,value in values.items())
        runner=Mock(side_effect=[SimpleNamespace(returncode=0,stdout=text),SimpleNamespace(returncode=0)])
        env=isolated(["_mirage_reset_failed_after_stop"],dict(
            subprocess=SimpleNamespace(run=runner,SubprocessError=subprocess.SubprocessError),
            has_request_context=lambda:True,g=SimpleNamespace(activity_transition_held=True,activity_stop_only=True),
            _mirage_cgroup_empty=Mock(return_value=True),read_unit_states=Mock(return_value={self.unit:"idle"}),
            print=Mock()))
        return env,runner

    def test_real_report_shape_recovers_after_empty_cgroup_check(self):
        env,runner=self.fixture()
        self.assertTrue(env["_mirage_reset_failed_after_stop"](self.unit))
        env["_mirage_cgroup_empty"].assert_called_once_with(self.unit,"")
        self.assertEqual(runner.call_args_list[1].args[0],
                         ["sudo","-n","/usr/bin/systemctl","reset-failed",self.unit])
        env["read_unit_states"].assert_called_once_with((self.unit,))

    def test_refuses_live_or_incomplete_failed_state(self):
        for fields in ({"ActiveState":"active"},{"MainPID":"12"},{"ControlPID":"12"},
                       {"TasksCurrent":"2"},{"KillMode":"process"},{"Slice":"user.slice"},
                       {"LoadState":"not-found"},{"SubState":"dead"},{"Id":"other.service"}):
            with self.subTest(fields=fields):
                env,runner=self.fixture(**fields)
                self.assertFalse(env["_mirage_reset_failed_after_stop"](self.unit))
                self.assertEqual(runner.call_count,1)

    def test_refuses_populated_or_unknown_group(self):
        env,runner=self.fixture()
        env["_mirage_cgroup_empty"].return_value=False
        self.assertFalse(env["_mirage_reset_failed_after_stop"](self.unit))
        self.assertEqual(runner.call_count,1)

    def test_reset_ack_is_not_confirmation(self):
        env,runner=self.fixture()
        env["read_unit_states"].return_value={self.unit:"unknown"}
        self.assertFalse(env["_mirage_reset_failed_after_stop"](self.unit))

    def test_refuses_outside_stop_context_and_other_units(self):
        env,runner=self.fixture()
        self.assertFalse(env["_mirage_reset_failed_after_stop"]("bjorn.service"))
        env["g"].activity_stop_only=False
        self.assertFalse(env["_mirage_reset_failed_after_stop"](self.unit))
        runner.assert_not_called()

    def test_cgroup_events_must_indicate_recursive_emptiness(self):
        for content,expected in (("populated 0\nfrozen 0\n",True),("populated 1\n",False),
                                 ("frozen 0\n",False),("populated 0\npopulated 1\n",False)):
            with self.subTest(content=content):
                env=isolated(["_mirage_cgroup_empty"],dict(os=SimpleNamespace(stat=Mock()),
                    open=lambda *a,**k:io.StringIO(content)))
                self.assertIs(env["_mirage_cgroup_empty"](self.unit,"/system.slice/"+self.unit),expected)

    def test_missing_cgroup_allowed_only_with_explicit_empty_control_group(self):
        def stat(path):
            if path.endswith(self.unit):
                raise FileNotFoundError
            return object()
        env=isolated(["_mirage_cgroup_empty"],dict(os=SimpleNamespace(stat=stat),
                    open=Mock(side_effect=FileNotFoundError)))
        self.assertTrue(env["_mirage_cgroup_empty"](self.unit,""))
        self.assertFalse(env["_mirage_cgroup_empty"](self.unit,"/system.slice/"+self.unit))
        self.assertFalse(env["_mirage_cgroup_empty"](self.unit,"/other/"+self.unit))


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
