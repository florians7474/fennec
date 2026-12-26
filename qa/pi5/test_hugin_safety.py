"""Defensive Hugin regression tests. No real data, service or network."""
import csv
import json
import os
import re
import stat
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from test_bjorn_hugin_integration import isolate


class ReportSafety(unittest.TestCase):
    def fixture(self, rows=(), available=True):
        env = isolate("hugin.py", {"CsvRead", "machine_vulns", "_action_status",
                      "_ipkey", "read_machines"}, dict(re=re, VULN_SUMMARY="neutral",
                      NETKB="neutral", FIXED_COLS=["MAC Address", "IPs",
                      "Hostnames", "Alive", "Ports"], SERVICE_MODULES={}))
        env["_read_csv"] = lambda _: env["CsvRead"](rows, available=available)
        return env

    def test_conflicting_mac_is_not_attributed(self):
        env = self.fixture([{"IP": "192.0.2.1", "MAC Address": "fixture-b",
                             "Vulnerabilities": "Example"}])
        result = env["machine_vulns"]("192.0.2.1", "fixture-a")
        self.assertEqual(result, [])
        self.assertTrue(result.ambiguous)

    def test_conflicting_ip_is_not_attributed(self):
        env = self.fixture([{"IP": "192.0.2.2", "MAC Address": "fixture-a",
                             "Vulnerabilities": "Example"}])
        result = env["machine_vulns"]("192.0.2.1", "fixture-a")
        self.assertEqual(result, [])
        self.assertTrue(result.ambiguous)

    def test_blank_identifiers_do_not_prove_attribution(self):
        env = self.fixture([{"IP": "", "MAC Address": "", "Vulnerabilities": "Example"}])
        result = env["machine_vulns"]("", "fixture-a")
        self.assertEqual(result, [])
        self.assertTrue(result.ambiguous)

    def test_existing_unambiguous_report_shape_preserved(self):
        env = self.fixture([{"IP": "192.0.2.1", "MAC Address": "fixture-a",
                             "Port": "fixture", "Vulnerabilities": "Example"},
                            {"IP": "192.0.2.1", "Port": "fixture-2"}])
        result = env["machine_vulns"]("192.0.2.1", "fixture-a")
        self.assertEqual(result, [{"port": "fixture", "vulns": ["Example"]},
                                  {"port": "fixture-2", "vulns": []}])
        self.assertTrue(result.available)
        self.assertFalse(result.ambiguous)

    def test_report_unavailable_not_observed_empty(self):
        self.assertFalse(self.fixture(available=False)["machine_vulns"]("", "").available)
        self.assertTrue(self.fixture()["machine_vulns"]("", "").available)

    def test_unknown_alive_label_preserves_existing_boolean(self):
        env = self.fixture([{"MAC Address": "fixture", "Alive": "pending"}])
        result = env["read_machines"]()[0]
        self.assertFalse(result["alive"])
        self.assertEqual(result["alive_label"], "unknown")

    def test_explicit_alive_states_preserved(self):
        for raw, label, value in [("0", "offline", False), ("1", "alive", True)]:
            with self.subTest(raw=raw):
                env = self.fixture([{"MAC Address": "fixture", "Alive": raw}])
                result = env["read_machines"]()[0]
                self.assertEqual((result["alive_label"], result["alive"]), (label, value))

    def test_unrecognized_action_does_not_claim_completion(self):
        parse = self.fixture()["_action_status"]
        self.assertEqual(parse("pending-fixture")[0], "unknown")
        self.assertEqual(parse("success_20260101_120000"), ("success", "2026-01-01 12:00"))
        self.assertEqual(parse("failed")[0], "failed")
        self.assertEqual(parse("done")[0], "done")


