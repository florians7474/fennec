"""Offline checks of defensive observations and journal summaries only.
No application import, credential store or device operations.
The stop regression uses an inert local Python child only.
"""
import ast
import importlib.util
import json
import subprocess
import sys
import time
import os
from pathlib import Path
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

ROOT=Path(os.environ.get("FENNEC_ROOT",".")).resolve()
sys.path.insert(0,str(ROOT))
from progress_observation import ProgressObservation
def isolate(filename,names,env):
    tree=ast.parse((ROOT/filename).read_text())
    selected=[]
    for node in tree.body:
        if isinstance(node,ast.FunctionDef) and node.name in names:
            node.decorator_list=[]
            selected.append(node)
    assert len(selected)==len(names)
    exec(compile(ast.Module(body=selected,type_ignores=[]),filename,"exec"),env)
    return env

class Observation(unittest.TestCase):
    def fixture(self,flag=False,worker=None,proc=None):
        state={"active":flag,"finished":False,"stopped":False}
        env=isolate("raton_engine.py",{"activity_observation","stop_observation","_wait_stop","stop"},
                    dict(crack_state=state,_worker=worker,_proc=proc,
                         _stop_phase="not-requested",time=time))
        return env,state
    def test_idle_only_when_all_known_idle(self):
        env,_=self.fixture()
        self.assertIs(env["activity_observation"](),False)
    def test_worker_outlives_flag(self):
        env,_=self.fixture(worker=SimpleNamespace(is_alive=lambda:True))
        self.assertIs(env["activity_observation"](),True)
    def test_process_outlives_flag(self):
        env,_=self.fixture(proc=SimpleNamespace(poll=lambda:None))
        self.assertIs(env["activity_observation"](),True)
    def test_unknown_flag(self):
        env,_=self.fixture(flag=None)
        self.assertIsNone(env["activity_observation"]())
    def test_observation_failure(self):
        env,_=self.fixture(proc=SimpleNamespace(poll=Mock(side_effect=OSError)))
        self.assertIsNone(env["activity_observation"]())
    def test_stop_request_not_acknowledged_on_alive_mock(self):
        proc=Mock();proc.poll.return_value=None
        env,state=self.fixture(flag=True,proc=proc)
        self.assertIs(env["stop"](),False);self.assertFalse(state["finished"])
        self.assertTrue(state["stopped"]);proc.terminate.assert_called_once()
    def test_stop_failure_does_not_claim_idle(self):
        proc=Mock();proc.poll.return_value=None;proc.terminate.side_effect=OSError
        env,state=self.fixture(flag=True,proc=proc)
        self.assertIs(env["stop"](),False);self.assertTrue(state["active"]);self.assertFalse(state["finished"])
    def test_stop_confirmed_only_if_idle(self):
        env,state=self.fixture()
        self.assertIs(env["stop"](),True);self.assertTrue(state["finished"])

    def delayed_fixture(self, delay, *, unknown=False):
        now=[0.0]
        clock=SimpleNamespace(monotonic=lambda:now[0], sleep=lambda duration:now.__setitem__(0,now[0]+duration))
        worker=SimpleNamespace(is_alive=lambda:now[0]<delay)
        proc=Mock()
        proc.poll.side_effect=lambda:None if now[0]<delay else 0
        env,state=self.fixture(flag=True,worker=worker,proc=proc)
        env['time']=clock
        if unknown:
            env['activity_observation']=Mock(return_value=None)
        return env,state,proc,now
    def test_explicit_stop_waits_for_observed_exit(self):
        env,state,proc,now=self.delayed_fixture(0.25)
        self.assertIs(env['stop'](wait_timeout=2.0),True)
        self.assertTrue(state['finished'])
        self.assertGreaterEqual(now[0],0.25)
        proc.terminate.assert_called_once()
    def test_explicit_stop_does_not_confirm_live_worker_at_deadline(self):
        env,state,proc,now=self.delayed_fixture(10)
        self.assertIs(env['stop'](wait_timeout=20.0),False)
        self.assertFalse(state['finished'])
        self.assertAlmostEqual(now[0],4.0)
        proc.terminate.assert_called_once()
        proc.kill.assert_called_once()
    def test_explicit_stop_unknown_at_deadline_is_not_idle(self):
        env,state,proc,now=self.delayed_fixture(0.1,unknown=True)
        self.assertIs(env['stop'](wait_timeout=2.0),False)
        self.assertFalse(state['finished'])
        self.assertAlmostEqual(now[0],2.0)
        proc.terminate.assert_called_once()
    def test_existing_default_remains_immediate(self):
        env,state,proc,now=self.delayed_fixture(0.25)
        self.assertIs(env['stop'](),False)
        self.assertFalse(state['finished'])
        self.assertEqual(now[0],0.0)
        proc.terminate.assert_called_once()
        proc.kill.assert_not_called()


    def test_explicit_stop_does_not_escalate_after_child_exit(self):
        env,state,proc,now=self.delayed_fixture(0.1,unknown=True)
        self.assertIs(env['stop'](wait_timeout=2.0),False)
        proc.kill.assert_not_called()

    def test_explicit_stop_does_not_signal_replaced_child(self):
        env,state,proc,now=self.delayed_fixture(10)
        replacement=Mock()
        replacement.poll.return_value=None
        def wait(duration):
            now[0]+=duration
            env['_proc']=replacement
        env['time'].sleep=wait
        self.assertIs(env['stop'](wait_timeout=0.1),False)
        proc.kill.assert_not_called()
        replacement.kill.assert_not_called()
        replacement.terminate.assert_not_called()

    def test_explicit_stop_does_not_confirm_lost_live_reference(self):
        env,state,proc,now=self.delayed_fixture(10)
        def wait(duration):
            now[0]+=duration
            env['_proc']=None
            env['_worker']=None
        env['time'].sleep=wait
        self.assertIs(env['stop'](wait_timeout=0.1),False)
        self.assertFalse(state['finished'])
        proc.kill.assert_not_called()

    def test_explicit_stop_failed_force_is_not_confirmed(self):
        env,state,proc,now=self.delayed_fixture(10)
        proc.kill.side_effect=OSError
        self.assertIs(env['stop'](wait_timeout=0.1),False)
        self.assertFalse(state['finished'])
        self.assertEqual(env['stop_observation']()['phase'],'force-error')

    def test_actual_stop_unblocks_reader_of_inert_child(self):
        # This fixture deliberately ignores TERM and retains its stdout pipe.
        # It executes no networking, audit operation or application code.
        proc=subprocess.Popen([sys.executable,'-c',
            'import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); '
            'print("ready",flush=True); time.sleep(20)'],
            stdout=subprocess.PIPE)
        worker=None
        try:
            self.assertEqual(proc.stdout.readline(),b'ready\n')
            worker=threading.Thread(target=proc.stdout.read,daemon=True)
            worker.start()
            env,state=self.fixture(flag=True,worker=worker,proc=proc)
            self.assertIs(env['stop'](),False)
            self.assertIsNone(proc.poll())
            self.assertTrue(worker.is_alive())
            self.assertIs(env['stop'](wait_timeout=0.1),True)
            self.assertIsNotNone(proc.poll())
            self.assertFalse(worker.is_alive())
            self.assertTrue(state['finished'])
            self.assertEqual(env['stop_observation'](),
                {'worker':'exited','child':'exited','pid':proc.pid,
                 'phase':'force-requested'})
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)
            if worker is not None:
                worker.join(5)
            proc.stdout.close()


