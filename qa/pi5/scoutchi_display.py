"""Offline rendering of Scoutchi and the existing journal. No live backend/actions."""
import os
from pathlib import Path
import subprocess
import sys
import unittest
from playwright.sync_api import sync_playwright

ROOT = Path(os.environ.get('FENNEC_ROOT', '.')).resolve()
JINJA = os.environ.get('JINJA_PYTHON', sys.executable)
BASE = 'https://fennec-display.invalid'

# All requests are fake. An unresolved promise can deliberately ignore abort to
# verify that a late response is harmless; no real records are used.
SCOUT_MOCK = '''(() => {
 window.mockMode='auto'; window.mockActive=false; window.mockRequests=[];
 window.mockPending=[]; window.mockDeadlines=new Map();
 window.mockState=active=>({active,adapters:[],recent:[],handshakes:0,pmkid:0,aps:0,deauth:0});
 let next=100000;const realSet=setTimeout.bind(window),realClear=clearTimeout.bind(window);
 window.setInterval=()=>0;
 window.setTimeout=(fn,ms,...a)=>{if(ms!==6000)return realSet(fn,ms,...a);const id=++next;mockDeadlines.set(id,fn);return id;};
 window.clearTimeout=id=>{if(id>100000)mockDeadlines.delete(id);else realClear(id);};
 window.expireMock=()=>{for(const fn of [...mockDeadlines.values()])fn();};
 window.fetch=async (url,options={})=>{
   mockRequests.push([String(url),options.method||'GET']);
   if(mockMode==='waiting')return new Promise(resolve=>mockPending.push(resolve));
   if(mockMode==='offline')throw new Error('Synthetic unavailable');
   if(mockMode==='error')return new Response(JSON.stringify(mockState(true)),{status:503});
   if(mockMode==='invalid')return new Response(JSON.stringify({active:'yes'}));
   return new Response(JSON.stringify(mockState(mockActive)));
 };
})();'''
JOURNAL_MOCK = '''(() => {
 window.mockClearMode='error';window.mockConfirm=false;window.mockCalls=[];window.mockWait=[];
 window.confirm=()=>mockConfirm;
 window.fetch=async (url,options={})=>{
   mockCalls.push([String(url),options.method||'GET']);
   if(mockClearMode==='waiting')return new Promise(resolve=>mockWait.push(resolve));
   if(mockClearMode==='error')return new Response(JSON.stringify({ok:true}),{status:503});
   if(mockClearMode==='invalid')return new Response(JSON.stringify({ok:false}));
   return new Response(JSON.stringify({ok:true}));
 };
})();'''


def journal_html():
    return subprocess.check_output([JINJA, '-B', '-c', '''
from pathlib import Path
from jinja2 import StrictUndefined
from jinja2.sandbox import SandboxedEnvironment
import sys
page=SandboxedEnvironment(autoescape=True,undefined=StrictUndefined).from_string((Path(sys.argv[1])/'templates/journal.html').read_text(encoding='utf-8'))
rows=[dict(label='Fennec',level='info',msg='Synthetic information',color='#01f994',time='12:00'),dict(label='Fennec',level='warn',msg='Synthetic warning',color='#f0a35a',time='12:01')]
print(page.render(rows=rows))
''',str(ROOT)],text=True)


class DisplayBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw=sync_playwright().start()
        cls.browser=cls.pw.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'),args=['--disable-gpu'],headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close(); cls.pw.stop()

    def fixture(self, html, mock, width=480, height=320, initial=None):
        ctx=self.browser.new_context(viewport={'width':width,'height':height},offline=True,has_touch=True,service_workers='block')
        self.addCleanup(ctx.close)
        ctx.add_init_script(mock + ('\n'+initial if initial else ''))
        self.unexpected=[]; self.loads=0
        def intercept(route):
            req=route.request; url=req.url
            if req.method=='GET' and url==BASE+'/':
                self.loads+=1;route.fulfill(status=200,content_type='text/html',body=html)
            elif req.method=='GET' and url.startswith(BASE+'/static/') and url.endswith('.png'):
                path=ROOT/'static'/url.split('/')[-1]
                if path.is_file():route.fulfill(path=path)
                else:route.abort()
            else:
                self.unexpected.append((req.method,url));route.abort()
        ctx.route('**/*',intercept)
        ctx.route("**/static/kiosk-scroll.css", lambda r: r.fulfill(status=200,content_type="text/css",path=ROOT/"static/kiosk-scroll.css"));ctx.route("**/static/kiosk-scroll.js", lambda r: r.fulfill(status=200,content_type="application/javascript",path=ROOT/"static/kiosk-scroll.js"))
        page=ctx.new_page();page.set_default_timeout(5000);page.goto(BASE+'/');self.p=page
        return page

    def tearDown(self):
        self.assertFalse(self.unexpected,'Unexpected real navigation/request')

    def touch_bounds(self, selectors, width, height):
        width, height = (min(320,width),min(480,height)) if width < 480 and height > width else (min(480,width),min(320,height))
        self.assertEqual(self.p.locator('body').bounding_box()['width'],width)
        self.assertEqual(self.p.locator('body').bounding_box()['height'],height)
        for selector in selectors:
            with self.subTest(selector=selector):
                box=self.p.locator(selector).bounding_box()
                self.assertGreaterEqual(box['width'],44)
                self.assertGreaterEqual(box['height'],44)
                self.assertGreaterEqual(box['x'],0)
                self.assertGreaterEqual(box['y'],0)
                self.assertLessEqual(box['x']+box['width'],width+0.5)
                self.assertLessEqual(box['y']+box['height'],height+0.5)


class ScoutchiDisplay(DisplayBase):
    def open(self,w=480,h=320,initial=None):
        self.fixture((ROOT/'templates/scoutchi.html').read_text(),SCOUT_MOCK,w,h,initial)
        self.p.wait_for_function('mockRequests.length >= 1')
        if not initial:self.status('Idle')

    def status(self,label):
        self.p.wait_for_function('label=>document.getElementById("status").textContent===label',arg=label)

    def refresh(self,mode='auto',active=False):
        self.p.evaluate('([m,a])=>{mockMode=m;mockActive=a;poll()}',[mode,active])

    def disabled(self):
        control=self.p.locator('#startbtn')
        self.assertEqual(control.get_attribute('aria-disabled'),'true')
        self.assertIsNone(control.get_attribute('href'))
        self.assertEqual(control.get_attribute('tabindex'),'-1')

    def stop_only(self):
        control=self.p.locator('#startbtn')
        self.assertEqual(control.get_attribute('href'),'/scoutchi/toggle?intent=stop')
        self.assertEqual(control.get_attribute('aria-disabled'),'false')
    def unknown(self):
        self.status('Unknown');self.stop_only()
        self.assertEqual(self.p.locator('#c-hs').inner_text(),'—')
        self.assertFalse(self.p.locator('#status').evaluate("e=>e.classList.contains('on')"))

    def test_initial_wait_is_closed(self):
        self.open(initial="mockMode='waiting';")
        self.status('Checking…');self.stop_only()

    def test_network_failure_clears_previous_status(self):
        self.open();self.refresh(active=True);self.status('Active')
        self.refresh('offline');self.unknown()

    def test_http_error_is_not_valid_even_with_json(self):
        self.open();self.refresh('error');self.unknown()

    def test_malformed_state_is_not_valid(self):
        self.open();self.refresh('invalid');self.unknown()

    def test_expired_reply_and_overlapping_polls(self):
        self.open();self.refresh('waiting')
        self.p.wait_for_function('mockPending.length===1')
        self.p.evaluate('poll();poll()')
        self.assertEqual(self.p.evaluate('mockPending.length'),1)
        self.p.evaluate('expireMock()');self.unknown()
        self.refresh();self.status('Idle')
        self.p.evaluate('mockPending[0](new Response(JSON.stringify(mockState(true))))')
        self.p.wait_for_timeout(80);self.status('Idle');self.disabled()

    def test_disabled_control_not_focusable_or_navigable(self):
        self.open();self.disabled()
        self.p.keyboard.press('Tab');self.assertEqual(self.p.locator(':focus').get_attribute('class'),'back')
        self.p.keyboard.press('Tab');self.assertFalse(self.p.locator('#startbtn').evaluate('e=>e===document.activeElement'))
        self.p.locator('#startbtn').dispatch_event('click');self.assertEqual(self.loads,1)
        self.assertTrue(all(method=='GET' for _,method in self.p.evaluate('mockRequests')))

    def test_verified_display_and_neutral_messages(self):
        self.open();self.refresh(active=True);self.status('Active')
        self.assertEqual(self.p.locator('#sstatus').inner_text(),'Activity confirmed.')
        self.assertEqual(self.p.locator('#startbtn').inner_text(),'Stop')
        self.assertEqual(self.p.locator('#startbtn').get_attribute('aria-disabled'),'false')
        self.refresh();self.status('Idle');self.disabled()

    def test_reduced_motion(self):
        self.open();self.p.emulate_media(reduced_motion='reduce');self.refresh(active=True);self.status('Active')
        self.assertEqual(self.p.locator('#scoutchiface').evaluate('e=>getComputedStyle(e).animationName'),'none')

    def test_spi_controls(self):
        self.open();self.touch_bounds(['.back','#startbtn'],480,320)
    def test_dsi_controls(self):
        self.open(640,480);self.touch_bounds(['.back','#startbtn'],640,480)
    def test_desktop_controls(self):
        self.open(1280,720);self.touch_bounds(['.back','#startbtn'],1280,720)


