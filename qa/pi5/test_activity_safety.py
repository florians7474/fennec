"""Mock-only defensive admission tests. No Fennec backend or device commands."""
import ast
import importlib.util
import subprocess
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from test_launcher import ROOT, defs, tree, calls

spec = importlib.util.spec_from_file_location('activity_safety_under_test', ROOT / 'activity_safety.py')
safety = importlib.util.module_from_spec(spec)
spec.loader.exec_module(safety)


def idle():
    return dict.fromkeys(safety.OWNER_UNITS, safety.IDLE)


class Admission(unittest.TestCase):
    def test_idle_local_owners_keep_existing_admission(self):
        for owner in safety.OWNER_UNITS:
            with self.subTest(owner=owner):
                self.assertIsNone(safety.refusal(owner, idle()))

    def test_every_local_owner_pair_rejects_conflict(self):
        for owner in safety.OWNER_UNITS:
            for previous in safety.OWNER_UNITS:
                if previous == owner:
                    continue
                with self.subTest(owner=owner, previous=previous):
                    state = idle()
                    state[previous] = safety.BUSY
                    self.assertEqual(safety.refusal(owner, state)[0], 409)

    def test_every_local_owner_pair_rejects_unknown(self):
        for owner in safety.OWNER_UNITS:
            for previous in safety.OWNER_UNITS:
                if previous == owner:
                    continue
                with self.subTest(owner=owner, previous=previous):
                    state = idle()
                    state[previous] = safety.UNKNOWN
                    self.assertEqual(safety.refusal(owner, state)[0], 503)
                    del state[previous]
                    self.assertEqual(safety.refusal(owner, state)[0], 503)

    def test_own_unknown_and_unrecognized_selection_refused(self):
        for owner in safety.OWNER_UNITS:
            with self.subTest(owner=owner):
                state = idle()
                state[owner] = safety.UNKNOWN
                self.assertEqual(safety.refusal(owner, state)[0], 503)
                self.assertEqual(safety.refusal(owner, idle(), 'unrecognized')[0], 503)
        self.assertEqual(safety.refusal(None, idle())[0], 503)

    def test_remote_activity_unverifiable(self):
        self.assertEqual(safety.refusal('hugin', idle())[0], 409)

    def test_guard_does_not_infer_idle_from_active_selection(self):
        state = idle()
        state['mole'] = safety.BUSY
        self.assertEqual(safety.refusal('scoutchi', state, None)[0], 409)


class LocalObservations(unittest.TestCase):
    def test_only_read_only_systemd_query(self):
        units = ('dummy-alpha.service', 'dummy-beta.service', 'dummy-gamma.service')
        data = ('Id=dummy-alpha.service\nLoadState=loaded\nActiveState=inactive\n\n'
                'Id=dummy-beta.service\nLoadState=loaded\nActiveState=activating\n\n'
                'Id=dummy-gamma.service\nLoadState=not-found\nActiveState=inactive\n')
        runner = Mock(return_value=SimpleNamespace(returncode=0, stdout=data))
        self.assertEqual(safety.read_unit_states(units, runner),
                         {units[0]: safety.IDLE, units[1]: safety.BUSY, units[2]: safety.IDLE})
        args, kwargs = runner.call_args
        self.assertEqual(args[0][:2], ['systemctl', 'show'])
        self.assertEqual(tuple(args[0][-3:]), units)
        self.assertLessEqual(kwargs['timeout'], 3)

    def test_invalid_missing_failed_or_duplicate_result(self):
        unit = 'dummy.service'
        for output in ('', 'Id=dummy.service\nLoadState=loaded\nActiveState=failed',
                       'Id=dummy.service\nLoadState=loaded',
                       'Id=dummy.service\nLoadState=loaded\nActiveState=inactive\nActiveState=active'):
            with self.subTest(output=output):
                runner = Mock(return_value=SimpleNamespace(returncode=0, stdout=output))
                self.assertEqual(safety.read_unit_states([unit], runner)[unit], safety.UNKNOWN)

    def test_command_error_and_timeout_unknown(self):
        unit = 'dummy.service'
        for response in (Mock(return_value=SimpleNamespace(returncode=1, stdout='')),
                         Mock(side_effect=subprocess.TimeoutExpired('dummy', 3)),
                         Mock(side_effect=OSError('dummy failure'))):
            with self.subTest(response=response):
                self.assertEqual(safety.read_unit_states([unit], response)[unit], safety.UNKNOWN)

    def test_local_flags_strict_and_busy_wins(self):
        flags = {'cracking': False, 'vigie': False, 'mole': False}
        reader = lambda units: dict.fromkeys(units, safety.IDLE)
        self.assertEqual(safety.local_states(flags, reader=reader), idle())
        flags['vigie'] = None
        flags['mole'] = True
        observed = safety.local_states(flags, reader=reader)
        self.assertEqual(observed['vigie'], safety.UNKNOWN)
        self.assertEqual(observed['mole'], safety.BUSY)
        self.assertEqual(observed['cracking'], safety.IDLE)


