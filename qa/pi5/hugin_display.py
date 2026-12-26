"""Offline defensive display checks for Hugin; no live routes or records."""
import subprocess
import unittest
from scoutchi_display import DisplayBase, ROOT, JINJA

MOCK = """(() => {
    window.fetch=async()=>{throw Error('Synthetic unavailable');};
    window.setInterval=()=>0;
})();"""

def render(name, profile):
    return subprocess.check_output([JINJA, "-B", "-c", '''
from pathlib import Path
from jinja2 import StrictUndefined
from jinja2.sandbox import SandboxedEnvironment
import sys
name, profile = sys.argv[2:]
page=SandboxedEnvironment(autoescape=True,undefined=StrictUndefined).from_string(
    (Path(sys.argv[1])/"templates"/name).read_text())
class Rows(list):
    def __init__(self, rows=(), available=True, ambiguous=False, missing=False):
        super().__init__(rows)
        self.available=available
        self.ambiguous=ambiguous
        self.missing=missing
sample=dict(name="fixture.txt",rel="fixture.txt",size_h="10 B",
            mtime="2026-01-01",text=True,category="Fixture")
machine=dict(hostname="Fixture",ip="192.0.2.1",mac="fixture",alive=False,
    alive_label="unknown",nb_ports=0,nb_actions=0,nb_mods=0,
    ports_detail=[],actions_detail=[dict(name="Example",state="unknown",when="")],
    vulns=Rows(available=profile!="missing",ambiguous=profile=="ambiguous"),
    files=Rows(available=profile!="missing"),
    msf=dict(index=dict(modules=0,cve=0),nb_cve=0,services=[]))
if profile=="incomplete":
    machine["vulns"].append(dict(port="fixture",vulns=[]))
if profile=="partial":
    machine["files"]=Rows([sample],available=False)
groups=Rows(available=profile not in ("missing","partial"))
if profile=="partial":
    groups.append(("Fixture",[sample]))
runs=Rows(available=profile not in ("invalid","missing"),missing=profile=="missing")
if profile=="valid":
    runs.append(dict(module="Example",ip="192.0.2.1",hostname="",ts="2026-01-01",
                     cve="",status="error"))
print(page.render(m=machine,machines=[machine],stats={},groups=groups,
    runs=runs,name="fixture.txt",rel="fixture.txt",content="Neutral fixture" if profile=="valid" else None,
    truncated=False,preview_unavailable=profile=="missing"))
''', str(ROOT), name, profile],text=True)


class HuginDisplay(DisplayBase):
    def open(self, name, profile="normal", width=480, height=320):
        self.fixture(render(name, profile), MOCK, width, height)

    def test_missing_vulnerability_not_absent(self):
        self.open("hugin_machine.html", "missing")
        body = self.p.locator(".body").inner_text()
        self.assertIn("Vulnerability report unavailable.", body)
        self.assertNotIn("No vulnerability recorded.", body)

    def test_ambiguous_report_not_absent(self):
        self.open("hugin_machine.html", "ambiguous")
        body = self.p.locator(".body").inner_text()
        self.assertIn("cannot be attributed", body)
        self.assertNotIn("No vulnerability recorded.", body)

    def test_incomplete_report_is_not_negative_assessment(self):
        self.open("hugin_machine.html", "incomplete")
        self.assertIn("No finding recorded for this entry", self.p.locator(".body").inner_text())
        self.assertNotIn("scanned, none found", self.p.locator(".body").inner_text())

    def test_unknown_device_state_explicit(self):
        self.open("hugin.html")
        self.assertEqual(self.p.locator(".dot").get_attribute("aria-label"), "Device state: unknown")
        self.assertIn("unknown", self.p.locator(".dot").get_attribute("class"))

    def test_detail_unknown_device_and_action(self):
        self.open("hugin_machine.html")
        self.assertIn("unknown", self.p.locator(".sous").inner_text())
        self.assertNotIn("offline", self.p.locator(".sous").inner_text())
        self.assertEqual(self.p.locator(".badge.unknown").inner_text(), "unknown")

    def test_missing_files_not_empty(self):
        self.open("hugin_files.html", "missing")
        self.assertIn("File listing unavailable or incomplete", self.p.locator(".body").inner_text())
        self.assertNotIn("No file produced", self.p.locator(".body").inner_text())

    def test_partial_global_files_preserve_existing_rows(self):
        self.open("hugin_files.html", "partial")
        self.assertIn("File listing unavailable or incomplete", self.p.locator(".body").inner_text())
        self.assertEqual(self.p.locator(".fname").inner_text(), "fixture.txt")

    def test_partial_detail_files_preserve_existing_rows(self):
        self.open("hugin_machine.html", "partial")
        self.assertIn("File listing unavailable or incomplete", self.p.locator(".body").inner_text())
        self.assertIn("fixture.txt", self.p.locator(".body").inner_text())

    def test_preview_error_distinct_from_unsupported(self):
        self.open("hugin_file.html", "missing")
        self.assertEqual(self.p.locator(".note").inner_text(), "Text preview unavailable.")
        self.open("hugin_file.html")
        self.assertIn("Binary or unsupported", self.p.locator(".note").inner_text())

    def test_valid_text_preview_preserved(self):
        self.open("hugin_file.html", "valid")
        self.assertEqual(self.p.locator("pre").inner_text(), "Neutral fixture")

    def test_activity_unavailable_not_empty_or_phantom_row(self):
        self.open("hugin_activity.html", "invalid")
        self.assertEqual(self.p.locator(".row").count(), 0)
        self.assertIn("Activity history unavailable.", self.p.locator(".list").inner_text())
        self.assertNotIn("No run yet.", self.p.locator(".list").inner_text())

    def test_new_and_existing_empty_history_differ(self):
        self.open("hugin_activity.html", "missing")
        self.assertIn("No activity history file yet.", self.p.locator(".list").inner_text())
        self.open("hugin_activity.html")
        self.assertIn("No run yet.", self.p.locator(".list").inner_text())

    def test_existing_activity_row_preserved(self):
        self.open("hugin_activity.html", "valid")
        self.assertEqual(self.p.locator(".row").count(), 1)
        self.assertIn("Example", self.p.locator(".row").inner_text())

    def test_responsive_passive_pages_and_back_target(self):
        for page in ("hugin.html","hugin_machine.html","hugin_files.html",
                     "hugin_file.html","hugin_activity.html"):
            for w,h in ((480,320),(640,480),(1280,720)):
                with self.subTest(page=page,width=w,height=h):
                    self.open(page,width=w,height=h)
                    body=self.p.locator("body").bounding_box()
                    self.assertEqual((body["width"],body["height"]),(480,320))
                    back=self.p.locator(".back").bounding_box()
                    self.assertGreaterEqual(back["width"],44)
                    self.assertGreaterEqual(back["height"],44)
                    self.assertGreaterEqual(back["x"],0)
                    self.assertLessEqual(back["x"]+back["width"],w)
                    self.assertEqual(self.p.locator(".back").get_attribute("aria-label"),"Back")


if __name__=="__main__":
    unittest.main(verbosity=2)
