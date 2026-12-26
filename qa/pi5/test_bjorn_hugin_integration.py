"""Five defensive integration findings; mock services and neutral CSV fixtures.
No external application import, device commands, live file access or network.
"""
import ast
import csv
import io
import os
import unittest
from pathlib import Path
from unittest.mock import Mock
from types import SimpleNamespace

ROOT=Path(os.environ.get("FENNEC_ROOT",".")).resolve()
def isolate(filename,names,env):
    tree=ast.parse((ROOT/filename).read_text())
    selected=[]
    for node in tree.body:
        if isinstance(node,(ast.FunctionDef,ast.ClassDef)) and node.name in names:
            node.decorator_list=[]
            selected.append(node)
    assert len(selected)==len(names)
    exec(compile(ast.Module(body=selected,type_ignores=[]),"<isolated-review>","exec"),env)
    return env

class StartAcknowledgment(unittest.TestCase):
    def fixture(self,outcomes,selected=None,name="bjorn"):
        return isolate("app.py",{"start","toggle"},dict(
            SERVICES={name:["dummy-one","dummy-two"]},MODES={name:{}},
            _systemctl=Mock(side_effect=outcomes),vigie_monitor=SimpleNamespace(monitor_state={"active":False}),
            app_state={"active_mode":selected},bjorn_wifi_gate=lambda:(True,None),
            stop=Mock(),request=SimpleNamespace(args={}),redirect=lambda x:x,url_for=lambda page,**kw:kw,
            log_event=Mock(),MODULE_LABEL={name:"Fixture"},_failed_seen=set()))
    def test_both_fail_not_a_successful_start(self):
        env=self.fixture([False,False])
        response=env["toggle"]("bjorn")
        self.assertIn("not confirmed",response["err"])
        self.assertIsNone(env["app_state"]["active_mode"])
        self.assertEqual(env["_systemctl"].call_count,2)
        env["stop"].assert_not_called()
        self.assertEqual(env["log_event"].call_args.args,("bjorn","warn","Bjorn start not confirmed"))
    def test_partial_failure_does_not_claim_selection(self):
        for outcomes in ([True,False],[False,True]):
            with self.subTest(outcomes=outcomes):
                env=self.fixture(outcomes,selected="other")
                response=env["toggle"]("bjorn")
                self.assertIn("not confirmed",response["err"])
                self.assertEqual(env["app_state"]["active_mode"],"other")
                self.assertEqual(env["_systemctl"].call_count,2)
                env["stop"].assert_called_once_with("other")
                self.assertNotIn(("bjorn","info","Fixture started"),
                                 [c.args for c in env["log_event"].call_args_list])
    def test_acknowledged_mock_preserves_existing_flow(self):
        env=self.fixture([True,True])
        self.assertNotIn("err",env["toggle"]("bjorn"))
        self.assertEqual(env["app_state"]["active_mode"],"bjorn")
        self.assertEqual(env["_systemctl"].call_count,2)
    def test_explicit_stop_never_starts_or_changes_other_selection(self):
        env=self.fixture([],selected="other")
        env["request"].args={"intent":"stop"}
        env["vigie_monitor"].monitor_state["active"]=True
        env["vigie_monitor"].stop=Mock()
        response=env["toggle"]("bjorn")
        self.assertNotIn("err",response)
        env["stop"].assert_called_once_with("bjorn")
        env["_systemctl"].assert_not_called()
        env["vigie_monitor"].stop.assert_not_called()
        self.assertEqual(env["app_state"]["active_mode"],"other")
    def test_other_mode_retains_previous_behavior(self):
        env=self.fixture([False,False],name="other")
        self.assertNotIn("err",env["toggle"]("other"))
        self.assertEqual(env["app_state"]["active_mode"],"other")