class StopRoute(unittest.TestCase):
    def fixture(self,acknowledged,owner_state):
        engine=SimpleNamespace(stop=Mock(return_value=acknowledged),
            stop_observation=Mock(return_value={"worker":"exited","child":"exited","pid":123,"phase":"graceful"}))
        spec=importlib.util.spec_from_file_location('activity_safety',ROOT/'activity_safety.py')
        safety=importlib.util.module_from_spec(spec);spec.loader.exec_module(safety)
        gate=safety.TransitionLock()
        states=dict.fromkeys(safety.OWNER_UNITS,safety.IDLE)
        gate.check('cracking',states)
        self.assertTrue(gate.is_pending('cracking'))
        states['cracking']=owner_state
        env=isolate('app.py',{'crack_stop'},dict(raton_engine=engine,
            _activity_transition=gate,_activity_states=Mock(return_value=states),
            sly_history_event=Mock(),jsonify=lambda payload:payload,json=json,print=Mock()))
        return env,gate,engine
    def test_confirmed_stop_only_clears_observed_idle_owner(self):
        env,gate,engine=self.fixture(True,'idle')
        self.assertEqual(env['crack_stop'](),{'ok':True,'owner_idle':True})
        engine.stop.assert_called_once_with(wait_timeout=2.0)
        self.assertEqual(engine.stop_observation.call_count,2)
        self.assertIn('"acknowledged": true',env["print"].call_args.args[0])
        self.assertFalse(gate.is_pending('cracking'))
        env['sly_history_event'].assert_called_once_with('local','end')
    def test_local_stop_does_not_claim_busy_or_unknown_owner_idle(self):
        for state in ('busy','unknown'):
            with self.subTest(state=state):
                env,gate,engine=self.fixture(True,state)
                self.assertEqual(env['crack_stop'](),{'ok':True,'owner_idle':False})
                self.assertTrue(gate.is_pending('cracking'))
                env['sly_history_event'].assert_called_once_with('local','end')
    def test_unconfirmed_stop_does_not_clear_guard_even_if_unrelated_idle(self):
        env,gate,engine=self.fixture(False,'idle')
        self.assertEqual(env['crack_stop'](),({'ok':False},503))
        self.assertTrue(gate.is_pending('cracking'))
        env['_activity_states'].assert_not_called()
        env['sly_history_event'].assert_called_once_with('local','uncertain')