class SerializedTransitions(unittest.TestCase):
    def test_lock_never_allows_two_mutation_requests(self):
        lock = safety.TransitionLock()
        self.assertTrue(lock.acquire())
        self.assertFalse(lock.acquire())
        lock.release()
        self.assertTrue(lock.acquire())
        lock.release()

    def test_stop_waits_then_has_priority_without_concurrent_mutation(self):
        lock=safety.TransitionLock();self.assertTrue(lock.acquire())
        got=threading.Event();done=threading.Event();result=[]
        def stop():
            acquired=lock.acquire_stop(timeout=3);result.append(acquired);got.set()
            if acquired:
                done.wait(3);lock.release()
        worker=threading.Thread(target=stop);worker.start()
        try:
            end=time.monotonic()+2
            while not lock.stop_waiting and time.monotonic()<end:time.sleep(.001)
            self.assertTrue(lock.stop_waiting)
            self.assertFalse(got.is_set())
            self.assertFalse(lock.acquire())
            self.assertEqual(lock.check('scoutchi',idle())[0],409)
            lock.release()
            self.assertTrue(got.wait(2));self.assertEqual(result,[True])
            self.assertFalse(lock.acquire())
        finally:
            done.set();worker.join(4)
        self.assertFalse(worker.is_alive());self.assertTrue(lock.acquire());lock.release()

    def test_stop_wait_timeout_does_not_run_later(self):
        lock=safety.TransitionLock();self.assertTrue(lock.acquire())
        self.assertFalse(lock.acquire_stop(timeout=0))
        self.assertFalse(lock.stop_waiting)
        lock.release();self.assertTrue(lock.acquire());lock.release()

    def test_stop_waiters_are_fifo(self):
        lock=safety.TransitionLock();self.assertTrue(lock.acquire());order=[]
        def stop(index):
            if lock.acquire_stop(timeout=3):
                order.append(index);lock.release()
        workers=[]
        try:
            for i in (1,2):
                t=threading.Thread(target=stop,args=(i,));t.start();workers.append(t)
                end=time.monotonic()+2
                while time.monotonic()<end:
                    with lock._condition:
                        if len(lock._stop_queue)==i:break
                    time.sleep(.001)
                with lock._condition:self.assertEqual(len(lock._stop_queue),i)
        finally:
            lock.release()
            for t in workers:t.join(4)
        self.assertEqual(order,[1,2]);self.assertFalse(lock.stop_waiting)

    def test_pending_idle_is_not_confirmation(self):
        lock = safety.TransitionLock()
        self.assertIsNone(lock.check('scoutchi', idle()))
        self.assertTrue(lock.has_pending)
        self.assertEqual(lock.check('mole', idle())[0], 503)
        state = idle()
        state['scoutchi'] = safety.BUSY
        self.assertEqual(lock.check('mole', state)[0], 409)
        self.assertFalse(lock.has_pending)
        self.assertIsNone(lock.check('mole', idle()))

    def test_confirm_stop_requires_idle_evidence(self):
        lock = safety.TransitionLock()
        self.assertIsNone(lock.check('cracking', idle()))
        lock.confirm_stop('cracking', {})
        self.assertTrue(lock.has_pending)
        lock.confirm_stop('cracking', idle())
        self.assertFalse(lock.has_pending)

    def test_synchronous_observation_does_not_create_background_reservation(self):
        lock = safety.TransitionLock()
        self.assertIsNone(lock.check('vigie', idle(), reserve=False))
        self.assertFalse(lock.has_pending)


