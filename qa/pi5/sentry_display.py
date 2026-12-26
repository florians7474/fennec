"""Offline defensive UI checks. All API responses are synthetic, no live routes."""
import json
import os
import subprocess
import unittest
from pathlib import Path
from playwright.sync_api import sync_playwright
ROOT=Path(os.environ.get("FENNEC_ROOT",".")).resolve()
JINJA=os.environ.get("JINJA_PYTHON","/usr/bin/python3")
BASE="https://sentry-display.invalid"
DEVICE=dict(ip="192.0.2.1",mac="02:00:00:00:00:01",vendor="Fixture",name="Fixture",
            type="device",pi=False,routeur=False,mien=False,inconnu=True)


def render(name,scenario):
    return subprocess.check_output([JINJA,"-B","-c",'''
from pathlib import Path
from jinja2 import StrictUndefined
from jinja2.sandbox import SandboxedEnvironment
import sys,json
page=SandboxedEnvironment(autoescape=True,undefined=StrictUndefined).from_string(
    (Path(sys.argv[1])/"templates"/sys.argv[2]).read_text())
print(page.render(d=json.loads(sys.argv[3]),asset_v=0,cache_token="fixture-token",
                  identity_available=sys.argv[4]!="identity-unavailable"))
''',str(ROOT),name,json.dumps(DEVICE),scenario],text=True)


class SentryDisplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw=sync_playwright().start()
        cls.browser=cls.pw.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"),args=["--disable-gpu"],headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close();cls.pw.stop()

    def open(self,name="vigie.html",scenario="normal",width=480,height=320):
        ctx=self.browser.new_context(viewport={"width":width,"height":height},offline=True,has_touch=True,service_workers="block")
        self.addCleanup(ctx.close)
        config=json.dumps(dict(scenario=scenario,device=DEVICE))
        ctx.add_init_script('window.fixture='+config+''';
        (() => {
          window.calls=[];window.polls=[];
          window.setInterval=(cb,ms)=>{polls.push(cb);return polls.length;};
          const realTimeout=window.setTimeout.bind(window),realClear=window.clearTimeout.bind(window);
          window.setTimeout=(cb,ms,...args)=>{if(ms===30000){window.stopDeadline=cb;return 909090;}return realTimeout(cb,ms,...args);};
          window.clearTimeout=(id)=>{if(id===909090){window.stopDeadline=null;return;}realClear(id);};
          const f=window.fixture;
          const response=(d,s=200)=>Promise.resolve(new Response(JSON.stringify(d),{status:s,headers:{'Content-Type':'application/json'}}));
          window.fetch=(url,options={})=>{
             let u=String(url);calls.push([u,options.method||'GET']);
             if(u==='/vigie/data'){
               if(f.scenario==='scan-invalid')return response({},503);
               return response({available:true,appareils:f.scenario==='empty'?[]:[f.device],cache_token:'fixture-token',metadata_available:true});
             }
             if(u==='/vigie/monitor/data'){
               if(f.scenario==='status-unavailable')return Promise.reject(Error('Fixture unavailable'));
               return response({active:f.scenario==='force-failed'||f.scenario.startsWith('stop-'),force:false});
             }
             if(u.startsWith('/vigie/monitor/stop')){
               if(f.scenario==='stop-success')return response({ok:true,active:false,history_saved:true});
               if(f.scenario==='stop-negative-idle')return response({ok:false,active:false},503);
               if(f.scenario==='stop-waiting')return new Promise(resolve=>window.resolveStop=resolve);
               return response({ok:false,active:null},503);
             }
             if(u.startsWith('/vigie/monitor/force'))return response({ok:false,active:true,force:null},503);
             if(u.startsWith('/vigie/mine/')){
               if(f.scenario==='mark-success')return response({ok:true});
               return Promise.reject(Error('Fixture unavailable'));
             }
             if(u.startsWith('/vigie/rename/'))return response({ok:false,error:'Synthetic failure'},400);
             if(u.startsWith('/vigie/ports/')){
               if(f.scenario==='ports-invalid')return response({},503);
               return response({available:true,ports:[],type:'Unknown',hote:null});
             }
             if(u.startsWith('/vigie/traffic/')){
               if(f.scenario==='traffic-fail-first')return Promise.reject(Error('Fixture unavailable'));
               if(f.scenario==='traffic-fail-later'&&calls.filter(c=>c[0]===u).length>1)return Promise.reject(Error('Fixture unavailable'));
               if(f.scenario==='traffic-invalid')return response({},503);
               if(f.scenario==='past-vpn')return response({available:true,active:false,domains:[],vpn:{type:'Fixture tunnel',endpoint:'<em>Neutral fixture</em>'}});
               return response({available:true,active:false,domains:[{d:'Neutral fixture',t:100}],vpn:null});
             }
             return Promise.reject(Error('No real request'));
          };
          if(f.scenario==='cached-old'||f.scenario==='cached-current'){
            sessionStorage.setItem('vigie_devices',JSON.stringify({token:f.scenario==='cached-old'?'old-token':'fixture-token',
              devices:[{...f.device,name:'Earlier context fixture'}]}));
          }
        })();''')
        html=render(name,scenario)
        unexpected=[]
        def intercept(route):
            r=route.request
            if r.method=="GET" and r.url==BASE+"/":route.fulfill(status=200,content_type="text/html",body=html)
            elif r.method=="GET" and r.url.startswith(BASE+"/static/") and ".js" in r.url:route.fulfill(status=200,content_type="application/javascript",body="")
            elif r.method=="GET" and r.url.startswith(BASE+"/static/") and r.url.endswith(".png"):
                path=ROOT/"static"/r.url.split("/")[-1]
                if path.is_file():route.fulfill(path=path)
                else:route.abort()
            else:unexpected.append((r.method,r.url));route.abort()
        ctx.route("**/*",intercept)
        ctx.route("**/static/kiosk-scroll.css", lambda r: r.fulfill(status=200,content_type="text/css",path=ROOT/"static/kiosk-scroll.css"));ctx.route("**/static/kiosk-scroll.js", lambda r: r.fulfill(status=200,content_type="application/javascript",path=ROOT/"static/kiosk-scroll.js"))
        p=ctx.new_page();p.set_default_timeout(5000);p.goto(BASE+"/");p.wait_for_timeout(120)
        self.addCleanup(lambda:self.assertFalse(unexpected,"unexpected actual network request"))
        self.p=p
        return p

    def test_failed_scan_not_empty(self):
        p=self.open(scenario="scan-invalid")
        self.assertIn("unavailable",p.locator("#bilan").inner_text())
        self.assertNotIn("No device found",p.locator("#list").inner_text())

    def test_valid_empty_remains_empty(self):
        p=self.open(scenario="empty")
        self.assertIn("No device found",p.locator("#list").inner_text())

    def test_failed_ports_not_empty(self):
        p=self.open("vigie_detail.html","ports-invalid")
        self.assertIn("Port scan failed",p.locator("#ports").inner_text())
        self.assertNotIn("No open port found",p.locator("#ports").inner_text())

    def test_unknown_watch_never_starts(self):
        p=self.open(scenario="status-unavailable")
        self.assertIn("Stop",p.locator("#watch").inner_text())
        p.locator("#watch").click();p.wait_for_timeout(100)
        self.assertTrue(p.evaluate("calls.some(c=>c[0]==='/vigie/monitor/stop')"))
        self.assertFalse(p.evaluate("calls.some(c=>c[0]==='/vigie/monitor/start')"))
        self.assertIn("not confirmed",p.locator("#notice").inner_text())

    def test_successful_stop_displays_confirmed_idle(self):
        p=self.open(scenario='stop-success')
        p.wait_for_function("document.getElementById('watch').textContent==='Stop'")
        p.locator('#watch').click()
        p.wait_for_function("document.getElementById('watch').textContent==='Watch'")
        self.assertIn('stop observed',p.locator('#notice').inner_text())
        self.assertTrue(p.locator('#watch').is_enabled())

    def test_failed_stop_with_false_active_is_not_confirmed(self):
        p=self.open(scenario='stop-negative-idle')
        p.wait_for_function("document.getElementById('watch').textContent==='Stop'")
        p.locator('#watch').click()
        p.wait_for_function("document.getElementById('watch').textContent.includes('unknown')")
        self.assertIn('not confirmed',p.locator('#notice').inner_text())
        self.assertFalse(p.evaluate("calls.some(c=>c[0]==='/vigie/monitor/start')"))

    def test_stop_deadline_keeps_stop_available_and_ignores_late_ack(self):
        p=self.open(scenario='stop-waiting')
        p.wait_for_function("document.getElementById('watch').textContent==='Stop'")
        p.locator('#watch').click()
        p.wait_for_function("typeof stopDeadline==='function' && typeof resolveStop==='function'")
        self.assertTrue(p.locator('#watch').is_disabled())
        p.evaluate('stopDeadline()')
        p.wait_for_function("!document.getElementById('watch').disabled && document.getElementById('watch').textContent.includes('unknown')")
        p.evaluate("resolveStop(new Response(JSON.stringify({ok:true,active:false})))")
        p.wait_for_timeout(100)
        self.assertIn('unknown',p.locator('#watch').inner_text())
        self.assertFalse(p.evaluate("calls.some(c=>c[0]==='/vigie/monitor/start')"))

    def test_failed_setting_does_not_claim_success(self):
        p=self.open(scenario="force-failed")
        p.locator("#force").click();p.wait_for_timeout(100)
        self.assertIn("unknown",p.locator("#force").inner_text())
        self.assertTrue(p.locator("#force").is_disabled())

    def test_failed_ownership_does_not_change_display(self):
        p=self.open()
        p.locator(".chip.inc").click();p.wait_for_timeout(100)
        self.assertEqual(p.locator(".chip.inc").count(),1)
        self.assertEqual(p.locator(".chip.moi").count(),0)
        self.assertIn("not confirmed",p.locator("#notice").inner_text())

    def test_acknowledged_local_edit_remains_visible(self):
        p=self.open(scenario="mark-success")
        p.locator(".chip.inc").click();p.wait_for_timeout(100)
        self.assertEqual(p.locator(".chip.moi").count(),1)

    def test_failed_rename_keeps_dialog_open(self):
        p=self.open("vigie_detail.html")
        p.locator(".edit").click();p.locator("#champNom").fill("Synthetic name")
        p.locator(".valider").click();p.wait_for_timeout(100)
        self.assertTrue(p.locator("#modalNom").is_visible())
        self.assertIn("not confirmed",p.locator("#nameNotice").inner_text())
        self.assertEqual(p.locator("#title").inner_text(),"Fixture")

    def test_cache_token_mismatch_discards_old_display(self):
        p=self.open(scenario="cached-old")
        self.assertNotIn("Earlier context fixture",p.locator("#list").inner_text())
        self.assertTrue(p.evaluate("calls.some(c=>c[0]==='/vigie/data')"))

    def test_same_context_cache_preserves_existing_navigation(self):
        p=self.open(scenario="cached-current")
        self.assertIn("Earlier context fixture",p.locator("#list").inner_text())
        self.assertFalse(p.evaluate("calls.some(c=>c[0]==='/vigie/data')"))

    def test_history_failure_not_initial_loading_or_empty(self):
        for scenario in ("traffic-fail-first","traffic-invalid"):
            with self.subTest(scenario=scenario):
                p=self.open("vigie_detail.html",scenario)
                self.assertIn("History unavailable.",p.locator("#traffic").inner_text())
                self.assertNotIn("No history yet",p.locator("#traffic").inner_text())

    def test_later_history_error_removes_unqualified_old_display(self):
        p=self.open("vigie_detail.html","traffic-fail-later")
        self.assertIn("Neutral fixture",p.locator("#traffic").inner_text())
        p.evaluate("polls[0]()");p.wait_for_timeout(100)
        self.assertIn("History unavailable.",p.locator("#traffic").inner_text())
        self.assertNotIn("Neutral fixture",p.locator("#traffic").inner_text())

    def test_vpn_indication_text_only_and_not_current_claim(self):
        p=self.open("vigie_detail.html","past-vpn")
        self.assertEqual(p.locator("#vpn em").count(),0)
        self.assertIn("indication observed",p.locator("#vpn").inner_text())
        self.assertNotIn("All traffic is encrypted",p.locator("#vpn").inner_text())

    def test_no_operational_record_requests_from_unconfirmed_identity(self):
        p=self.open("vigie_detail.html","identity-unavailable")
        self.assertIn("Device identity unavailable",p.locator(".body").inner_text())
        self.assertEqual(p.evaluate("calls"),[])

    def test_passive_views_responsive_and_back_target(self):
        for name in ("vigie.html","vigie_detail.html"):
            for w,h in ((480,320),(640,480),(1280,720)):
                with self.subTest(name=name,w=w,h=h):
                    p=self.open(name,width=w,height=h)
                    body=p.locator("body").bounding_box()
                    self.assertEqual((body["width"],body["height"]),(480,320))
                    back=p.locator(".back").bounding_box()
                    self.assertGreaterEqual(back["width"],44)
                    self.assertGreaterEqual(back["height"],44)


if __name__=="__main__":
    unittest.main(verbosity=2)