class ProgressReporting(unittest.TestCase):
    def fixture(self):
        now=[0.0]
        observer=ProgressObservation(clock=lambda:now[0])
        def sample(t,**changes):
            now[0]=t
            data=dict(active=True,finished=False,stop_pending=False,determinate=True,phase=3,count=0)
            data.update(changes)
            return observer.observe(**data)
        return sample

    def test_fresh_unchanged_counter_warns_once_and_change_clears(self):
        sample=self.fixture()
        for t in (0,4,8,12,16,19):
            status,event=sample(t)
            self.assertEqual(status["state"],"observing")
            self.assertIsNone(event)
        status,event=sample(20)
        self.assertEqual(status,{"state":"unchanged","unchanged_seconds":20})
        self.assertEqual(event,"report-unchanged")
        self.assertIsNone(sample(21)[1])
        status,event=sample(22,count=1)
        self.assertEqual(status,{"state":"observing","unchanged_seconds":0})
        self.assertEqual(event,"report-changed")

    def test_missing_numeric_report_is_not_zero_or_idle(self):
        sample=self.fixture()
        for i,count in enumerate((None,"0",True,-1)):
            with self.subTest(count=count):
                status,event=sample(i,count=count)
                self.assertEqual(status,{"state":"unavailable","unchanged_seconds":None})
                self.assertEqual(event,"report-unavailable" if i==0 else None)

    def test_without_fresh_samples_no_absence_of_progress_is_inferred(self):
        sample=self.fixture()
        sample(0)
        self.assertEqual(sample(60)[0],{"state":"observing","unchanged_seconds":0})

    def test_phase_change_restarts_observation(self):
        sample=self.fixture()
        for t in (0,5,10,15,20):
            sample(t)
        status,event=sample(21,phase=4)
        self.assertEqual(status,{"state":"observing","unchanged_seconds":0})
        self.assertEqual(event,"report-changed")

    def test_inactive_stopping_unknown_and_indeterminate_reset_observation(self):
        for changes in ({"active":False},{"active":None},{"finished":True},
                        {"stop_pending":True},{"determinate":False}):
            with self.subTest(changes=changes):
                sample=self.fixture()
                for t in (0,5,10,15,20):sample(t)
                self.assertEqual(sample(21,**changes)[0]["state"],"not_applicable")
                self.assertEqual(sample(22)[0],{"state":"observing","unchanged_seconds":0})