class JournalDisplay(DisplayBase):
    def open(self,w=480,h=320):self.fixture(journal_html(),JOURNAL_MOCK,w,h)

    def test_journal_scroll_rail_visible_and_scrolls(self):
        self.open();area=self.p.locator('.list.kiosk-scroll')
        self.assertEqual(area.evaluate("e=>getComputedStyle(e,'::-webkit-scrollbar').width"),'10px')
        self.assertGreaterEqual(area.evaluate('e=>e.offsetWidth-e.clientWidth'),10)
        area.evaluate("e=>{let row=e.querySelector('.row');for(let i=0;i<24;i++)e.append(row.cloneNode(true));e.scrollTop=e.scrollHeight}")
        self.assertGreater(area.evaluate('e=>e.scrollTop'),0)

    def test_filter_and_accessible_state(self):
        self.open();self.assertEqual(self.p.locator('.row:visible').count(),2)
        self.p.locator('#filterBtn').tap();self.assertEqual(self.p.locator('.row:visible').count(),1)
        self.assertEqual(self.p.locator('#filterBtn').get_attribute('aria-pressed'),'true')
        self.p.locator('#filterBtn').tap();self.assertEqual(self.p.locator('.row:visible').count(),2)

    def test_clear_cancel_never_submits(self):
        self.open();self.p.locator('#clearBtn').tap();self.assertEqual(self.p.evaluate('mockCalls.length'),0)
        self.assertEqual(self.loads,1)

    def test_clear_failure_retains_page(self):
        self.open();self.p.evaluate('mockConfirm=true');self.p.locator('#clearBtn').tap()
        self.p.wait_for_selector('#journalNotice',state='visible')
        self.assertIn('not confirmed',self.p.locator('#journalNotice').inner_text())
        self.assertTrue(self.p.locator('#clearBtn').is_enabled());self.assertEqual(self.loads,1)
        self.assertEqual(self.p.locator('.row').count(),2)
        self.assertEqual(self.p.evaluate('mockCalls'),[['/journal/clear','POST']])

    def test_clear_pending_ignores_second_request(self):
        self.open();self.p.evaluate("mockConfirm=true;mockClearMode='waiting'");self.p.locator('#clearBtn').tap()
        self.assertTrue(self.p.locator('#clearBtn').is_disabled())
        self.p.evaluate('clearLog()');self.assertEqual(self.p.evaluate('mockCalls.length'),1)
        self.p.evaluate('mockWait[0](new Response(JSON.stringify({ok:false})))')
        self.p.wait_for_selector('#journalNotice',state='visible');self.assertTrue(self.p.locator('#clearBtn').is_enabled())

    def test_clear_success_only_mocked_reload(self):
        self.open();self.p.evaluate("mockConfirm=true;mockClearMode='success'");self.p.locator('#clearBtn').tap()
        self.p.wait_for_load_state('load');self.p.wait_for_selector('.list')
        self.assertEqual(self.loads,2)

    def test_spi_controls(self):
        self.open();self.touch_bounds(['.back','#filterBtn','#clearBtn'],480,320)
    def test_dsi_controls(self):
        self.open(640,480);self.touch_bounds(['.back','#filterBtn','#clearBtn'],640,480)
    def test_desktop_controls(self):
        self.open(1280,720);self.touch_bounds(['.back','#filterBtn','#clearBtn'],1280,720)


if __name__=='__main__':unittest.main(verbosity=2)
