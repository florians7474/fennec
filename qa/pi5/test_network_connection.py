"""Station management only: isolated routes and fake NetworkManager transactions."""
import ast
import ipaddress
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call

ROOT = Path(os.environ.get("FENNEC_ROOT", Path(__file__).resolve().parents[2])).resolve()
sys.path.insert(0, str(ROOT))
import allowed_store
from activity_safety import OWNER_UNITS

A = "02:00:00:00:00:01"
B = "02:00:00:00:00:02"
LABEL = "Fixture"
TOKEN = "fixture"
AP = {"bssid": A, "ssid": LABEL.encode(), "path": "/fixture", "flags": 1, "wpa": 0, "rsn": 0x100}
NAMES = {"_nmcli_read", "_nmcli_split", "station_snapshot", "connection_state",
         "primary_ip", "wifi_active", "known_wifi_profiles", "scan_wifi_simple",
         "_network_idle", "_network_redirect", "_network_helper", "connection",
         "connection_to", "connection_stop", "connection_state_json", "setup_wifi",
         "setup_wifi_connect", "setup_done", "setup_wifi_skip"}


def result(stdout="", code=0):
    return SimpleNamespace(stdout=stdout, stderr="neutral diagnostic", returncode=code)


def isolated(**overrides):
    tree = ast.parse((ROOT / "app.py").read_text())
    nodes = []
    for n in tree.body:
        if isinstance(n, ast.FunctionDef) and n.name in NAMES:
            n.decorator_list = []
            nodes.append(n)
        if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "_NETWORK_MESSAGES" for t in n.targets):
            nodes.append(n)
    runner = Mock(return_value=result())
    lock = SimpleNamespace(has_pending=False, acquire=Mock(return_value=True), release=Mock())
    env = dict(WIFI_IFACE="wlan0", subprocess=SimpleNamespace(run=runner, SubprocessError=subprocess.SubprocessError),
               re=re, ipaddress=ipaddress, json=json, time=time, allowed_store=allowed_store,
               _activity_states=lambda:dict.fromkeys(OWNER_UNITS, "idle"), _activity_transition=lock,
               OWNER_UNITS=OWNER_UNITS, request=SimpleNamespace(args={},form={}), session={},
               redirect=lambda route, **kw:route, url_for=lambda page, **kw:(page, kw),
               render_template=lambda page, **kw:kw, jsonify=lambda value:value,
               _check_allowed_token=Mock(), _allowed_token=lambda:TOKEN, _is_local=lambda:True,
               pwd=SimpleNamespace(getpwuid=lambda uid:SimpleNamespace(pw_name="fixture-user")),
               os=SimpleNamespace(geteuid=lambda:1000,environ={}))
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "<station-fixtures>", "exec"), env)
    env.update(overrides)
    return env


