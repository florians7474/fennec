"""Mole defensive regressions, entirely isolated. No live services, data or workers."""
import io
import json
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from test_bjorn_hugin_integration import isolate


def observed(capture='idle', relay='idle', running=False):
    return dict(capture=capture, relay=relay, worker=dict(running=running, done=False, found=0, started=0, error=None))


class StopAndAdmission(unittest.TestCase):
    def fixture(self, states, intent='start', stop=True, ethernet=True):
        engine=SimpleNamespace(activity_observation=Mock(side_effect=states),
            stop=Mock(return_value=stop), stop_relay=Mock(return_value=stop),
            start=Mock(side_effect=AssertionError('No launch in safety tests')),
            start_relay=Mock(side_effect=AssertionError('No launch in safety tests')),
            crack=Mock(side_effect=AssertionError('No worker in safety tests')))
        env=isolate('app.py', {'_mole_stop_confirmed','_mole_request_check','_mole_peer_check','mole_toggle','mole_relay','mole_crack'}, dict(
            mole_engine=engine, request=SimpleNamespace(args={'intent':intent}), log_event=Mock(),
            has_request_context=lambda:True,g=SimpleNamespace(activity_transition_held=True),
            _activity_transition=SimpleNamespace(is_pending=lambda owner:False, confirm_stop=Mock()),
            _activity_states=lambda:{"mole":"idle"},
            redirect=lambda arg:arg, url_for=lambda _,**kw:kw or {'page':'mole'}, jsonify=lambda arg:arg,
            connection_state=lambda:{'type':'ethernet' if ethernet else 'wifi','name':'fixture'},
            vigie_monitor=SimpleNamespace(monitor_state={'active':False}),_require_activity_idle=Mock(side_effect=AssertionError('No admission in negative tests'))))
        return env,engine
    def no_start(self,m):
        m.start.assert_not_called();m.start_relay.assert_not_called();m.crack.assert_not_called()
    def test_failed_stop_not_logged_success(self):
        for kind,name in [('capture','mole_toggle'),('relay','mole_relay')]:
            with self.subTest(kind=kind):
                state=observed(**{kind:'busy'});e,m=self.fixture([state],intent='stop',stop=False)
                self.assertEqual(e[name]()['err'],'stop');self.assertEqual(e['log_event'].call_args.args[1],'warn');self.no_start(m)
    def test_ack_without_idle_not_success(self):
        e,m=self.fixture([observed(capture='busy'),observed(capture='unknown')],intent='stop')
        self.assertEqual(e['mole_toggle']()['err'],'stop');self.no_start(m)
    def test_repeated_stop_is_not_start(self):
        e,m=self.fixture([observed()],intent='stop');e['mole_toggle']();m.stop.assert_not_called();self.no_start(m)
    def test_stop_helper_requires_serialized_transition(self):
        e,m=self.fixture([],intent='stop');e['g'].activity_transition_held=False
        self.assertFalse(e['_mole_stop_confirmed']('capture',m.stop));m.stop.assert_not_called();self.no_start(m)
    def test_confirmed_stop(self):
        e,m=self.fixture([observed(capture='busy'),observed()],intent='stop');self.assertIsNone(e['mole_toggle']()['err']);self.assertEqual(e['log_event'].call_args.args[1],'info');self.no_start(m)
    def test_missing_intent_never_starts(self):
        e,m=self.fixture([observed()],intent=None);self.assertEqual(e['mole_toggle']()['err'],'state');self.no_start(m)
    def test_unknown_or_busy_requested_state_denied(self):
        for state in ['busy','unknown']:
            with self.subTest(state=state):
                e,m=self.fixture([observed(capture=state)]);self.assertEqual(e['mole_toggle']()['err'],'state');self.no_start(m)
    def test_worker_running_or_uncertain_blocks_other_activity(self):
        for flag in [True,None]:
            e,m=self.fixture([observed(running=flag)]);self.assertEqual(e['mole_relay']()['err'],'state');self.no_start(m)
    def test_peer_failed_stop_blocks_transition(self):
        s=observed(relay='busy');e,m=self.fixture([s,s],stop=False)
        self.assertEqual(e['mole_toggle']()['err'],'stop');m.stop_relay.assert_called_once();self.no_start(m)
    def test_peer_unknown_after_stop_blocks_transition(self):
        s=observed(relay='busy');e,m=self.fixture([s,s,observed(relay='unknown')]);self.assertEqual(e['mole_toggle']()['err'],'stop');self.no_start(m)
    def test_peer_is_not_stopped_before_connection_gate(self):
        e,m=self.fixture([observed(relay='busy')],ethernet=False);self.assertEqual(e['mole_toggle']()['err'],'eth');m.stop_relay.assert_not_called();self.no_start(m)
    def test_changed_observation_blocks_transition(self):
        e,m=self.fixture([observed(),observed(),observed(running=True)]);self.assertEqual(e['mole_toggle']()['err'],'state');self.no_start(m)
    def test_worker_route_rejects_conflict_or_uncertainty(self):
        for s in [observed(capture='busy'),observed(relay='busy'),observed(relay='unknown'),observed(running=None)]:
            e,m=self.fixture([s]);self.assertEqual(e['mole_crack']()[1],409);self.no_start(m)


