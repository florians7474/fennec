"""Offline defensive display checks. All requests are synthetic, no device/API."""
import subprocess
import unittest
from scoutchi_display import DisplayBase, ROOT, JINJA

MOCK = """(() => {
 window.mockMode='ok';window.mockStop='error';window.mockRequests=[];window.mockPending=[];window.mockDeadlines=new Map();
 window.mockState=()=>({active:true,finished:false,stage_num:1,stage_total:1,stage:'Demo status',tested:1,total:2,speed:0,candidate:'Private fixture',log:[]});
 let next=100000;const realSet=setTimeout.bind(window),realClear=clearTimeout.bind(window);
 window.setInterval=()=>0;
 window.setTimeout=(fn,ms,...a)=>{if(![5000,8000,12000,26000,35000].includes(ms))return realSet(fn,ms,...a);const id=++next;mockDeadlines.set(id,fn);return id;};
 window.clearTimeout=id=>{if(id>100000)mockDeadlines.delete(id);else realClear(id);};
 window.expireMock=()=>{for(const fn of [...mockDeadlines.values()])fn();};
 window.fetch=async (url,options={})=>{
   mockRequests.push(String(url));
   if(String(url)==='/cracking/stop'){
     if(mockStop==='ack'||mockStop==='owner-unknown')return new Response(JSON.stringify({ok:true,owner_idle:mockStop==='ack'}));
     return new Response(JSON.stringify({ok:false}),{status:503});
   }
   if(mockMode==='waiting')return new Promise(resolve=>mockPending.push(resolve));
   if(mockMode==='offline')throw Error('Synthetic unavailable');
   if(String(url).startsWith('/cracking/export/'))return new Response(JSON.stringify({ok:true}),{status:503});
   if(String(url)==='/cracking/wps/state'){
     const d=mockMode==='unknown'?{active:null,status:'found',psk:'Private fixture',log:''}:
       {active:false,status:null,psk:null,log:'Private fixture'};
     return new Response(JSON.stringify(d),{status:mockMode==='error'?503:200});
   }
   if(String(url)!=='/cracking/state')throw Error('Unexpected mocked route');
   let data=mockState();
   if(mockMode==='terminal')data={active:false,finished:true,log:[]};
   if(mockMode==='invalid')data={finished:true,log:[]};
   if(mockMode==='stopped')data={active:false,finished:true,stopped:true,log:[]};
   if(mockMode==='longlog')data={...data,stage_num:3,stage_total:3,stage:'Demo status',log:Array.from({length:24},(_,i)=>({num:i+1,name:'Synthetic status row',result:'skipped'}))};
   if(mockMode==='markup')data={...data,log:[{num:1,name:'<i>Demo label</i>',result:'skipped'}]};
   return new Response(JSON.stringify(data),{status:mockMode==='error'?503:200});
 };
})();"""

def render(name):
    return subprocess.check_output([JINJA,'-B','-c','''
from pathlib import Path
from jinja2.sandbox import SandboxedEnvironment
import sys
ui=SandboxedEnvironment(autoescape=True).from_string((Path(sys.argv[1])/"templates"/sys.argv[2]).read_text())
print(ui.render(captures=[],seen=[],wps_ok=False,c=dict(name='Demo',bssid='fixture'),name='Demo',bssid='fixture',available=True,sessions=[dict(start='2026-01-01',end='—',duration='—',state='Unconfirmed')]))
''',str(ROOT),name],text=True)

