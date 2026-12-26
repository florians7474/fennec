"""Offline negative checks for benign status, stop acknowledgement and history.

Only reviewed read/status/denial functions are extracted. Service and engine
objects are inert mocks; no operation, network, or actual records are used.
"""
import ast
import importlib.util
import io
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call
from test_launcher import ROOT


def extract(path, names, env):
    tree = ast.parse((ROOT / path).read_text())
    nodes = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))
             and n.name in names]
    if len(nodes) != len(names):
        raise AssertionError("Missing or duplicate reviewed declaration")
    for node in nodes:
        node.decorator_list = []
    exec(compile(ast.Module(nodes, []), "<offline-fixture>", "exec"), env)
    return env


def engine(run=None, reader=None):
    return extract("scoutchi_engine.py", {"is_active", "_read_stats", "snapshot"},
                   dict(subprocess=SimpleNamespace(run=run or Mock(side_effect=OSError)),
                        open=reader or Mock(side_effect=OSError),
                        json=json, SERVICE="dummy.service", STATS_FILE="dummy.json",
                        detect_adapters=Mock(return_value=[])))


class Status(unittest.TestCase):
    def test_explicit_activity_observations(self):
        for code, output, expected in ((0, "active", True), (3, "inactive", False),
                                       (0, "inactive", None), (1, "active", None),
                                       (3, "failed", None), (3, "deactivating", None)):
            with self.subTest(code=code, output=output):
                run = Mock(return_value=SimpleNamespace(returncode=code, stdout=output))
                self.assertIs(engine(run)["is_active"](), expected)

    def test_state_query_error_unknown(self):
        self.assertIsNone(engine()["is_active"]())

    def test_stats_failure_does_not_claim_available_zero(self):
        env = engine(Mock(return_value=SimpleNamespace(returncode=0, stdout="active")))
        result = env["snapshot"]()
        self.assertTrue(result["active"])
        self.assertFalse(result["stats_available"])

    def test_real_zero_distinguished_from_missing(self):
        payload = dict(handshakes=0, pmkid=0, aps=0, deauth=0, recent=[])
        env = engine(reader=lambda *a, **k: io.StringIO(json.dumps(payload)))
        self.assertTrue(env["snapshot"]()["stats_available"])
        self.assertEqual(env["snapshot"]()["aps"], 0)

    def test_malformed_stats_not_available(self):
        for payload in ({}, {"aps": -1}, {"aps": "invalid"}, {"recent": [None]}):
            with self.subTest(payload=payload):
                env = engine(reader=lambda *a, **k: io.StringIO(json.dumps(payload)))
                self.assertFalse(env["snapshot"]()["stats_available"])


class StopAcknowledgement(unittest.TestCase):
    def fixture(self, states, stop):
        fake = SimpleNamespace(is_active=Mock(side_effect=states), stop=Mock(return_value=stop),
                               start=Mock(side_effect=AssertionError("No start may run")))
        logger = Mock()
        env = extract("app.py", {"scoutchi_toggle"},
                      dict(scoutchi_engine=fake, app_state={"active_mode":"scoutchi"},
                           log_event=logger, redirect=lambda x:x, request=SimpleNamespace(args={}),
                           _activity_transition=SimpleNamespace(is_pending=lambda owner:False, confirm_stop=Mock()),
                           _activity_states=lambda:{"scoutchi":"idle"},
                           url_for=lambda page, **kw: (page,kw)))
        return env, fake, logger

    def test_unknown_state_refuses_transition(self):
        env, fake, log = self.fixture([None], False)
        self.assertEqual(env["scoutchi_toggle"](), ("scoutchi", {"err":"state"}))
        fake.stop.assert_not_called(); fake.start.assert_not_called()
        self.assertEqual(env["app_state"]["active_mode"], "scoutchi")
        log.assert_called_once_with("scoutchi","warn","Scoutchi state unconfirmed")

    def test_explicit_stop_from_unknown_never_starts(self):
        env,fake,log=self.fixture([None,False],True)
        env['request'].args={'intent':'stop'}
        self.assertEqual(env['scoutchi_toggle'](),('scoutchi',{}))
        fake.stop.assert_called_once();fake.start.assert_not_called()
        self.assertIsNone(env['app_state']['active_mode'])
    def test_explicit_stop_from_unknown_requires_idle_evidence(self):
        env,fake,log=self.fixture([None,None],True)
        env['request'].args={'intent':'stop'}
        self.assertEqual(env['scoutchi_toggle'](),('scoutchi',{'err':'stop'}))
        fake.stop.assert_called_once();fake.start.assert_not_called()
        self.assertEqual(env['app_state']['active_mode'],'scoutchi')

    def test_failed_stop_not_confirmed(self):
        env, fake, log = self.fixture([True], False)
        self.assertEqual(env["scoutchi_toggle"](), ("scoutchi", {"err":"stop"}))
        self.assertEqual(env["app_state"]["active_mode"], "scoutchi")
        fake.stop.assert_called_once_with(); fake.start.assert_not_called()
        log.assert_called_once_with("scoutchi","warn","Scoutchi stop unconfirmed")

    def test_successful_command_with_unknown_or_busy_observation_not_confirmed(self):
        for after in (None, True):
            with self.subTest(after=after):
                env, fake, log = self.fixture([True, after], True)
                self.assertEqual(env["scoutchi_toggle"](), ("scoutchi", {"err":"stop"}))
                self.assertEqual(env["app_state"]["active_mode"], "scoutchi")
                fake.start.assert_not_called()
                log.assert_called_once_with("scoutchi","warn","Scoutchi stop unconfirmed")

    def test_confirmed_stop_preserves_existing_success(self):
        env, fake, log = self.fixture([True, False], True)
        self.assertEqual(env["scoutchi_toggle"](), ("scoutchi", {}))
        self.assertIsNone(env["app_state"]["active_mode"])
        fake.start.assert_not_called()
        log.assert_called_once_with("scoutchi","info","Scoutchi stopped")