class Observations(unittest.TestCase):
    def test_nmcli_error_is_unknown_not_offline(self):
        e = isolated()
        e["subprocess"].run.return_value = result("eth0:ethernet:connected", 1)
        self.assertFalse(e["connection_state"]()["available"])
        self.assertIsNone(e["connection_state"]()["type"])

    def test_ethernet_priority(self):
        e = isolated()
        e["subprocess"].run.return_value = result("eth0:ethernet:connected\nwlan0:wifi:connected")
        self.assertEqual(e["connection_state"]()["type"], "ethernet")

    def test_station_and_offline(self):
        e = isolated()
        e["subprocess"].run.side_effect = [result("wlan0:wifi:connected"), result("yes:Fixture:02\\:00\\:00\\:00\\:00\\:01:wlan0")]
        self.assertEqual(e["connection_state"]()["type"], "wifi")
        e["subprocess"].run.side_effect = [result("wlan0:wifi:disconnected"), result("")]
        state = e["connection_state"]()
        self.assertTrue(state["available"])
        self.assertIsNone(state["type"])

    def test_inconsistent_station_is_unknown(self):
        e = isolated()
        e["subprocess"].run.side_effect = [result("wlan0:wifi:connected"), result("")]
        self.assertFalse(e["connection_state"]()["available"])

    def test_usb_ignored_and_cached_station_read(self):
        e = isolated()
        e["subprocess"].run.return_value = result("yes:Fixture:02\\:00\\:00\\:00\\:00\\:01:wlan1")
        self.assertEqual(e["wifi_active"](), (None,None))
        args = e["subprocess"].run.call_args.args[0]
        self.assertIn("wlan0", args)
        self.assertEqual(args[-2:], ["--rescan","no"])

    def test_failed_association_no_success(self):
        e=isolated()
        e["subprocess"].run.return_value=result("yes:Fixture:02\\:00\\:00\\:00\\:00\\:01:wlan0",1)
        self.assertFalse(e["station_snapshot"]()["available"])

    def test_actual_profile_ssid_not_label(self):
        e=isolated()
        e["subprocess"].run.side_effect=[result("11111111-2222-3333-4444-555555555555:802-11-wireless"),
                                         result("Actual\\:SSID\n02\\:00\\:00\\:00\\:00\\:01\nwlan0\n")]
        self.assertEqual(e["known_wifi_profiles"](), [{"ssid":"Actual:SSID","bssid":A}])

    def test_profile_failure_distinct_from_empty(self):
        e=isolated()
        e["subprocess"].run.return_value=result("",1)
        self.assertIsNone(e["known_wifi_profiles"]())
        e["subprocess"].run.return_value=result("")
        self.assertEqual(e["known_wifi_profiles"](), [])

    def test_station_scan_normal_and_error(self):
        e=isolated()
        e["subprocess"].run.return_value=result("Fixture:02\\:00\\:00\\:00\\:00\\:01:40:WPA2\nFixture:02\\:00\\:00\\:00\\:00\\:02:85:WPA2")
        self.assertEqual(e["scan_wifi_simple"]()[0]["bssid"],B)
        self.assertEqual(len(e["scan_wifi_simple"](rescan=False,deduplicate=False)),2)
        self.assertIn("wlan0",e["subprocess"].run.call_args.args[0])
        e["subprocess"].run.return_value=result("",1)
        self.assertIsNone(e["scan_wifi_simple"]())
        e["subprocess"].run.return_value=result("")
        self.assertEqual(e["scan_wifi_simple"](),[])

    def test_primary_ip_selected_interface_validated(self):
        e=isolated()
        e["subprocess"].run.return_value=result("not-an-address\n127.0.0.1/8\n192.0.2.3/24")
        self.assertEqual(e["primary_ip"]({"type":"wifi","iface":"wlan0"}),"192.0.2.3")
        self.assertEqual(e["subprocess"].run.call_args.args[0][-1],"wlan0")


