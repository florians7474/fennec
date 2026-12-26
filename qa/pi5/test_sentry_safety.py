"""Defensive Sentry tests. No network, service, live data or operational parser."""
import io
import json
import os
import re
import runpy
import sys
import subprocess
import signal
import tempfile
import threading
import time
import unittest
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from test_bjorn_hugin_integration import isolate, ROOT
sys.path.insert(0, str(ROOT))
import sentry_store


class WorkerState(unittest.TestCase):
    def env(self, proc=None, active=False):
        proc = proc or SimpleNamespace(poll=Mock(return_value=None), stdout=io.StringIO(""),
                                      pid=42, wait=Mock(), terminate=Mock())
        now=[0.0]
        clock=SimpleNamespace(time=time.time,monotonic=lambda:now[0],
                              sleep=lambda duration:now.__setitem__(0,now[0]+duration))
        env = isolate("vigie_monitor.py", {"_read", "start", "stop", "activity_observation",
                      "_stop_exit_observed", "force_dns", "snapshot"}, dict(
            subprocess=SimpleNamespace(Popen=Mock(return_value=proc), PIPE=None, STDOUT=None,
                                       run=Mock(return_value=SimpleNamespace(returncode=1)), SubprocessError=subprocess.SubprocessError),
            os=SimpleNamespace(getpgid=Mock(return_value=42), killpg=Mock()),
            signal=SimpleNamespace(SIGTERM=15,SIGKILL=9),
            threading=SimpleNamespace(Thread=Mock(return_value=SimpleNamespace(start=Mock()))),
            _proc=proc if active else None,_thread=None,_launch_failed=False,_force_dns=False,_vpn={},
            monitor_state={"active":active,"depuis":None,"hosts":{},"raw":deque()},
            _lock=threading.Lock(),time=clock,_process=Mock(),print=Mock()))
        return env, proc

    def test_immediate_exit_not_success(self):
        e,p=self.env();p.poll.return_value=1
        self.assertFalse(e["start"]())
        self.assertIsNone(e["activity_observation"]())

    def test_failed_launch_requires_explicit_stop_without_retry(self):
        e,p=self.env()
        e["subprocess"].Popen.side_effect=OSError("fixture")
        self.assertFalse(e["start"]())
        self.assertIsNone(e["activity_observation"]())
        self.assertFalse(e["start"]())
        self.assertEqual(e["subprocess"].Popen.call_count,1)
        self.assertTrue(e["stop"]())
        self.assertIs(e["activity_observation"](),False)

    def test_running_local_process_is_observed_not_readiness(self):
        e,p=self.env()
        self.assertTrue(e["start"]())
        self.assertIs(e["activity_observation"](), True)

    def test_unexpected_eof_and_exit_not_idle(self):
        e,p=self.env(active=True)
        e["_read"](p)
        self.assertIsNone(e["activity_observation"]())
        self.assertIsNone(e["snapshot"]()["active"])
        self.assertFalse(e["start"]())
        e["subprocess"].Popen.assert_not_called()

    def test_poll_exit_is_unknown_even_before_reader_finishes(self):
        e,p=self.env(active=True);p.poll.return_value=1
        self.assertIsNone(e["activity_observation"]())

    def test_failed_existing_stop_does_not_clear_reference(self):
        e,p=self.env(active=True)
        e["subprocess"].run.side_effect=PermissionError
        self.assertFalse(e["stop"]())
        self.assertIs(e["_proc"],p)
        self.assertIsNone(e["activity_observation"]())

    def test_helper_exit_is_not_confirmed_while_process_alive(self):
        e,p=self.env(active=True);e["subprocess"].run.return_value.returncode=0
        self.assertFalse(e["stop"]())
        self.assertIsNone(e["activity_observation"]())

    @staticmethod
    def no_group(pid,sig):
        if sig == 0:
            raise ProcessLookupError

    def test_graceful_local_exit_confirms_only_local_stop(self):
        e,p=self.env(active=True)
        p.poll.side_effect=[None,0]
        e['os'].killpg.side_effect=self.no_group
        self.assertTrue(e["stop"]())
        self.assertIsNone(e["_proc"])
        self.assertIs(e["activity_observation"](),False)

    def test_already_exited_group_absent_confirms_explicit_stop(self):
        e,p=self.env(active=True);p.poll.return_value=1
        e['os'].killpg.side_effect=self.no_group
        self.assertIsNone(e['activity_observation']())
        self.assertTrue(e['stop']())
        self.assertIs(e['activity_observation'](),False)
        e['os'].killpg.assert_called_once_with(42,0)
        e["subprocess"].run.assert_not_called()
        p.terminate.assert_not_called()

    def test_exited_leader_with_group_still_present_remains_unknown(self):
        e,p=self.env(active=True);p.poll.return_value=0
        self.assertFalse(e['stop']())
        self.assertIs(e['_proc'],p)
        self.assertIsNone(e['activity_observation']())
        self.assertTrue(all(c.args==(42,0) for c in e['os'].killpg.call_args_list))
        e["subprocess"].run.assert_called_once_with(
            ["sudo","-n","/usr/local/bin/fennec-monitor-stop","42"],
            capture_output=True, timeout=12, check=False)

    def test_group_permission_error_never_confirms_idle(self):
        e,p=self.env(active=True);p.poll.return_value=0
        e['os'].killpg.side_effect=PermissionError
        self.assertFalse(e['stop']())
        self.assertIsNone(e['activity_observation']())
        e['os'].getpgid.assert_not_called()

    def test_reader_alive_prevents_stop_confirmation(self):
        e,p=self.env(active=True);p.poll.return_value=0
        e['_thread']=SimpleNamespace(is_alive=lambda:True)
        e['os'].killpg.side_effect=self.no_group
        self.assertFalse(e['stop']())
        self.assertIsNone(e['activity_observation']())
        e['os'].killpg.assert_not_called()

    def test_delayed_group_exit_confirms_without_repeat_signal(self):
        e,p=self.env(active=True);p.poll.side_effect=[None,0,0]
        e['os'].killpg.side_effect=[None,ProcessLookupError]
        self.assertTrue(e['stop']())
        self.assertIs(e['activity_observation'](),False)
        self.assertEqual([c.args[1] for c in e['os'].killpg.call_args_list],[0,0])

    def test_helper_stop_requires_positive_absence_of_group(self):
        e,p=self.env(active=True);p.poll.side_effect=[None,-9]
        e['subprocess'].run.return_value.returncode=0
        e['os'].killpg.side_effect=self.no_group
        self.assertTrue(e['stop']())
        self.assertEqual([c.args[1] for c in e['os'].killpg.call_args_list],[0])

    def test_real_inert_child_process_exits_and_group_is_gone(self):
        # Only a local sleep fixture, never a service or network tool.
        proc=subprocess.Popen([sys.executable,'-c','import time; time.sleep(20)'],
                              start_new_session=True)
        try:
            e,_=self.env(proc=proc,active=True)
            e.update(os=os,signal=signal,time=time)
            def stop_fixture(*args,**kwargs):
                proc.terminate()
                proc.wait(timeout=5)
                return SimpleNamespace(returncode=0)
            e['subprocess'].run.side_effect=stop_fixture
            self.assertTrue(e['stop']())
            self.assertIs(e['activity_observation'](),False)
            self.assertIsNotNone(proc.poll())
            with self.assertRaises(ProcessLookupError):
                os.killpg(proc.pid,0)
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)

    def test_orphaned_group_and_reader_are_released_by_helper(self):
        # App-side reproduction: the session leader is already gone while
        # the worker remains in a blocked pipe read. The helper is mocked.
        e,p=self.env(active=True)
        p.poll.return_value=0
        alive=[True]
        e['_thread']=SimpleNamespace(is_alive=lambda:alive[0])
        def observed_group(pid,sig):
            self.assertEqual((pid,sig),(42,0))
            if not alive[0]:
                raise ProcessLookupError
        e['os'].killpg.side_effect=observed_group
        def stop_fixture(*args,**kwargs):
            alive[0]=False
            return SimpleNamespace(returncode=0)
        e['subprocess'].run.side_effect=stop_fixture
        self.assertTrue(e['stop']())
        self.assertIs(e['activity_observation'](),False)
        e['subprocess'].run.assert_called_once()

    def test_repeated_stop_is_not_start(self):
        e,p=self.env()
        self.assertTrue(e["stop"]())
        e["subprocess"].Popen.assert_not_called()

    def test_failed_setting_does_not_claim_requested_value(self):
        e,p=self.env(active=True)
        self.assertIsNone(e["force_dns"](True))
        self.assertIsNone(e["snapshot"]()["force"])


