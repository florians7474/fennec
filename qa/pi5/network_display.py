"""Offline station UI, with all navigation and mutations intercepted."""
import os
import subprocess
import unittest
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from playwright.sync_api import sync_playwright

ROOT=Path(os.environ.get("FENNEC_ROOT",".")).resolve()
BASE="https://network-display.invalid"
PAGES={"/connection":"connection.html","/setup/wifi":"setup_wifi.html","/setup/done":"setup_done.html"}


def render(page,angle,scenario):
    return subprocess.check_output([os.getenv("JINJA_PYTHON","/usr/bin/python3"),"-B","-c","""
import ast,sys
from pathlib import Path
from jinja2 import Environment
p=Path(sys.argv[1]);name=sys.argv[2];angle=int(sys.argv[3]);scenario=sys.argv[4]
A="02:00:00:00:00:01";B="02:00:00:00:00:02"
nets=[dict(name="Fixture one",bssid=A,connectable=True,connected=True),
      dict(name="Fixture two",bssid=B,connectable=True,connected=False),
      dict(name="M"*32,bssid="02:00:00:00:00:03",connectable=False,connected=False)]
conn=dict(type="wifi",name="Fixture one",available=True);current=nets[0];ip="192.0.2.3";err=None
station=dict(available=True,ssid="Fixture one",bssid=A)
if scenario=="notlisted":
 nets=[];current=dict(name="Other fixture",bssid=B)
if scenario=="offline":
 conn=dict(type=None,name="Offline",available=True);current=None;ip=None;station=dict(available=True,ssid=None,bssid=None)
if scenario=="unknown":
 conn=dict(type=None,name="Unknown",available=False);current=None;ip=None;station=dict(available=False,ssid=None,bssid=None)
if scenario=="long":
 nets.extend(dict(name="Fixture "+str(i),bssid=f"02:00:00:00:01:{i:02X}",connectable=True,connected=False) for i in range(20))
if name=="setup_wifi.html":
 nets=[dict(ssid="Fixture one",bssid=A,signal=80,secure=True),dict(ssid="Fixture two",bssid=B,signal=60,secure=False),dict(ssid="Local d'essai",bssid="02:00:00:00:00:03",signal=45,secure=True)]
 if scenario in ("empty","unknown"):nets=[]
ctx=dict(networks=nets,conn=conn,current=current,ip=ip,err=err,asset_v=0,station=station,available=scenario!="unknown",profiles_available=True,scan_available=scenario!="unknown",scan_deferred=False,pending_recovery=scenario=="pending",allowed_token="a"*64,user="fixture-user")
html=Environment(autoescape=True).from_string((p/"templates"/name).read_text()).render(**ctx)
if angle:
 t=ast.parse((p/"app.py").read_text());nodes=[n for n in t.body if isinstance(n,ast.Assign) and any(isinstance(v,ast.Name) and v.id in ("_PORTRAIT_BASE","_ROTATION_CSS") for v in n.targets)];e={};exec(compile(ast.Module(nodes,[]),"<css-only>","exec"),e)
 html=html.replace("</head>","<style>"+e["_ROTATION_CSS"][angle]+"</style></head>",1)
 if angle in (90,270):html=html.replace("<html",f'<html data-portrait="1" data-rot="{angle}"',1)
print(html)
""",str(ROOT),page,str(angle),scenario],text=True)


class NetworkDisplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw=sync_playwright().start()
        cls.browser=cls.pw.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"),headless=True,args=["--disable-gpu"])
        cls.html={}

    @classmethod
    def tearDownClass(cls):
        cls.browser.close();cls.pw.stop()

    def open(self,path="/connection",scenario="normal",angle=0,width=480,height=320):
        ctx=self.browser.new_context(viewport={"width":width,"height":height},offline=True,has_touch=True,service_workers="block")
        self.addCleanup(ctx.close)
        requests=[];unexpected=[];errors=[]
        self.addCleanup(lambda:self.assertEqual(unexpected,[]))
        self.addCleanup(lambda:self.assertEqual(errors,[]))
        def route(r):
            u=urlparse(r.request.url);method=r.request.method
            if u.netloc!="network-display.invalid":
                unexpected.append("external");r.abort();return
            if u.path in PAGES and method=="GET":
                requests.append([method,u.path])
                k=(u.path,angle,scenario)
                if k not in self.html:self.html[k]=render(PAGES[u.path],angle,scenario)
                r.fulfill(status=200,content_type="text/html",body=self.html[k])
            elif method=="POST" and (u.path.startswith("/connection/to/") or u.path in ("/connection/stop","/connection/recover","/setup/wifi/connect")):
                fields=parse_qs(r.request.post_data or "",keep_blank_values=True)
                # Retain form field names only, never input contents.
                requests.append([method,u.path,sorted(fields)])
                destination="/setup/done" if u.path=="/setup/wifi/connect" else "/connection"
                r.fulfill(status=200,content_type="text/html",body=render(PAGES[destination],angle,scenario))
            else:
                unexpected.append([method,u.path]);r.abort()
        ctx.route("**/*",route);ctx.route("**/static/kiosk-scroll.css", lambda r: r.fulfill(status=200,content_type="text/css",path=ROOT/"static/kiosk-scroll.css"));ctx.route("**/static/kiosk-scroll.js", lambda r: r.fulfill(status=200,content_type="application/javascript",path=ROOT/"static/kiosk-scroll.js"));p=ctx.new_page()
        p.on("pageerror",lambda e:errors.append(str(e)))
        p.set_default_timeout(3500);p.goto(BASE+path)
        return p,requests

    def test_pending_recovery_is_explicit_stop_only_post(self):
        p,n=self.open(scenario="pending")
        button=p.get_by_role("button",name="Confirm stop",exact=True)
        self.assertTrue(button.is_visible())
        bounds=button.bounding_box()
        self.assertGreaterEqual(min(bounds["width"],bounds["height"]),39)
        self.assertEqual(len(n),1)
        button.click()
        self.assertEqual(n[-1],["POST","/connection/recover",["allowed_token"]])
        self.assertFalse(any(x[1].startswith("/connection/to/") for x in n))
        p,n=self.open()
        self.assertEqual(p.get_by_role("button",name="Confirm stop",exact=True).count(),0)

    def test_connect_confirmation_and_cancel(self):
        p,n=self.open()
        p.locator(".line .go").click()
        self.assertTrue(p.locator("#confirm").is_visible());self.assertEqual(len(n),1)
        p.locator("#cancelChange").click();self.assertEqual(len(n),1)
        p.locator(".line .go").click();p.locator("#confirmChange").click()
        self.assertEqual(n[-1][0],"POST");self.assertEqual(n[-1][2],["allowed_token"])

    def test_disconnect_nonlisted_still_available(self):
        p,n=self.open(scenario="notlisted");self.assertIn("Other fixture",p.locator(".connstate").inner_text())
        p.locator(".current-action .stop").click()
        self.assertEqual(len(n),1)
        p.locator("#confirmChange").click()
        self.assertEqual(n[-1],["POST","/connection/stop",["allowed_token"]])

    def test_unknown_not_offline(self):
        p,n=self.open(scenario="unknown")
        self.assertIn("unavailable",p.locator(".connstate").inner_text())
        self.assertTrue(p.locator(".current-action .stop").is_visible())

    def test_first_run_quoted_name_and_exact_selection(self):
        p,n=self.open("/setup/wifi")
        p.get_by_role("button",name="Local d'essai",exact=False).click()
        self.assertEqual(p.locator("#pssid").inner_text(),"Local d'essai")
        self.assertEqual(p.locator("#pw").get_attribute("type"),"password")
        p.get_by_text("?123",exact=True).click()
        p.get_by_text("=",exact=True).click()
        p.get_by_text("More",exact=True).click()
        self.assertTrue(p.get_by_text("|",exact=True).is_visible())
        p.locator("#cancelSetup").click();self.assertEqual(len(n),1)

    def test_secure_setup_and_visibility(self):
        p,n=self.open("/setup/wifi")
        p.get_by_role("button",name="Fixture one",exact=False).click()
        p.locator(".eye").click()
        self.assertEqual(p.locator("#pw").get_attribute("type"),"text")
        p.get_by_text("q",exact=True).click()
        p.locator("#connectSetup").click()
        self.assertEqual(n[-1],["POST","/setup/wifi/connect",["allowed_token","bssid","key","ssid"]])

    def test_open_setup_requires_explicit_confirmation(self):
        p,n=self.open("/setup/wifi")
        p.get_by_role("button",name="Fixture two",exact=False).click()
        self.assertEqual(len(n),1)
        self.assertTrue(p.locator("#pw").is_disabled())
        p.locator("#connectSetup").click()
        self.assertEqual(n[-1][0],"POST")

    def test_ready_screen_not_false_success(self):
        p,n=self.open("/setup/done",scenario="offline")
        self.assertIn("not confirmed",p.locator(".title").inner_text())
        p,n=self.open("/setup/done")
        self.assertIn("fixture-user@",p.locator(".cards").inner_text())

    def test_unavailable_scan_not_empty_results(self):
        p,n=self.open("/setup/wifi",scenario="unknown")
        self.assertIn("scan unavailable",p.locator("body").inner_text())

    def test_touch_and_rotations(self):
        for a in (0,90,180,270):
            with self.subTest(angle=a):
                p,n=self.open(angle=a)
                self.assertEqual(p.locator(".title").evaluate("e=>getComputedStyle(e).visibility"),"visible")
                for sel in (".back",".line .go",".current-action .stop"):
                    b=p.locator(sel).first.bounding_box()
                    self.assertGreaterEqual(min(b["width"],b["height"]),39)
                p.locator(".current-action .stop").click()
                p.locator("#cancelChange").click()
                p,n=self.open("/setup/wifi",angle=a)
                p.locator(".net").first.click()
                p.locator("#connectSetup").click() # empty secure field cannot submit
                self.assertEqual(len(n),1)
                p.get_by_text("q",exact=True).click()
                p.locator("#connectSetup").click()
                self.assertEqual(n[-1][0],"POST")

    def test_other_viewports_and_scroll(self):
        for w,h in ((640,480),(1280,720)):
            p,n=self.open(width=w,height=h,scenario="long")
            p.locator(".list").evaluate("e=>e.scrollTop=e.scrollHeight")
            self.assertTrue(p.locator(".list").evaluate("e=>e.scrollTop>0"))
            p.locator(".current-action .stop").click()
            p.locator("#cancelChange").click()
            self.assertEqual(len(n),1)


if __name__=="__main__":
    unittest.main()
