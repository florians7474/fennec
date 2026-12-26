"""Offline display regressions; no live routes, records or device operations."""
import base64
import os
from pathlib import Path
import subprocess
import time
import unittest
from scoutchi_display import DisplayBase, ROOT, JINJA, SCOUT_MOCK

BASE = "https://echo-display.invalid"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGO4//gFAAVPAqtspm6mAAAAAElFTkSuQmCC")
ECHO_MOCK = """(() => {
  window.gpsMode='ok';window.mockCalls=[];window.mockPending=[];window.mockDeadline=new Map();
  let next=100000;const realSet=setTimeout.bind(window),realClear=clearTimeout.bind(window);
  window.setTimeout=(fn,ms,...a)=>{
    if(ms===3000)return 0;
    if(ms!==6000)return realSet(fn,ms,...a);
    const id=++next;mockDeadline.set(id,fn);return id;
  };
  window.clearTimeout=id=>{if(id>100000)mockDeadline.delete(id);else realClear(id);};
  window.expireMock=()=>{for(const fn of [...mockDeadline.values()])fn();};
  window.fetch=async (url,options={})=>{
    mockCalls.push([String(url),options.method||'GET']);
    if(String(url)!=='/gps')throw new Error('No action allowed');
    if(gpsMode==='offline')throw new Error('Synthetic unavailable');
    if(gpsMode==='waiting')return new Promise(resolve=>mockPending.push(resolve));
    const data=gpsMode==='invalid'?{ok:true,fix:'bad',sats:5}:{ok:true,fix:'1',sats:5};
    return new Response(JSON.stringify(data),{status:gpsMode==='error'?503:200});
  };
})()"""


def render(name, profile):
    return subprocess.check_output([JINJA,'-B','-c','''
from pathlib import Path
from jinja2.sandbox import SandboxedEnvironment
import sys,time
name,profile=sys.argv[2:]
page=SandboxedEnvironment(autoescape=True).from_string((Path(sys.argv[1])/'templates'/name).read_text())
print(page.render(points=[dict(name='<i>Demo label</i>',bssid='fixture',lat=0.1,lon=0.1,autorise=True,handshake=False,risk='low',verdict=None)],
sans_position=0,source_available=profile!='unavailable', recorded_start=time.time()-600,available=True,
sessions=[dict(start='2026-01-01 10:00',end='—',duration='—',state='Unconfirmed')]))
''',str(ROOT),name,profile],text=True)