class StoreSafety(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/"fixture.json"

    def test_missing_is_valid_initial_state(self):
        self.assertEqual(sentry_store.load(self.path,"mine"),([],None))
        self.assertEqual(sentry_store.load(self.path,"history"),({},None))

    def test_invalid_sources_never_replaced(self):
        for kind,bad in [("mine",b'{bad'),("names",b'{"network":[]}'),
                         ("history",b'{"network":{"fixture":{"example":"bad"}}}'),
                         ("mine",b'{}')]:
            with self.subTest(kind=kind,bad=bad):
                self.path.write_bytes(bad)
                with self.assertRaises(sentry_store.DataUnavailable):
                    sentry_store.edit(self.path,kind,lambda x:None)
                self.assertEqual(self.path.read_bytes(),bad)

    def test_stale_writer_rejected(self):
        self.path.write_text("[]")
        data,revision=sentry_store.load(self.path,"mine")
        self.path.write_text('["other-fixture"]')
        with self.assertRaises(sentry_store.DataUnavailable):
            sentry_store.replace(self.path,"mine",["fixture"],revision)
        self.assertEqual(self.path.read_text(),'["other-fixture"]')

    def test_failed_replace_preserves_previous_bytes(self):
        self.path.write_text('["old-fixture"]')
        data,revision=sentry_store.load(self.path,"mine")
        with patch.object(os,"replace",side_effect=OSError("fixture")):
            with self.assertRaises(sentry_store.DataUnavailable):
                sentry_store.replace(self.path,"mine",["fixture"],revision)
        self.assertEqual(self.path.read_text(),'["old-fixture"]')
        self.assertEqual(list(self.path.parent.iterdir()),[self.path])

    def test_parallel_metadata_edits_preserved(self):
        gate=threading.Barrier(3)
        errors=[]
        def update(key):
            try:
                gate.wait(timeout=2)
                sentry_store.edit(self.path,"mine",lambda x:x.append(key))
            except Exception as exc:
                errors.append(exc)
        threads=[threading.Thread(target=update,args=(k,)) for k in ("fixture-a","fixture-b")]
        for t in threads:t.start()
        gate.wait(timeout=2)
        for t in threads:t.join(2)
        self.assertFalse(errors)
        self.assertCountEqual(sentry_store.load(self.path,"mine")[0],["fixture-a","fixture-b"])

    def test_old_network_keys_not_migrated(self):
        previous={"192.0.2.0/24":{"fixture":{"example.invalid":1}}}
        self.path.write_text(json.dumps(previous))
        data,rev=sentry_store.load(self.path,"history")
        self.assertEqual(data,previous)
        self.assertEqual(json.loads(self.path.read_text()),previous)

    def test_existing_history_external_corruption_not_overwritten(self):
        self.path.write_text("{}")
        data,rev=sentry_store.load(self.path,"history")
        self.path.write_text("{bad fixture")
        with self.assertRaises(sentry_store.DataUnavailable):
            sentry_store.replace(self.path,"history",data,rev)
        self.assertEqual(self.path.read_text(),"{bad fixture")


class ViewBoundaries(unittest.TestCase):
    def fixture(self):
        e=isolate("app.py",{"SentryRows","scan_network","scan_ports","network_id",
                           "vigie_cache_token","cached_vigie_device","vigie_context_matches"},
                  dict(subprocess=SimpleNamespace(run=Mock(return_value=SimpleNamespace(returncode=1,stdout=""))),
                       re=re,PORTS_VIGIE="fixture",passerelle_ip=lambda:"192.0.2.1",
                       last_scan_network="fixture-net",last_scan_token="fixture-token",_sentry_cache_lock=threading.RLock(),
                       last_scan={"192.0.2.2":{"mac":"FIXTURE-A"}},
                       arp_mac=Mock(return_value="FIXTURE-A")))
        return e

    def test_home_observes_unknown_without_clearing_selection(self):
        from test_launcher import home
        view,_,selection=home(active="vigie",vigie_state=None)
        self.assertIsNone(view["vigie_status"])
        self.assertEqual(selection["active_mode"],"vigie")
        self.assertEqual(view["active"],"vigie")

    def test_failed_observations_distinct_from_valid_empty(self):
        e=self.fixture()
        self.assertFalse(e["scan_network"]().available)
        self.assertFalse(e["scan_ports"]("192.0.2.2").available)
        e["subprocess"].run.return_value=SimpleNamespace(returncode=0,stdout="")
        self.assertTrue(e["scan_network"]().available)
        self.assertTrue(e["scan_ports"]("192.0.2.2").available)

    def test_no_ambiguous_network_fallback(self):
        e=self.fixture()
        self.assertIsNone(e["network_id"]())

    def test_existing_cache_rejected_on_network_or_token_change(self):
        e=self.fixture()
        e["network_id"]=lambda:"different"
        self.assertIsNone(e["cached_vigie_device"]("192.0.2.2"))
        e["network_id"]=lambda:"fixture-net"
        self.assertIsNone(e["cached_vigie_device"]("192.0.2.2","old-token"))
        e["arp_mac"].assert_not_called()

    def test_denial_only_current_identity_mismatch(self):
        e=self.fixture();e["network_id"]=lambda:"fixture-net"
        self.assertEqual(e["cached_vigie_device"]("192.0.2.2")["mac"],"FIXTURE-A")
        e["arp_mac"].return_value="FIXTURE-B"
        self.assertIsNone(e["cached_vigie_device"]("192.0.2.2"))
        e["arp_mac"].return_value=None
        self.assertIsNone(e["cached_vigie_device"]("192.0.2.2"))

    def test_discovery_refused_by_existing_guard_before_scan(self):
        e=isolate("app.py",{"vigie_data"},dict(_require_activity_idle=Mock(side_effect=RuntimeError("busy")),
                 vigie_devices=Mock(),jsonify=lambda x:x))
        with self.assertRaises(RuntimeError):
            e["vigie_data"]()
        e["vigie_devices"].assert_not_called()

    def test_stop_route_preserves_selection_on_uncertainty(self):
        e=isolate("app.py",{"vigie_monitor_stop"},dict(
            vigie_monitor=SimpleNamespace(stop=Mock(return_value=False),activity_observation=lambda:None),
            _history_flush=Mock(),app_state={"active_mode":"vigie"},log_event=Mock(),jsonify=lambda x:x,
            _activity_transition=SimpleNamespace(confirm_stop=Mock()),_activity_states=lambda:{}))
        response,status=e["vigie_monitor_stop"]()
        self.assertEqual(status,503)
        self.assertIsNone(response["active"])
        self.assertEqual(e["app_state"]["active_mode"],"vigie")
        e["_activity_transition"].confirm_stop.assert_not_called()

    def test_history_write_failure_not_false_active(self):
        e=isolate("app.py",{"vigie_monitor_stop"},dict(
            vigie_monitor=SimpleNamespace(stop=Mock(return_value=True),activity_observation=lambda:False),
            _history_flush=Mock(side_effect=sentry_store.DataUnavailable()),app_state={"active_mode":"vigie"},
            log_event=Mock(),jsonify=lambda x:x,sentry_store=sentry_store,
            _activity_transition=SimpleNamespace(confirm_stop=Mock()),_activity_states=lambda:{}))
        response=e["vigie_monitor_stop"]()
        self.assertIs(response["active"],False)
        self.assertIs(response["history_saved"],False)
        self.assertIsNone(e["app_state"]["active_mode"])

    def test_no_history_for_ambiguous_context(self):
        e=isolate("app.py",{"vigie_traffic"},dict(re=re,
            vigie_monitor=SimpleNamespace(activity_observation=lambda:False,timestamps=Mock(),vpn_info=Mock()),
            cached_vigie_device=Mock(return_value=None),request=SimpleNamespace(args={}),
            merge_traffic=Mock(),jsonify=lambda x:x))
        response,status=e["vigie_traffic"]("192.0.2.2")
        self.assertEqual(status,409)
        self.assertFalse(response["available"])
        e["merge_traffic"].assert_not_called()
        e["vigie_monitor"].timestamps.assert_not_called()

    def test_live_records_not_reassociated_after_context_change(self):
        e=isolate("app.py",{"vigie_traffic"},dict(re=re,
            vigie_monitor=SimpleNamespace(activity_observation=lambda:True,timestamps=Mock(),vpn_info=Mock()),
            cached_vigie_device=Mock(return_value={"mac":"FIXTURE-A","_cache_network":"new-context","_cache_token":"token"}),
            vigie_cache_token=lambda:"token",_watch_scope=("old-context",{"192.0.2.2":"FIXTURE-A"}),
            request=SimpleNamespace(args={}),merge_traffic=Mock(return_value={}),jsonify=lambda x:x,
            sentry_store=sentry_store))
        response=e["vigie_traffic"]("192.0.2.2")
        self.assertFalse(response["live_available"])
        e["merge_traffic"].assert_called_once_with("FIXTURE-A",{},rid="new-context")
        e["vigie_monitor"].timestamps.assert_not_called()


class MonitorStopHelper(unittest.TestCase):
    def helper(self):
        return runpy.run_path(str(ROOT/'system/fennec-monitor-stop'))['stop_group']

    def test_unrelated_group_and_missing_anchor_never_signal(self):
        stop=self.helper();env=stop.__globals__
        valid=dict(pid=42,state='S',pgid=42,sid=42,start=1,cgroup='fixture')
        for member,anchored in ((dict(valid,cgroup='other'),True),(dict(valid,sid=43),True),(valid,False)):
            with self.subTest(member=member,anchored=anchored):
                env.update(group_members=Mock(return_value=[member]),monitor_anchor=Mock(return_value=anchored),
                           request_exit=Mock())
                self.assertFalse(stop(42,'fixture'))
                env['request_exit'].assert_not_called()

    def test_reused_pid_identity_refuses_all_signals(self):
        stop=self.helper();env=stop.__globals__
        original=dict(pid=42,state='S',pgid=42,sid=42,start=1,cgroup='fixture')
        env.update(group_members=Mock(return_value=[original]), monitor_anchor=Mock(return_value=True),
                   read_member=Mock(return_value=dict(original,start=99)),request_exit=Mock())
        with patch.object(os,'pidfd_open',return_value=10),patch.object(os,'close') as close:
            self.assertFalse(stop(42,'fixture'))
            env['request_exit'].assert_not_called()
            close.assert_called_once_with(10)

    def test_forced_signal_excludes_cleanup_shell(self):
        stop=self.helper();env=stop.__globals__
        shell=dict(pid=42,state='S',pgid=42,sid=42,start=1,cgroup='fixture')
        child=dict(shell,pid=43,start=2)
        env.update(group_members=Mock(return_value=[shell,child]),
                   monitor_anchor=lambda member:member["pid"]==42,
                   read_member=lambda pid:shell if pid==42 else child,
                   exited=Mock(return_value=False),wait_handles=Mock(),request_exit=Mock())
        with patch.object(os,'pidfd_open',side_effect=lambda pid:pid+100),patch.object(os,'close'):
            self.assertFalse(stop(42,'fixture'))
        self.assertEqual([(c.args[0],c.args[1]) for c in env['request_exit'].call_args_list],
                         [(142,signal.SIGTERM),(143,signal.SIGTERM),(143,signal.SIGKILL)])

    def test_orphaned_inert_session_with_open_pipe(self):
        # Spawn only an inert Python child of a session leader that exits.
        # Substitute the anchor predicate for this exact fixture, never
        # execute the privileged helper or any monitoring program.
        leader=subprocess.Popen([sys.executable,'-c',
            'import os,time; p=os.fork(); '
            'p and os._exit(0); print(os.getpid(),flush=True); time.sleep(20)'],
            start_new_session=True,stdout=subprocess.PIPE,text=True)
        child=None;child_fd=None;worker=None
        try:
            child=int(leader.stdout.readline())
            child_fd=os.pidfd_open(child)
            leader.wait(timeout=5)
            worker=threading.Thread(target=leader.stdout.read,daemon=True);worker.start()
            self.assertTrue(worker.is_alive())
            stop=self.helper();env=stop.__globals__
            cgroup=Path('/proc/self/cgroup').read_text().strip()
            env['monitor_anchor']=lambda member:member['pid']==child
            self.assertTrue(stop(leader.pid,cgroup))
            worker.join(5)
            self.assertFalse(worker.is_alive())
        finally:
            if child_fd is not None:
                try:
                    signal.pidfd_send_signal(child_fd,signal.SIGKILL)
                except ProcessLookupError:
                    pass
                finally:
                    os.close(child_fd)
            if leader.poll() is None:leader.kill()
            leader.wait(timeout=5)
            if worker is not None:worker.join(5)
            leader.stdout.close()

    def test_root_entry_rejects_unprivileged_or_invalid_requests(self):
        helper=runpy.run_path(str(ROOT/'system/fennec-monitor-stop'))
        main=helper['main']
        with patch.object(os,'geteuid',return_value=1000):
            self.assertEqual(main(['42']),2)
        with patch.object(os,'geteuid',return_value=0):
            for args in ([],['0','42'],['-42'],['x'],['42;oops']):
                self.assertEqual(main(args),2)


if __name__=="__main__":
    unittest.main(verbosity=2)