class SourceWiring(unittest.TestCase):
    @staticmethod
    def literal_frozenset(name):
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
                return ast.literal_eval(node.value.args[0])
        raise AssertionError('missing declaration: ' + name)

    def test_passive_view_is_not_a_transition(self):
        self.assertNotIn('map_view', self.literal_frozenset('_ACTIVITY_TRANSITIONS'))
        self.assertFalse(set(calls(defs['map_view'])) & {'_require_activity_idle', 'start', 'stop', '_systemctl'})

    def test_mutation_routes_serialized_and_remote_actions_closed(self):
        expected = {'toggle', 'mirage_start', 'mirage_stop', 'mirage_deauth_start',
                    'mirage_deauth_stop', 'wps_start', 'wps_stop', 'crack_test', 'crack_stop',
                    'vigie_monitor_start', 'vigie_monitor_stop', 'vigie_monitor_force', 'vigie_ports', 'vigie_data',
                    'scoutchi_toggle', 'mole_toggle', 'mole_crack', 'mole_relay',
                    'hugin_msf_scan', 'hugin_msf_connect', 'hugin_msf_disconnect', 'hugin_run', 'hugin_session_run'}
        self.assertTrue(expected <= self.literal_frozenset('_ACTIVITY_TRANSITIONS'))
        self.assertEqual(self.literal_frozenset('_UNVERIFIED_REMOTE_ACTIONS'),
                         {'hugin_msf_scan', 'hugin_msf_connect', 'hugin_run', 'hugin_session_run'})
        self.assertIn('_activity_transition.acquire', calls(defs['_protect_activity_transition']))
        self.assertIn('_activity_transition.release', calls(defs['_release_activity_transition']))

    def test_all_console_pages_share_handheld_frame(self):
        for path in (ROOT/'templates').glob('*.html'):
            with self.subTest(page=path.name):
                text=path.read_text()
                self.assertEqual(text.count('href="/static/kiosk-scroll.css"'),text.count('</head>'))
                self.assertIn('content="width=480, initial-scale=1',text)
        css=(ROOT/'static/kiosk-scroll.css').read_text()
        self.assertIn('width: min(480px, 100vw)',css)
        self.assertIn('height: min(320px, 100vh)',css)

    def test_vertical_scroll_contract_and_fullscreen_exceptions(self):
        pages=('connection','crack_gpu','crack_result','cracking','hugin','hugin_activity','hugin_file',
               'hugin_files','hugin_machine','hugin_msf','hugin_plan','journal','mirage','mirage_portal',
               'mole','scan','scoutchi','scoutchi_history','settings_access','settings_password',
               'setup_done','setup_wifi','sly_conflict','sly_history','vigie','vigie_detail',
               'whitelist_page','wps','stop_pending')
        for name in pages:
            with self.subTest(page=name):
                text=(ROOT/'templates'/f'{name}.html').read_text()
                self.assertIn('href="/static/kiosk-scroll.css"',text)
                self.assertIn('kiosk-scroll"',text)
        for name in ('home','map'):
            text=(ROOT/'templates'/f'{name}.html').read_text()
            self.assertIn('href="/static/kiosk-scroll.css"',text)
            self.assertNotRegex(text,r'class="[^"]*\bkiosk-scroll\b')
        self.assertNotIn('::-webkit-scrollbar { width:0;', (ROOT/'templates'/'journal.html').read_text())

    def test_local_action_handlers_have_defensive_checks(self):
        # Static check only. No handler or its operational actions are executed.
        for name in ('crack_test', 'vigie_monitor_start', 'vigie_monitor_force', 'vigie_ports', 'vigie_data',
                     'scoutchi_toggle', 'mole_toggle', 'mole_relay', 'mole_crack', '_systemctl'):
            with self.subTest(handler=name):
                self.assertIn('_require_activity_idle', calls(defs[name]))
        n = defs['_systemctl']
        guard_positions = [c.lineno for c in ast.walk(n) if isinstance(c, ast.Call) and
                           ast.unparse(c.func) == '_require_activity_idle']
        command_positions = [c.lineno for c in ast.walk(n) if isinstance(c, ast.Call) and
                             ast.unparse(c.func) == 'subprocess.run']
        self.assertLess(max(guard_positions), min(command_positions))