class EchoDisplay(DisplayBase):
    def open(self,w=480,h=320,profile='normal'):
        ctx=self.browser.new_context(viewport={'width':w,'height':h},offline=True,has_touch=True,service_workers='block')
        self.addCleanup(ctx.close);ctx.add_init_script(ECHO_MOCK)
        html=render('map.html',profile);self.unexpected=[]
        def intercept(route):
            req=route.request;u=req.url
            if req.method=='GET' and u==BASE+'/':
                route.fulfill(status=200,content_type='text/html',body=html)
            elif req.method=='GET' and u in (BASE+'/static/leaflet/leaflet.css',BASE+'/static/leaflet/leaflet.js'):
                path=ROOT/u.split(BASE+'/',1)[1]
                route.fulfill(path=path,content_type='text/css' if u.endswith('.css') else 'application/javascript')
            elif req.method=='GET' and ((u.startswith(BASE+'/tiles/') and u.endswith('.png')) or u.startswith(BASE+'/static/leaflet/images/')):
                route.fulfill(status=200,content_type='image/png',body=PNG)
            else:
                self.unexpected.append((req.method,u));route.abort()
        ctx.route('**/*',intercept)
        ctx.route("**/static/kiosk-scroll.css", lambda r: r.fulfill(status=200,content_type="text/css",path=ROOT/"static/kiosk-scroll.css"));ctx.route("**/static/kiosk-scroll.js", lambda r: r.fulfill(status=200,content_type="application/javascript",path=ROOT/"static/kiosk-scroll.js"))
        self.p=ctx.new_page();self.p.set_default_timeout(5000);self.p.goto(BASE+'/')
        self.p.wait_for_function("document.getElementById('gpsbadge').classList.contains('ok')")
        self.p.wait_for_function("map._loaded===true")

    def refresh(self,mode):
        self.p.evaluate("mode=>{gpsMode=mode;pollGps()}",mode)

    def unknown(self):
        self.p.wait_for_function("document.getElementById('gpsbadge').textContent==='GPS: unknown'")
        self.assertFalse(self.p.locator('#gpsbadge').evaluate("e=>e.classList.contains('ok')"))

    def test_failed_gps_clears_previous_fix(self):
        self.open();self.refresh('offline');self.unknown()

    def test_http_error_gps_cannot_restore_green(self):
        self.open();self.refresh('error');self.unknown()

    def test_malformed_gps_is_unknown(self):
        self.open();self.refresh('invalid');self.unknown()

    def test_expired_gps_and_late_reply(self):
        self.open();self.refresh('waiting')
        self.p.wait_for_function('mockPending.length===1')
        self.p.evaluate('pollGps();expireMock()');self.unknown()
        self.assertEqual(self.p.evaluate('mockPending.length'),1)
        self.p.evaluate("mockPending[0](new Response(JSON.stringify({ok:true,fix:'1',sats:5})))")
        self.p.wait_for_timeout(80);self.unknown()

    def test_untrusted_markup_stays_text(self):
        self.open();self.p.evaluate("marqueurs[0].openPopup()")
        self.assertIn('<i>Demo label</i>',self.p.locator('.leaflet-popup-content').inner_text())
        self.assertEqual(self.p.locator('.leaflet-popup-content i').count(),0)
        self.p.evaluate("marqueurs[0].setPopupContent(popupContent(points[0],0,'Request not confirmed.'))")
        self.assertEqual(self.p.locator('.leaflet-popup-content i').count(),0)

    def test_prior_low_assessment_is_not_verified_green(self):
        self.open();self.p.locator('#modebtn').click()
        self.assertEqual(self.p.evaluate("marqueurs[0].options.fillColor"),'#8b949e')
        self.assertIn('unverified',self.p.locator('#leg-risk').inner_text())
        self.assertEqual(self.p.locator('#modebtn').get_attribute('aria-pressed'),'true')

    def test_offline_notice_never_downloads(self):
        self.open();self.p.locator('#savezone').click()
        self.assertIn('downloads are disabled',self.p.locator('#offlineNotice').inner_text())
        self.assertTrue(all(c==['/gps','GET'] for c in self.p.evaluate('mockCalls')))

    def test_unavailable_source_visible(self):
        self.open(profile='unavailable')
        self.assertIn('Observation data unavailable',self.p.locator('.snapshotnote').inner_text())

    def test_touch_controls_spi(self):
        self.open();self.touch_bounds(['.back','.savezone','.modebtn'],480,320)
        mode=self.p.locator('.modebtn').bounding_box()
        attribution=self.p.locator('.leaflet-control-attribution').bounding_box()
        self.assertLessEqual(mode['y']+mode['height'],attribution['y'])

    def test_touch_controls_portrait(self):
        self.open(320,480);self.touch_bounds(['.back','.savezone','.modebtn'],320,480)

    def test_touch_controls_dsi(self):
        self.open(640,480);self.touch_bounds(['.back','.savezone','.modebtn'],640,480)

    def test_touch_controls_desktop(self):
        self.open(1280,720);self.touch_bounds(['.back','.savezone','.modebtn'],1280,720)


class ScoutchiSupplement(DisplayBase):
    def open(self,initial):
        self.fixture(render('scoutchi.html','normal'),SCOUT_MOCK,initial=initial)
        self.p.wait_for_function('mockRequests.length>=1')

    def test_stats_unavailable_do_not_display_numbers(self):
        self.open("mockActive=true;const original=mockState;mockState=a=>({...original(a),stats_available:false});")
        self.p.wait_for_function("document.getElementById('ssub').textContent==='Statistics unavailable.'")
        self.assertEqual(self.p.locator('#c-hs').inner_text(),'—')
        self.assertEqual(self.p.locator('#startbtn').inner_text(),'Stop')

    def test_unknown_activity_state_allows_only_explicit_stop(self):
        self.open("const original=mockState;mockState=a=>({...original(a),active:null});")
        self.p.wait_for_function("document.getElementById('status').textContent==='Unknown'")
        self.assertEqual(self.p.locator('#startbtn').get_attribute('aria-disabled'),'false')
        self.assertEqual(self.p.locator('#startbtn').get_attribute('href'),'/scoutchi/toggle?intent=stop')
        self.assertEqual(self.p.locator('#c-ap').inner_text(),'—')

    def test_stop_error_message_is_visible(self):
        self.open("history.replaceState(null,'','/?err=stop');mockActive=true;")
        self.assertIn('Stop request not confirmed',self.p.locator('#actionNotice').inner_text())

    def test_recorded_duration_only_for_confirmed_activity(self):
        self.open("mockActive=true;")
        self.p.wait_for_function("document.getElementById('sessionAge').textContent.startsWith('Recorded session:')")
        self.touch_bounds(['.back','.historylink'],480,320)
        self.p.evaluate("mockActive=false;poll()")
        self.p.wait_for_function("document.getElementById('sessionAge').textContent==='Session duration: unknown'")

    def test_history_view_is_read_only(self):
        self.fixture(render('scoutchi_history.html','normal'),'')
        self.assertIn('Unconfirmed',self.p.locator('.session').inner_text())
        self.assertEqual(self.p.locator('header a').get_attribute('href'),'/scoutchi')
        self.assertIn('No separate history is stored',self.p.locator('.note').inner_text())
        self.assertEqual(self.p.locator('form').count(),0)


if __name__=='__main__':
    unittest.main(verbosity=2)