class Routes(unittest.TestCase):
    def env(self):
        return isolated(connection_state=lambda:{"type":"wifi","name":LABEL,"iface":"wlan0"},
                        station_snapshot=lambda:{"available":True,"ssid":LABEL,"bssid":A},
                        known_wifi_profiles=lambda:[{"ssid":"Fixture","bssid":None}],
                        scan_wifi_simple=Mock(return_value=[{"ssid":LABEL,"bssid":A}]),
                        load_whitelist=lambda:[{"name":"Renamed","bssid":A},{"name":"Fixture","bssid":B}],
                        _network_helper=Mock(return_value="connected"))

    def test_only_exact_active_row_and_actual_name(self):
        e=self.env()
        page=e["connection"]()
        rows=page["networks"]
        self.assertEqual([r["bssid"] for r in rows if r["connected"]],[A])
        self.assertEqual(rows[0]["ssid"],LABEL)
        self.assertTrue(rows[0]["connectable"])
        self.assertNotIn("key",rows[0])

    def test_unavailable_register_does_not_block_status(self):
        e=self.env()
        e["load_whitelist"]=Mock(side_effect=allowed_store.Unavailable)
        page=e["connection"]()
        self.assertFalse(page["available"])
        self.assertEqual(page["current"]["bssid"],A)

    def test_nonregistered_connection_still_visible(self):
        e=self.env();e["load_whitelist"]=lambda:[]
        self.assertEqual(e["connection"]()["current"]["name"],LABEL)

    def test_mutation_refuses_unknown_or_busy_without_helper(self):
        e=self.env()
        for state in ("busy","unknown"):
            e["_activity_states"]=lambda:dict.fromkeys(OWNER_UNITS,state)
            self.assertEqual(e["connection_to"](A)[1]["notice"],"busy")
            self.assertEqual(e["connection_stop"]()[1]["notice"],"busy")
            self.assertEqual(e["setup_wifi_connect"]()[1]["notice"],"busy")
        e["_network_helper"].assert_not_called()

    def test_pending_transition_refuses_change(self):
        e=self.env();e["_activity_transition"].has_pending=True
        self.assertEqual(e["connection_to"](A)[1]["notice"],"busy")
        e["_network_helper"].assert_not_called()

    def test_manual_uses_only_valid_selected_identity_not_label(self):
        e=self.env()
        self.assertEqual(e["connection_to"](A)[1]["notice"],"connected")
        e["_network_helper"].assert_called_once_with(A,None,"")
        e["_check_allowed_token"].assert_called_once()

    def test_unknown_selection_refused(self):
        e=self.env()
        self.assertEqual(e["connection_to"]("invalid")[1]["notice"],"invalid")
        self.assertEqual(e["connection_to"]("02:00:00:00:00:03")[1]["notice"],"unlisted")
        e["_network_helper"].assert_not_called()

    def test_disconnect_reports_helper_failure(self):
        e=self.env()
        e["_network_helper"].return_value="uncertain"
        self.assertEqual(e["connection_stop"]()[1]["notice"],"uncertain")

    def test_setup_exact_ssid_and_invalid_bssid(self):
        e=self.env()
        e["request"].form={"ssid":" Local d'essai ","bssid":A,"key":" neutral "}
        self.assertEqual(e["setup_wifi_connect"]()[0],"setup_done")
        e["_network_helper"].assert_called_once_with(A," Local d'essai "," neutral ")
        e["_network_helper"].reset_mock()
        e["request"].form["bssid"]="invalid"
        self.assertEqual(e["setup_wifi_connect"]()[1]["notice"],"invalid")
        e["_network_helper"].assert_not_called()

    def test_setup_busy_scan_cached_only(self):
        e=self.env()
        e["_activity_states"]=lambda:dict.fromkeys(OWNER_UNITS,"busy")
        self.assertTrue(e["setup_wifi"]()["scan_deferred"])
        e["scan_wifi_simple"].assert_called_once_with(rescan=False)
        e["_activity_transition"].release.assert_called_once()

    def test_ready_screen_uses_actual_account(self):
        e=self.env()
        e["primary_ip"]=lambda conn:"192.0.2.3"
        self.assertEqual(e["setup_done"]()["user"],"fixture-user")

    def test_post_routes_and_shared_transition(self):
        tree=ast.parse((ROOT/"app.py").read_text())
        names={"connection_to","connection_stop","setup_wifi_connect"}
        for n in tree.body:
            if isinstance(n,ast.FunctionDef) and n.name in names:
                methods=[ast.literal_eval(k.value) for d in n.decorator_list if isinstance(d,ast.Call)
                         for k in d.keywords if k.arg=="methods"]
                self.assertEqual(methods,[["POST"]])
            if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=="_ACTIVITY_TRANSITIONS" for t in n.targets):
                self.assertTrue(names <= set(ast.literal_eval(n.value.args[0])))

    def test_helper_input_not_argument_and_safe_failure(self):
        e=isolated()
        runner=e["subprocess"].run
        runner.side_effect=[result("fennec-network-v2"),result("neutral internal detail",2)]
        self.assertEqual(e["_network_helper"](A,LABEL,"neutral fixture"),"restored")
        self.assertNotIn("neutral fixture",runner.call_args.args[0])
        self.assertEqual(json.loads(runner.call_args.kwargs["input"])["key"],"neutral fixture")
        runner.side_effect=None
        runner.return_value=result("old protocol",0)
        runner.reset_mock()
        self.assertEqual(e["_network_helper"](A,LABEL,"neutral fixture"),"helper")
        self.assertEqual(runner.call_count,1)


HELPER=runpy.run_path(str(ROOT/"system/fennec-wifi-connect"),run_name="isolated_helper")


