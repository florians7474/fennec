"""Offline views of the five defensive integration corrections.
Fixtures only. No external UI, real records, service commands or network.
"""
import subprocess
import unittest
from scoutchi_display import DisplayBase, ROOT, JINJA

MOCK = """(() => {
  const real=window.setTimeout.bind(window);
  window.setTimeout=(fn,ms,...a)=>ms===1500?0:real(fn,ms,...a);
  window.mockCalls=[];
  window.fetch=(url)=>{mockCalls.push(String(url));return Promise.reject(Error('No real request'));};
})();"""

def render(name,profile):
    return subprocess.check_output([JINJA,'-B','-c','''
from pathlib import Path
from jinja2 import StrictUndefined
from jinja2.sandbox import SandboxedEnvironment
import sys
name,profile=sys.argv[2:]
page=SandboxedEnvironment(autoescape=True,undefined=StrictUndefined).from_string((Path(sys.argv[1])/"templates"/name).read_text())
class Rows(list):
    def __init__(self,available):
        super().__init__();self.available=available
class Stats(dict):
    def __init__(self,available,values=()):
        super().__init__(values);self.available=available
if name=="mode.html":
    print(page.render(key="bjorn",info={"name":"Bjorn"},active=profile=="conflict",
      starting=profile=="pending",bjorn_selected=profile in ("pending","failed-selected"),
      bjorn_conflict=profile=="conflict",url_iframe=None,url_ui=None,
      reseau_scan={"type":"fixture","name":"Demo","sous_reseau":None},
      err="Bjorn start not confirmed." if profile=="start-error" else None))
else:
    machines=Rows(profile not in ("missing","mixed"))
    if profile=="missing":stats=Stats(False)
    elif profile=="empty":stats=Stats(True)
    elif profile=="invalid":stats=Stats(True,{"alive":None,"known":0,"open_ports":None,"vulns":None})
    else:stats=Stats(True,{"alive":0,"known":0,"open_ports":0,"vulns":0})
    print(page.render(machines=machines,stats=stats))
''',str(ROOT),name,profile],text=True)

class BjornHuginDisplay(DisplayBase):
    def open(self,profile,name="mode.html"):
        self.fixture(render(name,profile),MOCK)
    def test_pending_label_matches_existing_stop_intent(self):
        self.open("pending")
        self.assertTrue(self.p.locator('.btn.stop').is_visible())
        self.assertEqual(self.p.locator('.btn.stop').inner_text(),'Stop')
        self.assertEqual(self.p.locator('.btn.go').count(),0)
        self.assertTrue(self.p.locator('#bjorn-starting').is_visible())
        self.assertEqual(self.p.locator('.btn.stop').get_attribute('href'),'/toggle/bjorn?intent=stop')
    def test_selected_failed_view_does_not_label_stop_as_start(self):
        self.open("failed-selected")
        self.assertEqual(self.p.locator('.btn.stop').inner_text(),'Stop')
        self.assertEqual(self.p.locator('.btn.go').count(),0)
    def test_inconsistent_selection_keeps_only_explicit_stop(self):
        self.open("conflict")
        self.assertIn('Service state and selection do not match',self.p.locator('.bjorn-notice').inner_text())
        self.assertEqual(self.p.locator('.btn.stop').get_attribute('href'),'/toggle/bjorn?intent=stop')
        self.assertEqual(self.p.locator('.btn.go').count(),0)
    def test_idle_control_unchanged(self):
        self.open("idle")
        self.assertEqual(self.p.locator('.btn.go').inner_text(),'Start')
    def test_failed_start_visible(self):
        self.open("start-error")
        self.assertIn('start not confirmed',self.p.locator('.err').inner_text())
    def test_unavailable_not_empty(self):
        self.open("missing","hugin.html")
        self.assertIn('statistics unavailable',self.p.locator('.bilan').inner_text())
        self.assertIn('device data unavailable',self.p.locator('.list').inner_text())
        self.assertNotIn('No device in',self.p.locator('.list').inner_text())
    def test_confirmed_empty(self):
        self.open("empty","hugin.html")
        self.assertIn('No recorded Bjorn statistics',self.p.locator('.bilan').inner_text())
        self.assertIn("No device in Bjorn's results",self.p.locator('.list').inner_text())
    def test_real_zero_different_from_unknown(self):
        self.open("invalid","hugin.html")
        text=self.p.locator('.bilan').inner_text()
        self.assertIn('0 known',text);self.assertIn('— alive',text);self.assertIn('— vulns',text)
        self.assertNotIn('0 vulns',text)
    def test_confirmed_zero_rendered(self):
        self.open("zero","hugin.html")
        text=self.p.locator('.bilan').inner_text()
        self.assertIn('0 alive',text);self.assertIn('0 known',text);self.assertIn('0 vulns',text)
        self.assertNotIn('unavailable',text)
    def test_independent_source_availability(self):
        self.open("mixed","hugin.html")
        self.assertIn('0 known',self.p.locator('.bilan').inner_text())
        self.assertIn('device data unavailable',self.p.locator('.list').inner_text())

if __name__=="__main__":unittest.main(verbosity=2)