class HookIsolation(unittest.TestCase):
    class Blocked(Exception):
        def __init__(self, code, **kwargs):
            super().__init__(code)
            self.code = code

    def fixture(self, endpoint, states, args=None, view_args=None):
        gate = safety.TransitionLock()
        req = SimpleNamespace(endpoint=endpoint,args=args or {},view_args=view_args or {})
        context = SimpleNamespace()
        checked = Mock(return_value=states)
        def abort(code, **kwargs):
            raise self.Blocked(code, **kwargs)
        names = ('_explicit_stop_request', '_protect_activity_transition', '_release_activity_transition', '_require_activity_idle')
        nodes = []
        for name in names:
            node = ast.parse(ast.unparse(defs[name])).body[0]
            node.decorator_list = []
            nodes.append(node)
        env = dict(request=req, g=context, abort=abort, refusal=safety.refusal,
                   has_request_context=lambda: True, _activity_states=checked,
                   _activity_transition=gate, app_state={'active_mode': None},
                   _ACTIVITY_TRANSITIONS=SourceWiring.literal_frozenset('_ACTIVITY_TRANSITIONS'),
                   _UNVERIFIED_REMOTE_ACTIONS=SourceWiring.literal_frozenset('_UNVERIFIED_REMOTE_ACTIONS'),
                   _STOP_ONLY_ENDPOINTS=SourceWiring.literal_frozenset('_STOP_ONLY_ENDPOINTS'),
                   _STOP_INTENT_ENDPOINTS=SourceWiring.literal_frozenset('_STOP_INTENT_ENDPOINTS'),
                   _is_local=lambda:True,_check_allowed_token=Mock(),jsonify=lambda x:x,
                   render_template=Mock(return_value='stop fixture'),
                   __builtins__={'getattr': getattr})
        exec(compile(ast.Module(nodes, []), '<inert-request-hooks>', 'exec'), env)
        return env, gate, checked

    def test_echo_remains_accessible_while_scoutchi_observed_busy(self):
        state = idle()
        state['scoutchi'] = safety.BUSY
        env, gate, checked = self.fixture('map_view', state)
        self.assertTrue(gate.acquire())
        try:
            self.assertIsNone(env['_protect_activity_transition']())
            env['_release_activity_transition'](None)
            self.assertFalse(gate.acquire())
            checked.assert_not_called()
        finally:
            gate.release()

    def test_other_local_request_refused_before_dummy_work(self):
        state = idle()
        state['scoutchi'] = safety.BUSY
        env, gate, checked = self.fixture('mole_toggle', state)
        work = Mock()
        env['_protect_activity_transition']()
        try:
            with self.assertRaises(self.Blocked) as blocked:
                env['_require_activity_idle']('mole')
                work()
            self.assertEqual(blocked.exception.code, 409)
            work.assert_not_called()
        finally:
            env['_release_activity_transition'](None)
        self.assertTrue(gate.acquire())
        gate.release()

    def test_unknown_refusal_and_release(self):
        state = idle()
        state['scoutchi'] = safety.UNKNOWN
        env, gate, checked = self.fixture('mole_toggle', state)
        env['_protect_activity_transition']()
        try:
            with self.assertRaises(self.Blocked) as blocked:
                env['_require_activity_idle']('mole')
            self.assertEqual(blocked.exception.code, 503)
        finally:
            env['_release_activity_transition'](None)
        self.assertTrue(gate.acquire())
        gate.release()

    def test_remote_request_rejected_before_observation(self):
        env, gate, checked = self.fixture('hugin_run', idle())
        with self.assertRaises(self.Blocked) as blocked:
            env['_protect_activity_transition']()
        self.assertEqual(blocked.exception.code, 409)
        checked.assert_not_called()

    def test_explicit_stop_admission_does_not_require_idle_peers(self):
        state = idle()
        state['scoutchi'] = safety.BUSY
        env, gate, checked = self.fixture('crack_stop', state)
        env['_protect_activity_transition']()
        try:
            checked.assert_not_called()
            self.assertFalse(gate.acquire())
        finally:
            env['_release_activity_transition'](None)

    def test_stop_only_request_cannot_enter_any_start_path(self):
        env,gate,checked=self.fixture('scoutchi_toggle',idle(),args={'intent':'stop'})
        env['_protect_activity_transition']()
        try:
            self.assertTrue(env['g'].activity_stop_only)
            with self.assertRaises(self.Blocked):env['_require_activity_idle']('scoutchi')
            checked.assert_not_called()
        finally:env['_release_activity_transition'](None)

    def test_mixed_or_unrelated_intent_does_not_get_stop_priority(self):
        for endpoint,args,view_args in [('mole_toggle',{'intent':'start'},{}),
              ('crack_test',{'intent':'stop'},{}),('toggle',{'intent':'stop'},{'name':'mirage'})]:
            env,gate,_=self.fixture(endpoint,idle(),args,view_args)
            self.assertFalse(env['_explicit_stop_request']())
        env,_,_=self.fixture('toggle',idle(),{'intent':'stop'},{'name':'bjorn'})
        self.assertTrue(env['_explicit_stop_request']())

    def test_expired_stop_queue_returns_truthful_nonexecution(self):
        for endpoint in ('crack_stop','vigie_monitor_stop','wps_stop'):
            env,gate,checked=self.fixture(endpoint,idle());gate.acquire_stop=Mock(return_value=False)
            response=env['_protect_activity_transition']()
            self.assertEqual(response[1],503)
            self.assertFalse(getattr(env['g'],'activity_transition_held',False))
            checked.assert_not_called()
            if endpoint in ('crack_stop','vigie_monitor_stop'):
                self.assertIs(response[0]['ok'],False)
            else:env['render_template'].assert_called_once()

    def test_invalid_recovery_token_does_not_enter_stop_queue(self):
        env,gate,_=self.fixture('connection_recover',idle());gate.acquire_stop=Mock()
        env['_check_allowed_token'].side_effect=self.Blocked(403)
        with self.assertRaises(self.Blocked):env['_protect_activity_transition']()
        gate.acquire_stop.assert_not_called()

    def test_launch_guard_without_transition_lock_fails_closed(self):
        env, gate, checked = self.fixture('scoutchi_toggle', idle())
        with self.assertRaises(self.Blocked) as blocked:
            env['_require_activity_idle']('scoutchi')
        self.assertEqual(blocked.exception.code, 503)
        checked.assert_not_called()


if __name__ == '__main__':
    unittest.main(verbosity=2)