class ServerStatus(unittest.TestCase):
    def fixture(self,observed,**state):
        engine=SimpleNamespace(crack_state=dict(bssid="fixture",active=False,finished=True,**state),
                               activity_observation=lambda:observed)
        env=isolate("app.py",{"crack_status","wps_observation","sly_private_response"},
            dict(raton_engine=engine,_sly_logged={"bssid":None},sly_history_event=Mock(),
                 _sly_progress=ProgressObservation(),print=Mock(),
                 log_event=Mock(),jsonify=lambda payload:SimpleNamespace(payload=payload,headers={}),
                 load_whitelist=Mock(side_effect=AssertionError("No secret storage permitted")),
                 save_whitelist=Mock(side_effect=AssertionError("No secret storage permitted"))))
        return env
    def test_numeric_report_is_not_mutated_and_diagnostic_is_deduplicated(self):
        env=self.fixture(True,stage_num=3,tested=0,total=100,speed=0)
        now=[0.0]
        env["_sly_progress"]=ProgressObservation(clock=lambda:now[0])
        original=dict(env["raton_engine"].crack_state)
        for t in (0,5,10,15,20,21):
            now[0]=t
            response=env["crack_status"]()
            self.assertEqual(response.payload["tested"],0)
            self.assertTrue(response.payload["active"])
            self.assertFalse(response.payload["finished"])
        self.assertEqual(response.payload["progress_observation"]["state"],"unchanged")
        self.assertEqual(env["raton_engine"].crack_state,original)
        env["print"].assert_called_once_with("Sly progress diagnostic: report-unchanged",flush=True)
        env["log_event"].assert_not_called()
        env["save_whitelist"].assert_not_called()

    def test_indeterminate_and_timed_views_do_not_warn_on_numeric_counter(self):
        for flag in ("streaming","time_gauge"):
            with self.subTest(flag=flag):
                env=self.fixture(True,stage_num=3,tested=0,**{flag:True})
                response=env["crack_status"]()
                self.assertEqual(response.payload["progress_observation"]["state"],"not_applicable")
                env["print"].assert_not_called()

    def test_worker_alive_suppresses_finished(self):
        env=self.fixture(True,stopped=True)
        response=env["crack_status"]()
        self.assertFalse(response.payload["finished"]);self.assertTrue(response.payload["stop_pending"])
        self.assertEqual(response.headers["Cache-Control"],"no-store")
        env["log_event"].assert_not_called()
    def test_unknown_not_finished(self):
        env=self.fixture(None)
        self.assertIsNone(env["crack_status"]().payload["active"])
        env["sly_history_event"].assert_not_called()
    def test_stopped_not_robust_and_deduplicated(self):
        env=self.fixture(False,stopped=True)
        env["crack_status"]();env["crack_status"]()
        env["log_event"].assert_called_once()
        self.assertIn("test stopped",env["log_event"].call_args.args[2])
    def test_incomplete_terminal_not_robust(self):
        env=self.fixture(False)
        env["crack_status"]()
        self.assertIn("no conclusive result",env["log_event"].call_args.args[2])
    def test_wps_tri_state(self):
        env=self.fixture(None)
        for source,expected in [("busy",True),("idle",False),("unknown",None)]:
            env["read_unit_states"]=lambda _:{"fennec-wps.service":source}
            self.assertIs(env["wps_observation"](),expected)