class PassiveView(unittest.TestCase):
    def fixture(self,active,selected,failed=False):
        tree=ast.parse((ROOT/"app.py").read_text())
        mode=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=="mode")
        branch=next(n for n in mode.body if isinstance(n,ast.If) and ast.unparse(n.test)=="name == 'bjorn'")
        fn=ast.parse("def check(name):\n    pass").body[0];fn.body=[branch]
        env=dict(is_active=Mock(return_value=active),app_state={"active_mode":selected},
            _is_failed=Mock(return_value=failed),request=SimpleNamespace(host="fixture.invalid:5000",args={}),
            connection_state=lambda:{"type":"fixture","name":"Fixture"},local_subnet=lambda:None,
            MODES={"bjorn":{"name":"Fixture"}},render_template=lambda page,**kw:kw)
        exec(compile(ast.Module(body=[fn],type_ignores=[]),"<isolated-view>","exec"),env)
        return env
    def test_passive_view_does_not_rewrite_selection(self):
        env=self.fixture(True,"other")
        view=env["check"]("bjorn")
        self.assertEqual(env["app_state"]["active_mode"],"other")
        self.assertTrue(view["bjorn_conflict"]);self.assertFalse(view["bjorn_selected"])
    def test_pending_view_exposes_actual_selection(self):
        env=self.fixture(False,"bjorn")
        view=env["check"]("bjorn")
        self.assertTrue(view["starting"]);self.assertTrue(view["bjorn_selected"])
        self.assertFalse(view["bjorn_conflict"])
    def test_failed_selected_state_does_not_become_idle(self):
        env=self.fixture(False,"bjorn",True)
        view=env["check"]("bjorn")
        self.assertFalse(view["starting"]);self.assertTrue(view["bjorn_selected"])

class DataAvailability(unittest.TestCase):
    def fixture(self,contents):
        def opener(path,*a,**kw):
            value=contents[path]
            if isinstance(value,Exception):raise value
            return io.StringIO(value)
        return isolate("hugin.py",{"CsvRead","StatsRead","_read_csv","_ipkey","read_machines","read_stats"},
            dict(csv=csv,open=opener,NETKB="fixture-net",LIVESTATUS="fixture-stats",
                 FIXED_COLS=["MAC Address","IPs","Hostnames","Alive","Ports"],SERVICE_MODULES={}))
    def test_header_only_explicitly_empty(self):
        env=self.fixture({"fixture-net":"MAC Address,IPs,Hostnames,Alive,Ports\n",
                          "fixture-stats":"Total Open Ports,Alive Hosts Count,All Known Hosts Count,Vulnerabilities Count\n"})
        machines=env["read_machines"]();stats=env["read_stats"]()
        self.assertEqual(machines,[]);self.assertTrue(machines.available)
        self.assertEqual(stats,{});self.assertTrue(stats.available)
    def test_missing_source_distinct_from_empty(self):
        env=self.fixture({"fixture-net":OSError(),"fixture-stats":OSError()})
        self.assertFalse(env["read_machines"]().available)
        self.assertFalse(env["read_stats"]().available)
    def test_valid_zero_is_not_unknown(self):
        env=self.fixture({"fixture-stats":"Total Open Ports,Alive Hosts Count,All Known Hosts Count,Vulnerabilities Count\n0,0,0,0\n"})
        stats=env["read_stats"]()
        self.assertTrue(stats.available)
        self.assertEqual(dict(stats),{"open_ports":0,"alive":0,"known":0,"vulns":0})
    def test_invalid_missing_negative_counters_unknown(self):
        env=self.fixture({"fixture-stats":"Total Open Ports,Alive Hosts Count,Vulnerabilities Count\ninvalid,-2,0\n"})
        stats=env["read_stats"]()
        self.assertEqual(dict(stats),{"open_ports":None,"alive":None,"known":None,"vulns":0})
    def test_neutral_records_keep_existing_list_shape(self):
        env=self.fixture({"fixture-net":"MAC Address,IPs,Hostnames,Alive,Ports\nfixture,,Demo,1,\n"})
        machines=env["read_machines"]()
        self.assertTrue(isinstance(machines,list));self.assertTrue(machines.available)
        self.assertEqual(len(machines),1);self.assertEqual(machines[0]["hostname"],"Demo")

if __name__=="__main__":unittest.main(verbosity=2)
