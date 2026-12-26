"""Negative tests for the shared stop guard. Only fake services and replies.
No live app import, real process control, operational engine, or device needed.
"""
import ast
import unittest
from unittest.mock import Mock, call
from test_launcher import defs, calls


class RequestBlocked(Exception):
    pass


class StopSafety(unittest.TestCase):
    def fixture(self, targets, replies):
        # Compile only the reviewed generic stop function, with dummy services.
        node = ast.parse(ast.unparse(defs['stop'])).body[0]
        node.decorator_list = []
        self.assertFalse(set(calls(node)) - {'reversed', 'SERVICES.get', '_systemctl', 'abort'})
        control = Mock(side_effect=replies)
        refuse = Mock(side_effect=RequestBlocked)
        env = dict(SERVICES=targets, _systemctl=control, abort=refuse,
                   __builtins__={'reversed': reversed})
        exec(compile(ast.Module([node], []), '<isolated-stop-guard>', 'exec'), env)
        return env['stop'], control, refuse

    def check_rejection(self, targets, replies, expected_calls, mode='dummy'):
        stop, control, refuse = self.fixture(targets, replies)
        later = Mock()
        with self.assertRaises(RequestBlocked):
            stop(mode)
            later()
        refuse.assert_called_once()
        self.assertEqual(refuse.call_args.args, (503,))
        later.assert_not_called()
        self.assertEqual(control.call_args_list, expected_calls)

    def test_existing_success_path_unchanged(self):
        stop, control, refuse = self.fixture({'dummy': ['alpha', 'beta']}, [True, True])
        stop('dummy')
        self.assertEqual(control.call_args_list, [call('stop', 'beta'), call('stop', 'alpha')])
        refuse.assert_not_called()

    def test_first_stop_rejected(self):
        self.check_rejection({'dummy': ['alpha', 'beta']}, [False, True],
                             [call('stop', 'beta'), call('stop', 'alpha')])

    def test_last_stop_rejected(self):
        self.check_rejection({'dummy': ['alpha', 'beta']}, [True, False],
                             [call('stop', 'beta'), call('stop', 'alpha')])

    def test_all_stops_rejected(self):
        self.check_rejection({'dummy': ['alpha', 'beta']}, [False, False],
                             [call('stop', 'beta'), call('stop', 'alpha')])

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