class ConflictResponse(unittest.TestCase):
    def test_sly_conflict_preserves_409_and_other_errors(self):
        render=Mock(return_value="fixture")
        env=isolate("app.py",{"_activity_conflict"},dict(render_template=render))
        error=SimpleNamespace(description="Sly activity is not confirmed idle.")
        self.assertEqual(env["_activity_conflict"](error),("fixture",409,{"Cache-Control":"no-store"}))
        render.assert_called_once_with("sly_conflict.html")
        other=SimpleNamespace(description="Other activity conflict")
        self.assertIs(env["_activity_conflict"](other),other)
        self.assertEqual(render.call_count,1)
    def test_conflict_page_has_only_passive_navigation(self):
        html=(ROOT/"templates/sly_conflict.html").read_text()
        self.assertIn('href="/journal"',html)
        self.assertNotIn("<script",html)
        self.assertNotIn("<form",html)
        self.assertNotIn("/cracking/",html)

class History(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec=importlib.util.spec_from_file_location("history",ROOT/"activity_history.py")
        cls.history=importlib.util.module_from_spec(spec);spec.loader.exec_module(cls.history)
    def test_filtered_summary_and_elapsed(self):
        events=[dict(t=20,mod="cracking",msg="Sly session ended"),
                dict(t=10,mod="cracking",msg="Sly session recorded"),
                dict(t=11,mod="cracking",msg="Unrelated private fixture"),
                dict(t=12,mod="scoutchi",msg="Scoutchi sweeping")]
        self.assertEqual(self.history.summarize_sessions(events,"cracking"),
                         [dict(start=10,end=20,duration=10,state="Recorded stop")])
        self.assertEqual(len(self.history.summarize_sessions(events)),1)
    def test_missing_end_is_not_inferred(self):
        events=[dict(t=10,mod="cracking",msg="Sly session recorded"),
                dict(t=20,mod="cracking",msg="Sly stop unconfirmed")]
        self.assertEqual(self.history.summarize_sessions(events,"cracking")[0]["state"],"Unconfirmed")
    def test_markers_are_fixed_and_deduplicated(self):
        env=isolate("app.py",{"sly_history_event"},dict(_sly_history_lock=threading.Lock(),
                    _sly_history_kind=None,_sly_history_uncertain=False,log_event=Mock()))
        event=env["sly_history_event"];event("local","start");event("wps","end");event("local","end");event("local","end")
        self.assertEqual([c.args[2] for c in env["log_event"].call_args_list],
                         ["Sly session recorded","Sly session ended"])
    def test_repeated_uncertain_stop_logged_once_per_session(self):
        log=Mock(return_value=True)
        env=isolate("app.py",{"sly_history_event"},dict(_sly_history_lock=threading.Lock(),
                    _sly_history_kind=None,_sly_history_uncertain=False,log_event=log))
        event=env["sly_history_event"]
        for _ in range(2):
            event("local","start")
            for _ in range(15):
                event("local","uncertain")
            self.assertEqual(env["_sly_history_kind"],"local")
            event("local","end")
            self.assertIsNone(env["_sly_history_kind"])
        self.assertEqual([c.args[2] for c in log.call_args_list],
            ["Sly session recorded","Sly stop unconfirmed","Sly session ended"]*2)
    def test_unavailable_warning_write_is_retried(self):
        log=Mock(side_effect=[True,False,True])
        env=isolate("app.py",{"sly_history_event"},dict(_sly_history_lock=threading.Lock(),
                    _sly_history_kind=None,_sly_history_uncertain=False,log_event=log))
        event=env["sly_history_event"];event("local","start")
        event("local","uncertain");self.assertFalse(env["_sly_history_uncertain"])
        event("local","uncertain");self.assertTrue(env["_sly_history_uncertain"])
        event("local","uncertain");self.assertEqual(log.call_count,3)
    def test_unknown_module_no_data(self):
        self.assertEqual(self.history.summarize_sessions([{}],"other"),[])

if __name__=="__main__":
    unittest.main(verbosity=2)
