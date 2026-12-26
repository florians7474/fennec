"""Cross-component fault injection using temporary files and inert providers only."""
import ast
import importlib.util
import pathlib
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from test_launcher import ROOT
from test_bjorn_hugin_integration import isolate

sys.path.insert(0, str(ROOT))
import activity_safety as safety
import activity_history
import power_store
import service_health

def idle():
    return dict.fromkeys(safety.OWNER_UNITS, safety.IDLE)

class JournalIsolation(unittest.TestCase):
    def test_invalid_journal_preserves_data_and_independent_view(self):
        for raw in (b'[{"t":', b'[null]', b'{"bad":true}'):
            with self.subTest(raw=raw), tempfile.TemporaryDirectory() as d:
                f=pathlib.Path(d)/"events.json"
                f.write_bytes(raw)
                env=isolate("app.py",{"read_events","scoutchi_session_history","scoutchi",
                    "scoutchi_history","sly_history","render_session_history"},
                    dict(EVENTS_FILE=f, _events_lock=threading.Lock(), power_store=power_store,
                         summarize_sessions=activity_history.summarize_sessions,
                         load_whitelist=lambda:[], request=SimpleNamespace(args={}),
                         render_template=lambda template,**kwargs:(template,kwargs)))
                self.assertEqual(env["scoutchi_session_history"](),([],False))
                self.assertFalse(env["scoutchi"]()[1]["history_available"])
                for name in ("scoutchi_history","sly_history"):
                    self.assertFalse(env[name]()[1]["available"])
                self.assertEqual(f.read_bytes(),raw)

    def test_healthy_empty_journal_is_not_unavailable(self):
        with tempfile.TemporaryDirectory() as d:
            f=pathlib.Path(d)/"events.json"; f.write_text("[]")
            e=isolate("app.py",{"read_events","scoutchi_session_history"},
                dict(EVENTS_FILE=f,_events_lock=threading.Lock(),power_store=power_store,
                     summarize_sessions=activity_history.summarize_sessions))
            self.assertEqual(e["scoutchi_session_history"](),([],True))

class ReservationRecovery(unittest.TestCase):
    def fixture(self, states, *, stop_result=True, observed=None, pending=True, intent=None):
        lock=safety.TransitionLock()
        if pending: self.assertIsNone(lock.check("scoutchi",idle()))
        fake=SimpleNamespace(is_active=Mock(side_effect=states),stop=Mock(return_value=stop_result),
                             start=Mock(return_value=False))
        e=isolate("app.py",{"scoutchi_toggle","_network_idle"},
            dict(scoutchi_engine=fake, _activity_transition=lock,
                _activity_states=lambda:idle() if observed is None else observed,
                OWNER_UNITS=safety.OWNER_UNITS, app_state={"active_mode":None},
                log_event=Mock(), redirect=lambda x:x,url_for=lambda page,**kw:kw,
                request=SimpleNamespace(args={} if intent is None else {"intent":intent}),
                SERVICES={},vigie_monitor=SimpleNamespace(monitor_state={"active":False}),
                _require_activity_idle=lambda owner:lock.check(owner,idle())))
        return e,fake,lock
    def test_pending_stop_reconciles_then_network_idle(self):
        e,fake,lock=self.fixture([False,False])
        self.assertFalse(e["_network_idle"]())
        self.assertEqual(e["scoutchi_toggle"](),{})
        self.assertTrue(e["_network_idle"]())
        fake.start.assert_not_called()
    def test_pending_stop_uncertain_evidence_keeps_reservation(self):
        e,fake,lock=self.fixture([False,False],observed={})
        self.assertEqual(e["scoutchi_toggle"](),{"err":"stop"})
        self.assertTrue(lock.has_pending)
        self.assertFalse(e["_network_idle"]())
        fake.start.assert_not_called()
    def test_failed_stop_keeps_reservation(self):
        e,fake,lock=self.fixture([False],stop_result=False)
        self.assertEqual(e["scoutchi_toggle"](),{"err":"stop"})
        self.assertTrue(lock.has_pending)
        fake.start.assert_not_called()
    def test_stale_explicit_stop_never_starts(self):
        e,fake,lock=self.fixture([False,False],pending=False,intent="stop")
        self.assertEqual(e["scoutchi_toggle"](),{})
        fake.start.assert_not_called()
    def test_failed_start_only_cleans_up_without_retry(self):
        e,fake,lock=self.fixture([False,False],pending=False)
        self.assertEqual(e["scoutchi_toggle"](),{"err":"start"})
        fake.start.assert_called_once(); fake.stop.assert_called_once()
        self.assertFalse(lock.has_pending)
        self.assertTrue(e["_network_idle"]())
    def test_no_idle_timeout_can_clear_reservation(self):
        lock=safety.TransitionLock();lock.check("scoutchi",idle())
        for _ in range(1000):lock.observe(idle())
        self.assertTrue(lock.has_pending)
        self.assertEqual(lock.check("bjorn",idle())[0],503)

