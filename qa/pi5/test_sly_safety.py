"""Offline checks of defensive observations and journal summaries only.
No application import, live process, credential store or device operations.
"""
import ast
import importlib.util
import os
from pathlib import Path
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

ROOT=Path(os.environ.get("FENNEC_ROOT",".")).resolve()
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
        env=isolate("raton_engine.py",{"activity_observation","stop"},
                    dict(crack_state=state,_worker=worker,_proc=proc))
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

class ServerStatus(unittest.TestCase):
    def fixture(self,observed,**state):
        engine=SimpleNamespace(crack_state=dict(bssid="fixture",active=False,finished=True,**state),
                               activity_observation=lambda:observed)
        env=isolate("app.py",{"crack_status","wps_observation","sly_private_response"},
            dict(raton_engine=engine,_sly_logged={"bssid":None},sly_history_event=Mock(),
                 log_event=Mock(),jsonify=lambda payload:SimpleNamespace(payload=payload,headers={}),
                 load_whitelist=Mock(side_effect=AssertionError("No secret storage permitted")),
                 save_whitelist=Mock(side_effect=AssertionError("No secret storage permitted"))))
        return env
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
                    _sly_history_kind=None,log_event=Mock()))
        event=env["sly_history_event"];event("local","start");event("wps","end");event("local","end");event("local","end")
        self.assertEqual([c.args[2] for c in env["log_event"].call_args_list],
                         ["Sly session recorded","Sly session ended"])
    def test_unknown_module_no_data(self):
        self.assertEqual(self.history.summarize_sessions([{}],"other"),[])

if __name__=="__main__":
    unittest.main(verbosity=2)