class Transactions(unittest.TestCase):
    def manager(self):
        m=Mock()
        m.active_ap.return_value=None
        m.find_ap.return_value=AP
        m.checkpoint.return_value="/checkpoint"
        m.profiles.return_value=[(False,1,"/saved",{})]
        m.same_secret.return_value=True
        m.confirmed.side_effect=[False,True]
        m.activate.return_value="/active"
        m.add.return_value=("/new",{}, "/active")
        m.rollback.return_value=True
        return m

    def go(self,m,bssid=A,ssid=LABEL,key=""):
        return HELPER["connect"](m,bssid,ssid,key,sleep=lambda _:None)

    def test_reuse_saved_profile_without_deletion(self):
        m=self.manager()
        self.assertEqual(self.go(m),0)
        m.activate.assert_called_once_with("/saved",AP)
        m.add.assert_not_called();m.delete_candidate.assert_not_called()
        m.commit.assert_called_once_with("/checkpoint")

    def test_new_candidate_only_persisted_after_verified_link(self):
        m=self.manager()
        m.profiles.return_value=[]
        m.confirmed.side_effect=[False,True]
        self.assertEqual(self.go(m,key="neutral fixture"),0)
        m.persist.assert_called_once_with("/new",{})
        m.delete_candidate.assert_not_called()
        self.assertIn(call.confirmed(AP,"/active"),m.mock_calls)

    def test_failed_activation_rollback_and_no_saved_profile_deletion(self):
        m=self.manager();m.confirmed.side_effect=None;m.confirmed.return_value=False
        self.assertEqual(self.go(m),2)
        m.rollback.assert_called_once_with("/checkpoint")
        m.commit.assert_not_called();m.delete_candidate.assert_not_called()

    def test_failed_new_profile_only_candidate_cleaned_after_rollback(self):
        m=self.manager();m.profiles.return_value=[];m.confirmed.side_effect=None;m.confirmed.return_value=False
        self.assertEqual(self.go(m,key="neutral fixture"),2)
        m.delete_candidate.assert_called_once_with("/new")
        self.assertLess(m.mock_calls.index(call.rollback("/checkpoint")),m.mock_calls.index(call.delete_candidate("/new")))

    def test_rollback_uncertainty_not_success(self):
        m=self.manager();m.confirmed.side_effect=None;m.confirmed.return_value=False;m.rollback.return_value=False
        self.assertEqual(self.go(m),3)
        m.delete_candidate.assert_not_called()

    def test_wrong_ssid_refused_before_checkpoint(self):
        m=self.manager()
        self.assertEqual(self.go(m,ssid="Other fixture"),1)
        m.checkpoint.assert_not_called();m.activate.assert_not_called()

    def test_fallback_disconnect_only_after_checkpoint(self):
        m=self.manager();m.find_ap.return_value=None;m.scan.side_effect=[None,AP]
        m.active_ap.return_value={"bssid":B}
        self.assertEqual(self.go(m),0)
        self.assertLess(m.mock_calls.index(call.checkpoint()),m.mock_calls.index(call.disconnect()))

    def test_no_saved_profile_and_no_key_in_manual_path_refused(self):
        m=self.manager();m.profiles.return_value=[]
        self.assertEqual(self.go(m,ssid=None),2)
        m.add.assert_not_called()

    def test_confirmed_disconnect_and_failed_disconnect(self):
        m=self.manager();m.disconnected.side_effect=[False,True]
        self.assertEqual(HELPER["disconnect"](m,sleep=lambda _:None),0)
        m=self.manager();m.disconnected.return_value=False
        self.assertEqual(HELPER["disconnect"](m,sleep=lambda _:None),2)
        m.rollback.assert_called_once_with("/checkpoint")

    def test_checkpoint_only_covers_station_and_does_not_delete_profiles(self):
        cls=HELPER["NetworkManager"]
        m=cls.__new__(cls)
        m.dbus=SimpleNamespace(UInt32=int)
        m.manager=Mock()
        m.device="/fixture-station"
        m.checkpoint()
        m.manager.CheckpointCreate.assert_called_once_with(["/fixture-station"],100,0,timeout=5)

    def test_activation_confirmation_checks_new_active_path(self):
        cls=HELPER["NetworkManager"]
        m=cls.__new__(cls)
        m.device="/fixture-station"
        m.get=Mock(return_value="/previous")
        m.active_ap=Mock()
        self.assertFalse(m.confirmed(AP,"/new-activation"))
        m.active_ap.assert_not_called()

    def test_checkpoint_failure_never_disconnects_or_activates(self):
        m=self.manager();m.checkpoint.side_effect=RuntimeError("fixture")
        self.assertEqual(self.go(m),1)
        m.disconnect.assert_not_called();m.activate.assert_not_called();m.add.assert_not_called()

    def test_helper_request_validation(self):
        valid=HELPER["valid_request"]
        self.assertEqual(valid({"ssid":" Fixture ","bssid":A,"key":" neutral "}), (A," Fixture "," neutral "))
        for data in ({"ssid":"Fixture","bssid":"invalid","key":""},{"ssid":"","bssid":A,"key":""},{"ssid":"Fixture","bssid":A,"key":None}):
            with self.assertRaises(HELPER["Failed"]):valid(data)


if __name__ == "__main__":
    unittest.main()
