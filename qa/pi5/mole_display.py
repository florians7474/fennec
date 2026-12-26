"""Offline Mole UI checks. All data synthetic; no action requests reach a backend."""
import json, os, subprocess, unittest
from pathlib import Path
from playwright.sync_api import sync_playwright
ROOT=Path(os.environ.get('FENNEC_ROOT','.')).resolve()
BASE='https://mole-display.invalid/'

class MoleDisplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html=subprocess.check_output([os.getenv('JINJA_PYTHON','/usr/bin/python3'),'-B','-c','from jinja2 import Environment; import sys; print(Environment(autoescape=True).from_string(open(sys.argv[1]).read()).render(err=None))',str(ROOT/'templates/mole.html')],text=True)
        cls.pw=sync_playwright().start();cls.browser=cls.pw.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'),headless=True,args=['--disable-gpu'])
    @classmethod
    def tearDownClass(cls):cls.browser.close();cls.pw.stop()
    def open(self,scenario):
        ctx=self.browser.new_context(viewport={'width':480,'height':320},offline=True,service_workers='block');self.addCleanup(ctx.close)
        ctx.add_init_script('window.scenario='+json.dumps(scenario)+''';
        window.polls=[]; window.calls=0; window.setInterval=(cb,ms)=>{polls.push(cb);return polls.length;};
        window.fetch=(url)=>{if(url!='/mole/state') return Promise.reject(Error('Blocked fixture')); calls++;
         const s={active:false,activity:'idle',accounts:[],hosts:[],host_count:0,report_warnings:[],crack:{running:false,done:false},relay:{active:false},verdict:{label:'Fixture observation',level:'idle'}};
         const resp=(x,status=200)=>Promise.resolve(new Response(JSON.stringify(x),{status,headers:{'Content-Type':'application/json'}}));
         if(scenario==='error-first')return resp({},503);
         if(scenario==='error-later'){if(calls>1)return Promise.reject(Error('Fixture unavailable'));s.active=true;s.activity='capture';}
         if(scenario==='worker'){s.crack.running=true;s.activity='worker';}
         if(scenario==='unknown'){s.crack.running=null;s.activity='unknown';}
         if(scenario==='unresolved'){s.accounts=[{domain:'TEST',user:'Fixture',cracked:false}];s.crack.done=true;}
         if(scenario==='conflict'){s.active=true;s.relay.active=true;s.activity='conflict';}
         if(scenario==='malformed'){s.active=true;s.hosts='invalid';s.activity='capture';}
         if(scenario==='inconsistent'){s.activity='idle';s.relay.active=true;}
         if(scenario==='relay'){s.activity='relay';s.relay.active=true;}
         if(scenario==='unavailable-report'){s.report_warnings=['Host report unavailable'];s.host_count=null;}
         if(scenario==='late'){return new Promise(resolve=>window.finish=()=>resolve(new Response(JSON.stringify(s))));}
         return resp(s);
        };''')
        unexpected=[]
        def route(r):
            if r.request.url==BASE:r.fulfill(status=200,content_type='text/html',body=self.html)
            elif r.request.url.startswith(BASE+'static/'):r.fulfill(status=200,body='')
            else:unexpected.append(r.request.url);r.abort()
        ctx.route('**/*',route);ctx.route("**/static/kiosk-scroll.css", lambda r: r.fulfill(status=200,content_type="text/css",path=ROOT/"static/kiosk-scroll.css"));ctx.route("**/static/kiosk-scroll.js", lambda r: r.fulfill(status=200,content_type="application/javascript",path=ROOT/"static/kiosk-scroll.js"));p=ctx.new_page();p.goto(BASE);p.wait_for_timeout(100)
        self.addCleanup(lambda:self.assertEqual(unexpected,[]));return p
    def status(self,p):return p.locator('#status').inner_text()
    def test_http_failure_not_idle(self):
        p=self.open('error-first');self.assertEqual(self.status(p),'Unknown');self.assertEqual(p.locator('#m-cap').get_attribute('href'),'/mole/toggle?intent=stop')
    def test_stale_data_marked(self):
        p=self.open('error-later');self.assertEqual(self.status(p),'Capture busy');self.assertEqual(p.locator('#m-cap').get_attribute('href'),'/mole/toggle?intent=stop');p.evaluate('polls[0]()');p.wait_for_timeout(100);self.assertEqual(self.status(p),'Unknown');self.assertIn('not current',p.locator('#helper').inner_text());self.assertEqual(p.locator('#m-cap').get_attribute('href'),'/mole/toggle?intent=stop')
    def test_worker_visible_and_no_new_mode(self):
        p=self.open('worker');self.assertEqual(self.status(p),'Task active');self.assertIsNone(p.locator('#m-rel').get_attribute('href'))
    def test_unknown_worker_not_idle(self):
        p=self.open('unknown');self.assertEqual(self.status(p),'Unknown')
    def test_unavailable_state_exposes_only_explicit_stops(self):
        p=self.open('malformed');self.assertEqual(self.status(p),'Unknown')
        self.assertEqual(p.locator('#m-cap').get_attribute('href'),'/mole/toggle?intent=stop')
        self.assertEqual(p.locator('#m-rel').get_attribute('href'),'/mole/relay?intent=stop')
    def test_conflict_visible_stop_only(self):
        p=self.open('conflict');self.assertEqual(self.status(p),'Conflict');self.assertTrue(p.locator('#m-cap').get_attribute('href').endswith('intent=stop'));self.assertTrue(p.locator('#m-rel').get_attribute('href').endswith('intent=stop'))
    def test_malformed_report_unavailable(self):
        p=self.open('malformed');self.assertEqual(self.status(p),'Unknown')
    def test_inconsistent_report_unavailable(self):
        p=self.open('inconsistent');self.assertEqual(self.status(p),'Unknown')
    def test_no_unjustified_robust_label(self):
        p=self.open('unresolved');self.assertIn('not established',p.locator('#body').inner_text());self.assertNotIn('robust',p.locator('#body').inner_text())
    def test_relay_visible_and_stop_is_explicit(self):
        p=self.open('relay');self.assertEqual(self.status(p),'Relay busy');self.assertEqual(p.locator('#m-rel').get_attribute('href'),'/mole/relay?intent=stop')
    def test_report_unavailable_not_empty_success(self):
        p=self.open('unavailable-report');self.assertIn('Host report unavailable',p.locator('#body').inner_text())
    def test_late_reply_cannot_restore_old_controls(self):
        p=self.open('late');p.evaluate('polls[0]()');p.evaluate('finish()');p.wait_for_timeout(100);self.assertEqual(self.status(p),'Unknown');self.assertEqual(p.locator('#m-cap').get_attribute('href'),'/mole/toggle?intent=stop')

if __name__=='__main__':unittest.main()