class LocalStopRecovery(unittest.TestCase):
    def fixture(self, owner, states, *, ok=True, local=True, held=True):
        lock=safety.TransitionLock()
        lock.check(owner,idle())
        stop=Mock(return_value=ok)
        engine=SimpleNamespace(stop=Mock(return_value=ok))
        blocked=Mock(side_effect=PermissionError)
        e=isolate("app.py",{"connection_recover","_network_idle"},
            dict(_is_local=lambda:local,_check_allowed_token=Mock(),
                 g=SimpleNamespace(activity_transition_held=held), abort=blocked,
                 _activity_transition=lock, OWNER_UNITS=safety.OWNER_UNITS,
                 _activity_states=lambda:states,_systemctl=stop,
                 raton_engine=engine,vigie_monitor=engine,
                 _network_redirect=lambda page,code:code))
        return e,lock,stop,engine
    def test_all_known_owners_stop_only_when_confirmed(self):
        for owner in safety.OWNER_UNITS:
            with self.subTest(owner=owner):
                e,lock,stop,engine=self.fixture(owner,idle())
                self.assertEqual(e["connection_recover"](),"stop_recovered")
                self.assertFalse(lock.has_pending)
                self.assertTrue(all(c.args[0]=="stop" for c in stop.call_args_list))
                e["_check_allowed_token"].assert_called_once()
    def test_failed_or_unknown_does_not_clear(self):
        for states,ok in ((idle(),False),({},True)):
            e,lock,stop,engine=self.fixture("scoutchi",states,ok=ok)
            self.assertEqual(e["connection_recover"](),"stop_pending")
            self.assertTrue(lock.has_pending)
    def test_other_busy_stays_blocked(self):
        states=idle();states["mole"]=safety.BUSY
        e,lock,stop,engine=self.fixture("scoutchi",states)
        self.assertEqual(e["connection_recover"](),"stop_pending")
        self.assertFalse(lock.has_pending)
        self.assertFalse(e["_network_idle"]())
    def test_remote_and_unserialized_refused(self):
        for local,held in ((False,True),(True,False)):
            e,lock,stop,engine=self.fixture("scoutchi",idle(),local=local,held=held)
            with self.assertRaises(PermissionError):e["connection_recover"]()
            stop.assert_not_called();engine.stop.assert_not_called()
            self.assertTrue(lock.has_pending)

class OldActivityPreservation(unittest.TestCase):
    def test_invalid_prerequisite_does_not_stop_existing_activity(self):
        engine=SimpleNamespace(monitor_state={"active":True},stop=Mock())
        env=isolate("app.py",{"toggle"},dict(MODES={"bjorn":{}},vigie_monitor=engine,
            request=SimpleNamespace(args={}),app_state={"active_mode":"vigie"},
            bjorn_wifi_gate=lambda:(False,"test"), redirect=lambda x:x,url_for=lambda page,**kw:kw,
            stop=Mock(),start=Mock()))
        self.assertEqual(env["toggle"]("bjorn"),{"name":"bjorn","err":"test"})
        engine.stop.assert_not_called();env["stop"].assert_not_called();env["start"].assert_not_called()