class Observation(unittest.TestCase):
    def report(self,state,meta=None,hosts=None):
        return isolate('mole_engine.py',{'snapshot','_verdict','_observed_flag'},dict(
            _accounts=lambda:[],_cracked=lambda warnings:{},_read_json=lambda p,d:meta if p=='meta' else hosts,
            HOSTS_FILE='hosts',META_FILE='meta',activity_observation=Mock(return_value=state),
            BUSY='busy',IDLE='idle',CRACK_MAX_SECONDS=1,relay_snapshot=lambda active:{'active':active}))
    def test_single_coherent_observation(self):
        e=self.report(observed(capture='busy'),{},[]);s=e['snapshot']();e['activity_observation'].assert_called_once();self.assertEqual(s['activity'],'capture');self.assertTrue(s['active'])
    def test_worker_included(self):
        e=self.report(observed(running=True),{},[]);self.assertEqual(e['snapshot']()['activity'],'worker')
    def test_conflict_visible(self):
        e=self.report(observed(capture='busy',relay='busy'),{},[]);self.assertEqual(e['snapshot']()['activity'],'conflict')
    def test_unknown_not_idle(self):
        e=self.report(observed(relay='unknown'),{},[]);s=e['snapshot']();self.assertEqual(s['activity'],'unknown');self.assertIsNone(s['relay']['active'])
    def test_invalid_report_not_zero(self):
        e=self.report(observed(),[],{'invalid':True});s=e['snapshot']();self.assertIsNone(s['host_count']);self.assertEqual(len(s['report_warnings']),2)
    def test_empty_valid_report_distinct(self):
        e=self.report(observed(),{},[]);s=e['snapshot']();self.assertEqual(s['host_count'],0);self.assertEqual(s['report_warnings'],[])
    def test_malformed_nested_host_not_displayed_as_empty_success(self):
        e=self.report(observed(),{},[None]);self.assertIsNone(e['snapshot']()['host_count'])
    def test_unit_unknown_and_transition_not_false(self):
        e=isolate('mole_engine.py',{'activity_observation','_observed_flag','is_active','is_relay_active'},dict(SERVICE='fixture-a',RELAY_SERVICE='fixture-b',read_unit_states=Mock(return_value={'fixture-a.service':'busy','fixture-b.service':'unknown'}),_lock=threading.Lock(),crack_state=observed()['worker'],BUSY='busy',IDLE='idle',UNKNOWN='unknown'))
        self.assertIs(e['is_active'](),True);self.assertIsNone(e['is_relay_active']())
    def test_worker_launch_failure_uncertain_no_retry(self):
        state=observed()['worker'];thread=Mock(side_effect=RuntimeError('fixture'))
        env=isolate('mole_engine.py',{'crack'},dict(_lock=threading.Lock(),crack_state=state,_hash_lines=lambda:['neutral fixture'],_crack_worker=Mock(side_effect=AssertionError('No worker')),threading=SimpleNamespace(Thread=thread),time=SimpleNamespace(time=lambda:1)))
        self.assertFalse(env['crack']());self.assertIsNone(state['running']);self.assertTrue(state['error']);self.assertFalse(env['crack']());thread.assert_called_once();env['_crack_worker'].assert_not_called()
    def test_read_error_and_valid_empty_distinct(self):
        e=isolate('mole_engine.py',{'_read_json'},dict(json=json,open=Mock(side_effect=PermissionError)))
        self.assertIsNone(e['_read_json']('fixture',None));e['open'].side_effect=None;e['open'].return_value=io.StringIO('[]');self.assertEqual(e['_read_json']('fixture',None),[])
    def test_verdict_does_not_claim_network_security(self):
        e=self.report(observed(),{},[]);v=e['_verdict']([{'user':'fixture'}],{'fixture':'placeholder'},False);self.assertNotIn('wide open',v['label']);self.assertIn('not a network-wide assessment',v['detail'])


if __name__=='__main__':unittest.main()