class SlyDisplay(DisplayBase):
    def open(self,name='crack_result.html',mode='ok',w=480,h=320):
        self.fixture(render(name),MOCK,w,h,"window.mockMode="+repr(mode)+";")
        if name=='crack_result.html' and mode=='ok':
            self.p.wait_for_function("document.getElementById('sname').textContent==='Demo status'")
    def refresh(self,mode):
        self.p.evaluate("mode=>{mockMode=mode;tick()}",mode)
    def unknown(self):
        self.p.wait_for_function("document.getElementById('status').textContent.startsWith('Status unknown')")
        self.assertEqual(self.p.locator('#sname').inner_text(),'Unknown')
    def test_conflict_page_has_passive_recovery_links(self):
        for w,h in ((480,320),(640,480)):
            self.open(name="sly_conflict.html",w=w,h=h)
            self.assertIn("Activity not confirmed idle",self.p.locator("h1").inner_text())
            self.assertEqual(self.p.locator("nav a").count(),3)
            for link in self.p.locator("nav a").all():
                self.assertGreaterEqual(link.bounding_box()["height"],44)
            self.assertEqual(self.p.locator("form").count(),0)

    def test_shared_scroll_rail_on_related_pages_and_recovery(self):
        for name in ('cracking.html','crack_gpu.html','wps.html','sly_history.html','sly_conflict.html','stop_pending.html'):
            with self.subTest(page=name):
                self.open(name=name,w=480,h=320)
                area=self.p.locator('.kiosk-scroll')
                self.assertEqual(area.count(),1)
                self.p.wait_for_function("getComputedStyle(document.querySelector('.kiosk-scroll'),'::-webkit-scrollbar').width==='10px'")
                self.assertEqual(area.evaluate("e=>getComputedStyle(e).overflowY"),'scroll')
                self.assertGreaterEqual(area.evaluate("e=>e.offsetWidth-e.clientWidth"),10)
                area.evaluate("e=>{let probe=document.createElement('div');probe.style.cssText='height:700px;min-height:700px;flex-shrink:0';e.append(probe);e.scrollTop=e.scrollHeight}")
                self.assertGreater(area.evaluate('e=>e.scrollTop'),0)
                if name=='stop_pending.html':
                    self.assertEqual(self.p.locator('form').count(),0)
                    self.assertEqual(self.p.locator('nav a').count(),2)

    def test_result_scrollbar_visible_and_stop_reachable(self):
        for w,h in ((480,320),(320,480),(640,480),(1280,720)):
            with self.subTest(w=w,h=h):
                self.open(mode="longlog",w=w,h=h)
                self.p.wait_for_function("document.querySelectorAll('#log .jline').length===24")
                body=self.p.locator(".body")
                expected=(320,480) if (w,h)==(320,480) else (480,320)
                frame=self.p.locator("body").bounding_box()
                self.assertEqual((frame["width"],frame["height"]),expected)
                rail=body.bounding_box()
                self.assertAlmostEqual(rail["x"]+rail["width"],expected[0],delta=1)
                self.assertGreaterEqual(body.evaluate("e=>e.offsetWidth-e.clientWidth"),10)
                self.assertEqual(body.evaluate("e=>getComputedStyle(e).overflowY"),"scroll")
                self.assertEqual(body.evaluate("e=>getComputedStyle(e,'::-webkit-scrollbar').width"),"10px")
                self.assertTrue(body.evaluate("e=>e.scrollHeight>e.clientHeight"))
                body.evaluate("e=>e.scrollTop=e.scrollHeight")
                self.assertGreater(body.evaluate("e=>e.scrollTop"),0)
                stop=self.p.locator("#stopbtn")
                self.assertTrue(stop.is_visible())
                bounds=stop.bounding_box()
                self.assertLessEqual(bounds["y"]+bounds["height"],expected[1]+1)
                initial=body.evaluate("e=>e.scrollTop")
                self.refresh("longlog")
                self.p.wait_for_function("poll===null")
                self.assertLessEqual(abs(body.evaluate("e=>e.scrollTop")-initial),1)
    def test_visible_scroll_rail_tracks_and_drags_real_scroll(self):
        for w,h in ((480,320),(1280,720)):
            with self.subTest(w=w,h=h):
                self.open(mode="longlog",w=w,h=h)
                self.p.wait_for_function("document.querySelectorAll('#log .jline').length===24")
                rail=self.p.locator('.fennec-scroll-rail')
                self.p.wait_for_function("Number(document.querySelector('.fennec-scroll-rail').getAttribute('aria-valuemax'))>0")
                self.assertTrue(rail.is_visible())
                self.assertEqual(rail.evaluate("e=>getComputedStyle(e).backgroundColor"),"rgb(33, 38, 45)")
                thumb=rail.locator('.fennec-scroll-thumb')
                self.assertTrue(thumb.is_visible())
                r=rail.bounding_box()
                self.assertAlmostEqual(r["x"]+r["width"],480,delta=1)
                self.assertAlmostEqual(r["y"]+r["height"],320,delta=1)
                a=thumb.bounding_box()
                self.p.mouse.move(a["x"]+a["width"]/2,a["y"]+a["height"]/2)
                self.p.mouse.down()
                self.p.mouse.move(r["x"]+r["width"]/2,r["y"]+r["height"]-2,steps=8)
                self.p.mouse.up()
                self.p.wait_for_function("document.querySelector('.kiosk-scroll').scrollTop > 0")
                area=self.p.locator('.kiosk-scroll')
                self.assertGreater(area.evaluate("e=>e.scrollTop"),0)
                rail.focus()
                self.p.keyboard.press("Home")
                self.p.wait_for_function("document.querySelector('.kiosk-scroll').scrollTop===0")

    def test_unchanged_report_warning_does_not_change_activity_or_stop(self):
        self.open()
        self.p.evaluate("""()=>{mockState=()=>({active:true,finished:false,stage_num:3,stage_total:9,stage:'Synthetic progress',tested:0,total:100,speed:0,candidate:'Fixture',log:[],progress_observation:{state:'unchanged',unchanged_seconds:20}});tick()}""")
        self.p.wait_for_function("document.getElementById('progressnotice').textContent.includes('20 s')")
        self.assertTrue(self.p.locator('#progressnotice').is_visible())
        self.assertEqual(self.p.locator('#tested').inner_text(),'0 keys')
        self.assertEqual(self.p.locator('#status').inner_text(),'Activity observed')
        self.assertTrue(self.p.locator('#stopbtn').is_enabled())
        self.assertFalse(self.p.locator('#final').is_visible())
        self.assertNotIn('/cracking/stop',self.p.evaluate('mockRequests'))
        self.p.evaluate("""()=>{mockState=()=>({active:true,finished:false,stage_num:3,stage_total:9,stage:'Synthetic progress',tested:1,total:100,speed:0,candidate:'Fixture',log:[],progress_observation:{state:'observing',unchanged_seconds:0}});tick()}""")
        self.p.wait_for_function("document.getElementById('tested').textContent==='1 keys'")
        self.assertFalse(self.p.locator('#progressnotice').is_visible())

    def test_unavailable_report_does_not_display_false_zero(self):
        self.open()
        self.p.evaluate("""()=>{mockState=()=>({active:true,finished:false,stage_num:3,stage_total:9,stage:'Synthetic progress',total:100,speed:0,log:[],progress_observation:{state:'unavailable',unchanged_seconds:null}});tick()}""")
        self.p.wait_for_function("document.getElementById('progressnotice').textContent.includes('unavailable')")
        self.assertEqual(self.p.locator('#tested').inner_text(),'—')
        self.assertTrue(self.p.locator('#stopbtn').is_enabled())
        self.refresh('offline');self.unknown()
        self.assertTrue(self.p.locator('#progressnotice').is_hidden())

    def test_response_freshness_does_not_infer_completion(self):
        self.open(mode="longlog")
        self.p.wait_for_function("document.querySelector('#status-age').textContent.startsWith('Last status received:')")
        self.assertFalse(self.p.locator("#final").is_visible())
        self.refresh("offline");self.unknown()
        self.assertEqual(self.p.locator("#status-age").inner_text(),"No current status received.")
        self.assertEqual(self.p.locator(".body").evaluate("e=>getComputedStyle(e).overflowY"),"scroll")

    def test_offline_clears_previous_status(self):
        self.open();self.refresh('offline');self.unknown()
    def test_http_error_is_unknown(self):
        self.open();self.refresh('error');self.unknown()
    def test_invalid_terminal_is_unknown(self):
        self.open();self.refresh('invalid');self.unknown()
        self.assertFalse(self.p.locator('#final').is_visible())
    def test_poll_overlap_and_late_reply(self):
        self.open();self.refresh('waiting')
        self.p.wait_for_function('mockPending.length===1')
        self.p.evaluate('tick();tick();expireMock()');self.unknown()
        self.assertEqual(self.p.evaluate('mockPending.length'),1)
        self.p.evaluate("mockPending[0](new Response(JSON.stringify(mockState())))")
        self.p.wait_for_timeout(80);self.unknown()
    def test_stop_error_recovers_control(self):
        self.open();self.p.locator('#stopbtn').click()
        self.p.wait_for_function("document.getElementById('stopnotice').textContent.includes('Stop unconfirmed')")
        self.assertTrue(self.p.locator('#stopbtn').is_enabled())
        self.assertEqual(self.p.locator('#stopbtn').inner_text(),'Stop')
    def test_stop_confirmation_requires_fresh_idle_status(self):
        self.open();self.p.evaluate("mockStop='ack'")
        self.p.locator('#stopbtn').click()
        self.p.wait_for_function("document.getElementById('stopnotice').textContent.includes('Stop acknowledged') && poll===null")
        self.assertFalse(self.p.locator('#final').is_visible())
        self.assertEqual(self.p.evaluate("mockRequests.filter(x=>x==='/cracking/state').length"),2)
        self.refresh('stopped')
        self.p.wait_for_function("document.getElementById('verdict').textContent==='Test stopped'")
    def test_local_ack_does_not_claim_owner_idle(self):
        self.open();self.p.evaluate("mockStop='owner-unknown'")
        self.p.locator('#stopbtn').click()
        self.p.wait_for_function("document.getElementById('stopnotice').textContent.includes('overall activity state not confirmed')")
        self.assertFalse(self.p.locator('#final').is_visible())
    def test_stop_refresh_replaces_cancelled_pending_read(self):
        self.open();self.refresh('waiting')
        self.p.wait_for_function('mockPending.length===1')
        self.p.evaluate("mockMode='ok';mockStop='ack'")
        self.p.locator('#stopbtn').click()
        self.p.wait_for_function("mockRequests.filter(x=>x==='/cracking/state').length===3 && poll===null")
        self.p.evaluate("mockPending[0](new Response(JSON.stringify({active:false,finished:true,stopped:true,log:[]})))")
        self.p.wait_for_timeout(80)
        self.assertFalse(self.p.locator('#final').is_visible())
        self.assertEqual(self.p.locator('#status').inner_text(),'Activity observed')
    def test_incomplete_terminal_neutral(self):
        self.open();self.refresh('terminal')
        self.p.wait_for_function("document.getElementById('verdict').textContent==='Inconclusive'")
        self.assertIn('neutral',self.p.locator('#verdict').get_attribute('class'))
    def test_stopped_neutral(self):
        self.open();self.refresh('stopped')
        self.p.wait_for_function("document.getElementById('verdict').textContent==='Test stopped'")
    def test_markup_not_interpreted(self):
        self.open();self.refresh('markup')
        self.p.wait_for_function("document.getElementById('log').textContent.includes('<i>Demo label</i>')")
        self.assertEqual(self.p.locator('#log i').count(),0)
    def test_candidate_hidden_until_explicit_reveal(self):
        self.open();self.assertFalse(self.p.locator('#cand').is_visible())
        self.p.locator('#candidate summary').click();self.assertTrue(self.p.locator('#cand').is_visible())
    def test_wps_offline(self):
        self.open('wps.html','offline')
        self.p.wait_for_function("document.getElementById('sttxt').textContent.startsWith('Status unknown')")
    def test_wps_http_error(self):
        self.open('wps.html','error')
        self.p.wait_for_function("document.getElementById('sttxt').textContent.startsWith('Status unknown')")
    def test_wps_unknown_does_not_reveal_data(self):
        self.open('wps.html','unknown')
        self.p.wait_for_function("document.getElementById('sttxt').textContent.startsWith('Status unknown')")
        self.assertFalse(self.p.locator('#secret').is_visible())
    def test_wps_logs_collapsed(self):
        self.open('wps.html')
        self.p.wait_for_function("document.getElementById('sttxt').textContent.startsWith('Inactive')")
        self.assertFalse(self.p.locator('#log').is_visible())
    def test_export_http_error_does_not_show_success(self):
        self.open('crack_gpu.html')
        self.p.wait_for_function("document.getElementById('err').textContent==='Export failed'")
        self.assertFalse(self.p.locator('#result').is_visible())
    def test_history_is_available(self):
        self.open('cracking.html')
        self.assertEqual(self.p.locator('.history').get_attribute('href'),'/cracking/history')
    def test_sizes(self):
        for name,selectors in [('cracking.html',['.back','.history']),('crack_result.html',['.back']),('wps.html',['.back','.stop']),('crack_gpu.html',['.back']),('sly_history.html',['header a'])]:
            for w,h in [(480,320),(640,480),(1280,720)]:
                with self.subTest(page=name,w=w):
                    self.open(name,w=w,h=h);self.touch_bounds(selectors,w,h)
                    if name=='crack_result.html':
                        self.assertGreaterEqual(self.p.locator('#stopbtn').bounding_box()['height'],44)

if __name__=='__main__':unittest.main(verbosity=2)