class CrashObservations(unittest.TestCase):
    def test_only_read_only_query(self):
        runner=Mock(return_value=SimpleNamespace(returncode=0,stdout=
            "Id=a.service\nLoadState=loaded\nActiveState=failed\n\n"
            "Id=b.service\nLoadState=loaded\nActiveState=inactive\n"))
        self.assertEqual(service_health.failed_units(("a.service","b.service","c.service"),runner),
                         {"a.service":True,"b.service":False,"c.service":None})
        self.assertEqual(runner.call_args.args[0][:2],["systemctl","show"])
    def test_duplicate_invalid_results_unknown(self):
        runner=Mock(return_value=SimpleNamespace(returncode=0,stdout=
            "Id=a.service\nLoadState=loaded\nActiveState=failed\n\n"
            "Id=a.service\nLoadState=loaded\nActiveState=active\n"))
        self.assertEqual(service_health.failed_units(("a.service",),runner),{"a.service":None})
    def test_crash_repeat_unknown_and_recovery(self):
        journal=service_health.CrashJournal()
        units={"one":("a",),"two":("b",)}
        report=Mock(return_value=True)
        for states in ({"a":True,"b":True},{"a":True,"b":True},{"a":None},{"a":True}):
            journal.update(units,states,report)
        self.assertEqual(report.call_count,2)
        journal.update(units,{"a":False},report)
        self.assertEqual(journal.update(units,{"a":True},report),{"one"})
        self.assertEqual(report.call_count,3)
    def test_failed_write_retries_on_next_observation(self):
        journal=service_health.CrashJournal()
        report=Mock(side_effect=[False,True,True])
        for _ in range(3):journal.update({"one":("a",)},{"a":True},report)
        self.assertEqual(report.call_count,2)
    def test_all_service_owners_in_mapping(self):
        source=ast.parse((ROOT/"app.py").read_text())
        node=next(n for n in source.body if isinstance(n,ast.Assign) and
            any(isinstance(t,ast.Name) and t.id=="MODULE_SERVICE" for t in n.targets))
        self.assertIn("OWNER_UNITS.items()",ast.unparse(node))

class InstalledConsistency(unittest.TestCase):
    def test_matching_different_missing_and_nonexecutable(self):
        spec=importlib.util.spec_from_file_location("check_installed",ROOT/"scripts/check-installed.py")
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as d:
            root=pathlib.Path(d);sysdir=root/"system";binpath=root/"bin";sysdir.mkdir();binpath.mkdir()
            (root/"install.sh").write_text('sudo cp "$SYS/example" /usr/local/bin/example\n')
            (sysdir/"example").write_text("fixture")
            (sysdir/"fennec-bjorn-console").write_text("__HOME__")
            (binpath/"fennec-bjorn-console").write_text("/fixture")
            (binpath/"fennec-bjorn-console").chmod(0o755)
            compare=lambda:dict(module.compare(root,binpath,"/fixture"))
            self.assertEqual(compare()["example"],"MISSING OR NOT REGULAR")
            dst=binpath/"example";dst.write_text("old")
            self.assertEqual(compare()["example"],"DIFFERENT")
            dst.write_text("fixture")
            self.assertEqual(compare()["example"],"NOT EXECUTABLE")
            dst.chmod(0o755)
            self.assertEqual(compare(),{"example":"OK","fennec-bjorn-console":"OK"})
            dst.unlink();dst.symlink_to(sysdir/"example")
            self.assertEqual(compare()["example"],"MISSING OR NOT REGULAR")

if __name__=="__main__":
    unittest.main(verbosity=2)
