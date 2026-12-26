"""Negative tests for the shared stop guard. Only fake services and replies.
No live app import, real process control, operational engine, or device needed.
"""
import ast
import unittest
from unittest.mock import Mock, call
from types import SimpleNamespace
from test_launcher import defs, calls


class RequestBlocked(Exception):
    pass


class StopSafety(unittest.TestCase):
    def fixture(self, targets, replies, units=None, observed=None):
        node = ast.parse(ast.unparse(defs['stop'])).body[0]
        node.decorator_list = []
        self.assertFalse(set(calls(node)) - {'reversed','SERVICES.get','_systemctl','abort',
            'OWNER_UNITS.get','unit.removesuffix','read_unit_states','any','observed.get',
            'has_request_context','getattr','_activity_transition.confirm_stop'})
        control = Mock(side_effect=replies)
        refuse = Mock(side_effect=RequestBlocked)
        units=units if units is not None else {owner:tuple(f'{svc}.service' for svc in values) for owner,values in targets.items()}
        known=observed if observed is not None else dict.fromkeys((u for values in units.values() for u in values),'idle')
        reader=Mock(return_value=known);gate=SimpleNamespace(confirm_stop=Mock())
        env = dict(SERVICES=targets,OWNER_UNITS=units,read_unit_states=reader,_activity_transition=gate,
                   has_request_context=lambda:True,g=SimpleNamespace(activity_transition_held=True),
                   _systemctl=control, abort=refuse,__builtins__={'reversed': reversed,'any':any,'getattr':getattr})
        exec(compile(ast.Module([node], []), '<isolated-stop-guard>', 'exec'), env)
        return env['stop'], control, refuse, reader, gate

    def check_rejection(self, targets, replies, expected_calls, mode='dummy'):
        stop, control, refuse, reader, gate = self.fixture(targets, replies)
        later = Mock()
        with self.assertRaises(RequestBlocked):
            stop(mode)
            later()
        refuse.assert_called_once()
        self.assertEqual(refuse.call_args.args, (503,))
        later.assert_not_called();reader.assert_not_called();gate.confirm_stop.assert_not_called()
        self.assertEqual(control.call_args_list, expected_calls)

    def test_existing_success_path_unchanged(self):
        stop, control, refuse, reader, gate = self.fixture({'dummy': ['alpha', 'beta']}, [True, True])
        stop('dummy')
        self.assertEqual(control.call_args_list, [call('stop', 'beta',confirm=False), call('stop', 'alpha',confirm=False)])
        reader.assert_called_once_with(('alpha.service','beta.service'))
        gate.confirm_stop.assert_called_once_with('dummy',{'dummy':'idle'})
        refuse.assert_not_called()

    def test_stop_covers_complete_owner_not_start_only_list(self):
        stop,control,refuse,reader,gate=self.fixture({'dummy':['alpha']},[True,True],units={'dummy':('alpha.service','aux.service')})
        stop('dummy')
        self.assertEqual(control.call_args_list,[call('stop','aux',confirm=False),call('stop','alpha',confirm=False)])
        gate.confirm_stop.assert_called_once()

    def test_successful_command_with_busy_or_unknown_service_not_confirmed(self):
        for state in ('busy','unknown'):
            stop,control,refuse,reader,gate=self.fixture({'dummy':['alpha']},[True],observed={'alpha.service':state})
            with self.assertRaises(RequestBlocked):stop('dummy')
            gate.confirm_stop.assert_not_called()

    def test_first_stop_rejected(self):
        self.check_rejection({'dummy': ['alpha', 'beta']}, [False, True],
                             [call('stop', 'beta',confirm=False), call('stop', 'alpha',confirm=False)])

    def test_last_stop_rejected(self):
        self.check_rejection({'dummy': ['alpha', 'beta']}, [True, False],
                             [call('stop', 'beta',confirm=False), call('stop', 'alpha',confirm=False)])

    def test_all_stops_rejected(self):
        self.check_rejection({'dummy': ['alpha', 'beta']}, [False, False],
                             [call('stop', 'beta',confirm=False), call('stop', 'alpha',confirm=False)])

    def test_empty_target_rejected(self):
        self.check_rejection({'dummy': []}, [], [])

    def test_unknown_target_rejected(self):
        self.check_rejection({}, [], [])

    def test_shared_stop_rejection_not_locally_swallowed(self):
        # Conservative AST assertion: the existing direct callers may not
        # dismiss a stop failure with an enclosing exception handler.
        found = 0
        for fn in defs.values():
            if fn.name == 'stop':
                continue
            stops = [node for node in ast.walk(fn)
                     if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                     and node.func.id == 'stop']
            found += len(stops)
            for block in ast.walk(fn):
                if isinstance(block, ast.Try) and block.handlers:
                    self.assertFalse(any(stop_node in ast.walk(block) for stop_node in stops))
        self.assertGreater(found, 0)


if __name__ == '__main__':
    unittest.main(verbosity=2)