class EchoData(unittest.TestCase):
    def reader(self, reader):
        return extract("app.py", {"WardriveSnapshot", "load_wardrive"},
                       dict(open=reader,json=json,WARDRIVE_FILE="dummy.json"))["load_wardrive"]()

    def test_missing_and_empty_data_are_distinct(self):
        empty = self.reader(lambda *a, **k: io.StringIO("{}"))
        unavailable = self.reader(Mock(side_effect=OSError))
        self.assertEqual(empty, unavailable)
        self.assertTrue(empty.available)
        self.assertFalse(unavailable.available)

    def test_corrupt_data_unavailable(self):
        for value in ("invalid", "[]", '{"dummy":null}'):
            with self.subTest(value=value):
                self.assertFalse(self.reader(lambda *a, **k: io.StringIO(value)).available)

    def test_unavailable_source_not_logged_as_empty(self):
        data = self.reader(Mock(side_effect=OSError))
        log = Mock()
        env = extract("app.py", {"map_view"},
                      dict(load_whitelist=lambda:[],load_wardrive=lambda:data,
                           raton_engine=SimpleNamespace(load_verdicts=lambda:{}),
                           read_handshakes=lambda:[],log_echo_health=log,
                           render_template=lambda page,**kw:kw))
        result = env["map_view"]()
        self.assertFalse(result["source_available"])
        log.assert_called_once_with("unavailable",0)

    def test_unavailable_register_does_not_block_passive_view(self):
        class RegisterUnavailable(Exception):
            pass
        provider = Mock(return_value={})
        env = extract("app.py", {"map_view"},
                      dict(load_whitelist=Mock(side_effect=RegisterUnavailable),
                           allowed_store=SimpleNamespace(Unavailable=RegisterUnavailable),
                           load_wardrive=provider,
                           raton_engine=SimpleNamespace(load_verdicts=lambda:{}),
                           read_handshakes=lambda:[],log_echo_health=Mock(),
                           render_template=lambda page,**kw:kw))
        result = env["map_view"]()
        self.assertFalse(result["whitelist_available"])
        self.assertTrue(result["source_available"])
        provider.assert_called_once()

    def test_public_offline_prefetch_refused(self):
        env = extract("app.py", {"tiles_save", "tiles_status"},
                      dict(jsonify=lambda **kw:kw))
        payload, code = env["tiles_save"]()
        self.assertEqual(code,403)
        self.assertFalse(payload["available"])
        self.assertFalse(env["tiles_status"]()["available"])


spec = importlib.util.spec_from_file_location("history_under_test", ROOT/"activity_history.py")
history = importlib.util.module_from_spec(spec)
spec.loader.exec_module(history)


def event(t, msg, mod="scoutchi"):
    return {"t":t,"mod":mod,"msg":msg,"private":"not returned"}


class JournalSummary(unittest.TestCase):
    def test_recorded_interval_only(self):
        rows = history.summarize_sessions([event(30,"Scoutchi stopped"),
                                           event(10,"Scoutchi sweeping")])
        self.assertEqual(rows,[dict(start=10,end=30,duration=20,state="Recorded stop")])

    def test_missing_stop_not_inferred(self):
        self.assertEqual(history.summarize_sessions([event(10,"Scoutchi sweeping")])[0],
                         dict(start=10,end=None,duration=None,state="No recorded stop"))

    def test_unconfirmed_stop_not_inferred(self):
        rows = history.summarize_sessions([event(10,"Scoutchi sweeping"),
                                           event(20,"Scoutchi stop unconfirmed")])
        self.assertEqual(rows,[dict(start=10,end=None,duration=None,state="Unconfirmed")])

    def test_duplicate_start_marks_prior_interval_incomplete(self):
        rows = history.summarize_sessions([event(10,"Scoutchi sweeping"),
                                           event(20,"Scoutchi sweeping")])
        self.assertEqual(rows[1]["state"],"Incomplete")
        self.assertIsNone(rows[1]["duration"])

    def test_unrelated_or_malformed_events_never_copied(self):
        rows=history.summarize_sessions([event(1,"Scoutchi sweeping","other"),
                                       event(2,"synthetic identifier"),
                                       event("bad","Scoutchi sweeping"),
                                       event(10**400,"Scoutchi sweeping"),
                                       event(5,"Scoutchi stopped")])
        self.assertEqual(rows,[dict(start=None,end=5,duration=None,state="Incomplete")])
        self.assertNotIn("private",repr(rows))

    def test_history_view_reads_only_journal(self):
        tree=ast.parse((ROOT/"app.py").read_text())
        node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=="scoutchi_session_history")
        calls={ast.unparse(c.func) for c in ast.walk(node) if isinstance(c,ast.Call)}
        self.assertEqual(calls,{"summarize_sessions","read_events"})


if __name__=="__main__":
    unittest.main(verbosity=2)