class FileSafety(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.root = Path(self.td.name)
        self.out = self.root / "output"
        self.env = isolate("hugin.py", {"CsvRead", "list_files", "machine_files",
                           "safe_output_path", "_human_size", "is_text", "read_text"},
                           dict(os=os, time=time, re=re, OUTPUT_DIR=str(self.out),
                           FILE_CATEGORIES={}, TEXT_EXT={".txt"}, PREVIEW_MAX=20))

    def test_missing_and_empty_file_roots_distinct(self):
        self.assertFalse(self.env["list_files"]().available)
        self.assertFalse(self.env["machine_files"]("192.0.2.1", "fixture").available)
        self.out.mkdir()
        self.assertTrue(self.env["list_files"]().available)
        self.assertTrue(self.env["machine_files"]("192.0.2.1", "fixture").available)

    def test_refused_reference_not_displayed_in_either_list(self):
        self.out.mkdir()
        outside = self.root / "outside.txt"
        outside.write_text("Neutral fixture")
        valid = self.out / "fixture-192.0.2.1.txt"
        valid.write_text("Neutral fixture")
        (self.out / "denied-192.0.2.1.txt").symlink_to(outside)
        all_files = self.env["list_files"]()
        self.assertEqual([f["name"] for _, group in all_files for f in group], [valid.name])
        self.assertFalse(all_files.available)
        details = self.env["machine_files"]("192.0.2.1", "fixture")
        self.assertEqual([f["name"] for f in details], [valid.name])
        self.assertFalse(details.available)
        self.assertTrue(outside.is_file())
        self.assertIsNone(self.env["safe_output_path"]("denied-192.0.2.1.txt"))

    def test_stat_failure_marks_partial_listing(self):
        self.out.mkdir()
        (self.out / "fixture.txt").write_text("Neutral fixture")
        self.env["safe_output_path"] = lambda _: str(self.out / "disappeared.txt")
        self.assertFalse(self.env["list_files"]().available)
        self.assertFalse(self.env["machine_files"]("", "fixture").available)

    def test_text_preview_error_not_unsupported_format(self):
        hugin = SimpleNamespace(safe_output_path=lambda _: "/fixture.txt",
                                is_text=lambda _: True, read_text=lambda _: (None, False))
        e = isolate("app.py", {"hugin_file"}, dict(hugin=hugin, os=os,
                    request=SimpleNamespace(args={"path": "fixture.txt"}),
                    render_template=lambda _page, **kw: kw))
        self.assertTrue(e["hugin_file"]()["preview_unavailable"])
        hugin.is_text = lambda _: False
        self.assertFalse(e["hugin_file"]()["preview_unavailable"])
        hugin.is_text = lambda _: True
        hugin.read_text = lambda _: ("", False)
        self.assertFalse(e["hugin_file"]()["preview_unavailable"])


class HistorySafety(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.root = Path(self.td.name)
        self.runs = self.root / "neutral.json"
        self.config = self.root / "config.json"
        self.env = isolate("hugin_msf.py", {"RunRead", "read_runs", "log_run",
                           "_write_private_json", "save_config"},
                           dict(os=os, json=json, RUNS=str(self.runs), CONFIG=str(self.config)))
        self.entry = dict(module="fixture", ts="2026-01-01 12:00", ip="192.0.2.1")

    def test_absent_history_is_distinct_and_can_initialize(self):
        result = self.env["read_runs"]()
        self.assertFalse(result.available)
        self.assertTrue(result.missing)
        self.assertTrue(self.env["log_run"](self.entry))
        self.assertEqual(self.env["read_runs"](), [self.entry])

    def test_valid_empty_history_distinct(self):
        self.runs.write_text("[]")
        result = self.env["read_runs"]()
        self.assertTrue(result.available)
        self.assertFalse(result.missing)
        self.assertEqual(result, [])

    def test_malformed_history_retained_byte_for_byte(self):
        for contents in ("{broken", '{"unexpected":"fixture"}', '["invalid"]',
                         '[{}]', '[{"module": "fixture", "ts": null}]'):
            with self.subTest(contents=contents):
                self.runs.write_text(contents)
                result = self.env["read_runs"]()
                self.assertFalse(result.available)
                self.assertFalse(result.missing)
                self.assertEqual(result, [])
                self.assertFalse(self.env["log_run"](self.entry))
                self.assertEqual(self.runs.read_text(), contents)

    def test_unreadable_history_does_not_write(self):
        self.env["open"] = Mock(side_effect=PermissionError)
        self.env["_write_private_json"] = Mock()
        self.assertFalse(self.env["log_run"](self.entry))
        self.env["_write_private_json"].assert_not_called()

    def test_existing_history_bound_preserved(self):
        old = [dict(self.entry, module=f"fixture-{i}") for i in range(100)]
        self.runs.write_text(json.dumps(old))
        self.assertTrue(self.env["log_run"](self.entry))
        self.assertEqual(self.env["read_runs"](), [self.entry] + old[:99])

    def test_failed_replace_preserves_history(self):
        self.runs.write_text("[]")
        with patch.object(os, "replace", side_effect=OSError("fixture")):
            self.assertFalse(self.env["log_run"](self.entry))
        self.assertEqual(self.runs.read_text(), "[]")
        self.assertEqual(list(self.root.iterdir()), [self.runs])

    def test_config_uses_private_permissions_and_existing_shape(self):
        result = self.env["save_config"]("fixture.invalid", 0, "SYNTHETIC")
        self.assertEqual(result, json.loads(self.config.read_text()))
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o600)

    def test_config_protection_failure_leaves_previous_file(self):
        self.config.write_text("previous fixture")
        with patch.object(os, "fchmod", side_effect=OSError("fixture")):
            with self.assertRaises(OSError):
                self.env["save_config"]("fixture.invalid", 0, "SYNTHETIC")
        self.assertEqual(self.config.read_text(), "previous fixture")
        self.assertEqual(list(self.root.iterdir()), [self.config])

    def test_dangling_history_link_not_treated_as_new_file(self):
        self.runs.symlink_to(self.root / "missing.json")
        self.assertFalse(self.env["read_runs"]().missing)
        self.assertFalse(self.env["log_run"](self.entry))
        self.assertTrue(self.runs.is_symlink())


if __name__ == "__main__":
    unittest.main(verbosity=2)
