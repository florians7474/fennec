"""Offline desktop Chromium, Pi 5 viewport. Load rendered HTML only.
Network is offline and intercepted. No server, no user data, no app actions."""
import os,sys,unittest,subprocess
from pathlib import Path
from playwright.sync_api import sync_playwright
ROOT=Path(os.environ.get("FENNEC_ROOT",".")).resolve()
JINJA=os.environ.get("JINJA_PYTHON",sys.executable)
def render(mode):
    return subprocess.check_output([JINJA,"-B",str(Path(__file__).with_name("render.py")),str(ROOT),mode],text=True)
BASE="https://fennec.invalid/"
MOCK="""(()=>{
 const polls=[];const schedule=window.setInterval.bind(window);
 window.setInterval=(cb,ms,...a)=>{if(ms>=5000){polls.push(cb);return -polls.length}
 return schedule(cb,ms,...a)};
 window.testMode='idle';window.queries=[];window.waiting=[];window.sources=[];
 window.refreshUI=async m=>{window.testMode=m;for(const cb of polls)cb();await new Promise(r=>setTimeout(r,25))};
 window.fetch=async (url,options={})=>{
   const channel=url.toString().includes('connection')?'connection':'app';
   window.queries.push([channel,options.method||'GET']);
   let mode=window.testMode;
   if(channel==='app'){
     if(!sources.includes(url)) sources.push(url);
     if(window.failedSource===sources.indexOf(url)) throw new Error('one UI provider offline');
   }
   if(options.method==='POST')return new Response('unavailable',{status:503});
   if(mode==='waiting' && channel==='app'){return new Promise(r=>window.waiting.push(r))}
   if(mode==='offline')throw new Error('simulated outage');
   if(mode==='bad')return new Response('broken',{status:503});
   if(mode==='badJSON')return new Response(JSON.stringify({active:true,connected:true}),{status:503});
   if(channel==='connection')return new Response(JSON.stringify({name:'LAB-LOCAL',type:'wifi'}));
   const on=mode==='busy';
   if(String(url)==='/mole/state')return new Response(JSON.stringify({active:on,activity:window.moleMode||(on?'capture':'idle')}));
   return new Response(JSON.stringify({active:on,connected:on}))
 };
 window.sessionStorage.setItem('fennec_booted','1');
})();"""
class Display(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.content=render("local")
        cls.pw=sync_playwright().start()
        cls.browser=cls.pw.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"),args=['--disable-gpu'],headless=True,timeout=20000)
        print("Chromium",cls.browser.version,file=sys.stderr)
    @classmethod
    def tearDownClass(cls):
        cls.browser.close();cls.pw.stop()
    def setUp(self):
        self.errors=[]
        self.unexpected=[]
        self.ctx=self.browser.new_context(viewport={'width':480,'height':320},has_touch=True,offline=True,service_workers='block',accept_downloads=False)
        self.addCleanup(self.ctx.close)
        self.ctx.add_init_script(MOCK)
        def local(route):
            url=route.request.url
            if url==BASE and route.request.method=='GET':
                route.fulfill(status=200,content_type='text/html; charset=utf-8',body=self.content)
            elif url.startswith(BASE+'static/') and url.endswith('.png') and route.request.method=='GET':
                f=(ROOT/url[len(BASE):]).resolve()
                if (ROOT/'static') in f.parents and f.is_file():route.fulfill(path=f,content_type='image/png')
                else:route.abort()
            else:self.unexpected.append(url);route.abort()
        self.ctx.route('**/*',local)
        self.ctx.route("**/static/kiosk-scroll.css", lambda r: r.fulfill(status=200,content_type="text/css",path=ROOT/"static/kiosk-scroll.css"));self.ctx.route("**/static/kiosk-scroll.js", lambda r: r.fulfill(status=200,content_type="application/javascript",path=ROOT/"static/kiosk-scroll.js"))
        self.p=self.ctx.new_page()
        self.p.set_default_timeout(3900)
        self.p.on('pageerror',lambda e:self.errors.append(str(e)))
        self.p.goto(BASE)
        self.p.wait_for_selector('#pager')
    def tearDown(self):
        self.assertFalse(self.unexpected)
        self.assertFalse(self.errors)
    def refresh(self,m):
        self.p.evaluate('m=>refreshUI(m)',m)
    def go(self,side):
        self.p.tap('#nav'+side)
        self.p.wait_for_function('x=>Math.abs(document.querySelector("#pager").scrollLeft-x)<1',arg=480 if side=="Right" else 0)
    def bounds(self,sel):
        rects=self.p.locator(sel).evaluate_all("els=>els.map(e=>{let r=e.getBoundingClientRect();return [r.left,r.right,r.top,r.bottom]})")
        self.assertTrue(rects)
        for l,r,t,b in rects:
            self.assertTrue(-0.5<=l<r<=480.5 and -0.5<=t<b<=320.5,str([l,r,t,b]))
    def test_ui_tile_count(self):
        self.assertEqual(self.p.locator('.app').count(),8)
        self.assertEqual(self.p.locator('#dots .dot').count(),2)
    def test_view_one(self):self.bounds('.page:first-child .app')
    def test_view_two(self):
        self.go("Right");self.bounds('.page:last-child .app')
    def test_page_navigation(self):
        self.go("Right");self.go("Left")
        self.assertTrue(self.p.locator('#navLeft').is_hidden())
    def test_page_restored(self):
        self.go("Right")
        self.p.wait_for_function("sessionStorage.getItem('fennec_home_page')==='1'")
        self.p.reload()
        self.assertEqual(self.p.locator('#pager').evaluate('e=>e.scrollLeft'),480)
    def test_page_clamped(self):
        self.p.evaluate("sessionStorage.setItem('fennec_home_page','300')")
        self.p.reload()
        self.assertEqual(self.p.locator('#pager').evaluate('e=>e.scrollLeft'),480)
    def test_mascots_present(self):
        self.assertTrue(self.p.locator('.app img').evaluate_all('els=>els.length===8 && els.every(e=>e.complete && e.naturalWidth>0)'))
    def test_menu(self):
        self.p.tap('.power');self.bounds('#pwrdlg button:visible')
        self.p.tap('.pwr-cancel')
        self.assertTrue(self.p.locator('#pwrdlg').is_hidden())
    def lock(self):
        self.p.tap('.power');self.p.tap('.pwr-lock')
        self.assertTrue(self.p.locator('#lockscr').is_visible())
    def test_short_press_locked(self):
        self.lock();self.p.tap('#lockhold')
        self.p.wait_for_timeout(120)
        self.assertTrue(self.p.locator('#lockscr').is_visible())
    def test_long_press_unlocks(self):
        self.lock()
        self.p.locator('#lockhold').dispatch_event('pointerdown')
        self.p.wait_for_selector('#lockscr',state='hidden',timeout=2900)
    def test_cancel_stays_locked(self):
        self.lock()
        for event in ('pointerdown','pointercancel'):self.p.locator('#lockhold').dispatch_event(event)
        self.p.wait_for_timeout(1350)
        self.assertTrue(self.p.locator('#lockscr').is_visible())
    def test_mole_badge_all_states(self):
        for state,label,on in [('idle','drop box',False),('capture','capture busy',True),('relay','relay busy',True),('worker','task active',True),('conflict','Conflict',True),('unknown','Unknown',False)]:
            with self.subTest(state=state):
                self.p.evaluate('s=>window.moleMode=s',state);self.refresh('idle')
                self.assertEqual(self.p.locator('#mole-state').inner_text(),label)
                self.assertEqual('on' in self.p.locator('#mole-tile').get_attribute('class').split(),on)
    def test_home_passive(self):
        self.refresh('idle');self.assertTrue(all(m=='GET' for _,m in self.p.evaluate('queries')))
    def test_echo_label_without_peer(self):
        self.refresh('offline')
        self.assertIn('0 mapped',self.p.locator('.app').filter(has_text="Echo").inner_text())
    def test_echo_label_is_stable_when_only_peer_badge_changes(self):
        # A peer's activity flag is not an authoritative count.
        box=self.p.locator('.app').filter(has_text='Echo').locator('.state')
        self.assertEqual(box.inner_text().strip(),'0 mapped')
        self.refresh('busy')
        self.assertEqual(box.inner_text().strip(),'0 mapped')
    def test_empty_view_back_action(self):
        # Render the viewer as inert markup, without scripts or device services.
        ctx=self.browser.new_context(viewport={"width":480,"height":320},offline=True,java_script_enabled=False)
        self.addCleanup(ctx.close)
        ctx.route("**/*",lambda route:route.abort())
        page=ctx.new_page()
        page.set_content(render("empty"))
        self.assertTrue(page.locator('.vide').is_visible())
        self.assertTrue(page.locator('a.back[href="/"]').is_visible())
    def test_badges_can_recover_after_outage(self):
        self.refresh('busy');self.refresh('offline');self.refresh('idle')
        self.assertEqual(self.p.locator('.app.on').count(),0)
        self.assertEqual(self.p.locator('#conn-name').inner_text(),'LAB-LOCAL')
    def test_status_failure_does_not_break_lock(self):
        self.refresh("bad");self.lock()
        self.assertEqual(self.p.locator("#lockhold").count(),1)
    def test_home_refresh_preserves_page(self):
        self.go("Right")
        self.refresh("offline")
        self.assertEqual(self.p.locator('#pager').evaluate('e=>e.scrollLeft'),480)
    def test_menu_returns_to_selected_page(self):
        self.go("Right")
        self.p.tap(".power");self.p.tap(".pwr-cancel")
        self.assertEqual(self.p.locator('#pager').evaluate('e=>e.scrollLeft'),480)
    def test_fault_keeps_navigation_available(self):
        self.refresh('offline');self.go("Right");self.go("Left")
        self.assertEqual(self.p.locator('.app').count(),8)
    def test_fault_clears_old_activity_text(self):
        initial=self.p.locator('.app .state').all_inner_texts()
        self.refresh('busy')
        busy=self.p.locator('.app .state').all_inner_texts()
        changed=[i for i in range(len(busy)) if busy[i]!=initial[i]]
        self.assertTrue(changed)
        self.refresh('offline')
        now=self.p.locator('.app .state').all_inner_texts()
        self.assertEqual([i for i in changed if now[i]==busy[i]],[],"activity text survived a failed refresh")
    def test_fault_invalidates_connection(self):
        self.refresh('idle')
        self.assertTrue(self.p.locator('#conn-badge.ok').count())
        self.refresh('offline')
        self.assertFalse(self.p.locator('#conn-badge.ok').count(),"old connection still appears current")
    def test_json_error_never_means_active(self):
        self.refresh('badJSON')
        self.assertEqual(self.p.locator('.app.on').count(),0,"HTTP 503 interpreted as success")
    def test_recover_after_bad_response(self):
        self.refresh('bad');self.refresh('idle')
        self.assertEqual(self.p.locator('#conn-name').inner_text(),'LAB-LOCAL')
        self.assertEqual(self.p.locator('.app.on').count(),0)
    def isolated_source(self,index):
        self.refresh("idle")
        self.assertEqual(self.p.evaluate("sources.length"),3)
        self.p.evaluate("n=>window.failedSource=n",index)
        self.refresh("busy")
        self.assertEqual(self.p.locator(".app.on").count(),2)
        self.assertEqual(self.p.locator(".app").count(),8)
        self.assertIn("0 mapped",self.p.locator(".app").filter(has_text="Echo").inner_text())
    def test_only_first_badge_unavailable(self):self.isolated_source(0)
    def test_only_second_badge_unavailable(self):self.isolated_source(1)
    def test_only_third_badge_unavailable(self):self.isolated_source(2)
    def keyboard(self,angle=0):
        self.p.set_content('<!doctype html><html data-rot="'+str(angle)+'"><body><input id="note" type="text"><input id="fixed" readonly></body></html>')
        self.p.add_script_tag(content=(ROOT/'static/keyboard.js').read_text(encoding="utf-8"))
    def test_text_keyboard(self):
        self.keyboard()
        self.p.tap("#note")
        for letter in ("f","e","n","⌫"):
            self.p.get_by_text(letter,exact=True).tap()
        self.assertEqual(self.p.input_value("#note"),"fe")
        self.p.get_by_text("Done",exact=True).tap()
        self.assertTrue(self.p.locator("#fk").is_hidden())
    def test_keyboard_read_only(self):
        self.keyboard()
        self.p.tap("#fixed")
        self.assertTrue(self.p.locator("#fk").is_hidden())
    def test_keyboard_landscape(self):
        self.keyboard()
        self.p.tap("#note")
        self.bounds(".fk-key")
    def test_keyboard_right(self):
        self.keyboard(90)
        self.p.tap("#note")
        self.bounds(".fk-key")
    def test_keyboard_left(self):
        self.keyboard(270)
        self.p.tap("#note")
        self.bounds(".fk-key")
    def test_slow_badges_do_not_block_pages(self):
        self.refresh('waiting');self.go('Right')
        self.assertTrue(self.p.locator('#navLeft').is_visible())
    def test_no_accumulation_while_pending(self):
        self.refresh('waiting')
        first=self.p.evaluate('waiting.length')
        self.assertGreater(first,0)
        self.refresh('waiting')
        self.assertEqual(self.p.evaluate('waiting.length'),first,'overlapping polls while replies are pending')
    def test_stale_reply_ignored(self):
        self.refresh('waiting');self.refresh('idle')
        self.p.evaluate('''async()=>{for(const r of waiting)r(new Response(JSON.stringify({active:true,connected:true})));
        await new Promise(k=>setTimeout(k,35))}''')
        self.assertEqual(self.p.locator('.app.on').count(),0,'earlier response superseded newer UI state')
    def test_power_failure_can_be_dismissed(self):
        # Mock fetch above always returns 503 for POST. All navigation is blocked.
        self.p.tap('.power');self.p.tap('.pwr-reboot');self.p.tap('#pwr-confirm')
        self.p.wait_for_timeout(350)
        self.assertTrue(self.p.locator('.pwr-cancel').is_visible() or self.p.locator('#pwrdlg').is_hidden(),
                        'simulated failure left the launcher stuck in progress')
if __name__=="__main__":unittest.main()
