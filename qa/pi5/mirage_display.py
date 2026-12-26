"""Offline defensive display checks. No deployed portal or device actions."""
import subprocess
import re
from types import SimpleNamespace
from test_mirage_safety import isolated
import unittest
from scoutchi_display import DisplayBase, ROOT, JINJA

MOCK="""(() => {
  window.mockModes={};window.mockCalls=[];window.mockPending=[];window.deadlines=new Map();
  const ticks=new Map();let sequence=100000;
  window.setInterval=(fn,ms)=>{if(!ticks.has(ms))ticks.set(ms,[]);ticks.get(ms).push(fn);return 0;};
  window.mockTick=ms=>{for(const fn of ticks.get(ms)||[])fn();};
  const realSet=setTimeout.bind(window),realClear=clearTimeout.bind(window);
  window.setTimeout=(fn,ms,...a)=>{if(ms!==6000)return realSet(fn,ms,...a);const id=++sequence;deadlines.set(id,fn);return id;};
  window.clearTimeout=id=>{if(id>100000)deadlines.delete(id);else realClear(id);};
  window.expireMock=()=>{for(const fn of [...deadlines.values()])fn();};
  window.fetch=async (url,options={})=>{
    const route=String(url);mockCalls.push(route);
    const mode=mockModes[route]||'ok';
    if(mode==='waiting')return new Promise(resolve=>mockPending.push({route,resolve}));
    if(mode==='offline')throw Error('Synthetic unavailable');
    let data;
    if(route==='/mirage/clients')data=[{name:'<i>Demo label</i>',mac:'fixture',ip:'fixture'}];
    else if(route==='/mirage/credentials')data=[{password:'Private fixture',timestamp:null}];
    else if(route==='/mirage/handshake')data={captured:true};
    else throw Error('Unexpected mocked route');
    if(mode==='invalid')data={captured:'yes'};
    if(mode==='empty')data=route==='/mirage/handshake'?{captured:false}:[];
    return new Response(JSON.stringify(data),{status:mode==='error'?503:200});
  };
})();"""

def render(name,profile):
    return subprocess.check_output([JINJA,'-B','-c','''
from pathlib import Path
from jinja2 import StrictUndefined
from jinja2.sandbox import SandboxedEnvironment
import sys
name,profile=sys.argv[2:]
env=SandboxedEnvironment(autoescape=True,undefined=StrictUndefined)
page=env.from_string((Path(sys.argv[1])/"templates"/name).read_text())
print(page.render(key="mirage",info={"name":"Mirage"},active=profile in ("normal","locked","stop-error"),
    uncertain=profile=="uncertain",metadata_unknown=False,err="stop_unconfirmed" if profile=="stop-error" else None,
    networks=[dict(name="Demo",bssid="fixture",security=None,deauthable=None)] if profile=="uncertain" else [],
    cible="Demo",security=None,deauth_active=False,deauth_avail=False,deauth_wpa3=False,
    portal=dict(label="Demo portal",files=1,size="1 KB"),library=[],ok=None,preview_src="/mirage/portal/content/index.html"))
''',str(ROOT),name,profile],text=True)

class MirageDisplay(DisplayBase):
    def open(self,profile="normal",width=480,height=320,name="mirage.html"):
        self.fixture(render(name,profile),MOCK,width,height)
        if profile in ("normal","stop-error") and name=="mirage.html":
            self.p.wait_for_function("document.getElementById('ccount').textContent==='1'")
    def change(self,route,mode,interval=3000):
        self.p.evaluate("([route,mode,interval])=>{mockModes[route]=mode;mockTick(interval)}",[route,mode,interval])
    def test_clients_http_error_not_empty(self):
        self.open()
        self.change('/mirage/clients','error')
        self.p.wait_for_function("document.getElementById('cempty').textContent==='Status unavailable'")
        self.assertEqual(self.p.locator('#ccount').inner_text(),'—')
        self.assertEqual(self.p.locator('#clist .cli').count(),0)
    def test_private_display_cleared_on_read_failure(self):
        self.open()
        self.p.wait_for_function("document.getElementById('pcount').textContent==='1'")
        self.change('/mirage/credentials','offline')
        self.p.wait_for_function("document.getElementById('pempty').textContent==='Status unavailable'")
        self.assertNotIn('Private fixture',self.p.locator('#plist').inner_text())
    def test_invalid_handshake_response_not_true(self):
        self.open()
        self.change('/mirage/handshake','invalid',5000)
        self.p.wait_for_function("document.getElementById('hsstate').textContent==='Status unavailable'")
        self.assertFalse(self.p.locator('#hshint').is_visible())
    def test_overlap_timeout_and_late_response(self):
        self.open()
        self.change('/mirage/clients','waiting')
        self.p.wait_for_function("mockPending.filter(x=>x.route==='/mirage/clients').length===1")
        self.p.evaluate("mockTick(3000);mockTick(3000);expireMock()")
        self.p.wait_for_function("document.getElementById('cempty').textContent==='Status unavailable'")
        self.assertEqual(self.p.evaluate("mockPending.filter(x=>x.route==='/mirage/clients').length"),1)
        self.p.evaluate("mockPending.find(x=>x.route==='/mirage/clients').resolve(new Response(JSON.stringify([])))")
        self.p.wait_for_timeout(80)
        self.assertEqual(self.p.locator('#cempty').inner_text(),'Status unavailable')
    def test_text_rendering_not_markup(self):
        self.open()
        self.assertIn('<i>Demo label</i>',self.p.locator('#clist').inner_text())
        self.assertEqual(self.p.locator('#clist i').count(),0)
    def test_confirmed_empty_distinct_from_unknown(self):
        self.open()
        self.change('/mirage/clients','empty')
        self.p.wait_for_function("document.getElementById('ccount').textContent==='0'")
        self.assertEqual(self.p.locator('#cempty').inner_text(),'No client connected yet.')
    def test_uncertain_state_keeps_stop_not_start(self):
        self.open('uncertain')
        self.assertIn('Activity state unknown',self.p.locator('.notice').inner_text())
        self.assertEqual(self.p.locator('.clone').count(),0)
        self.assertTrue(self.p.locator('.btn.stop').is_visible())
        self.assertEqual(self.p.evaluate('mockCalls.length'),0)
    def test_stop_error_notice(self):
        self.open('stop-error')
        self.assertIn('Stop unconfirmed',self.p.locator('.notice').inner_text())
    def test_portal_edit_locked_preview_remains(self):
        self.open('locked',name='mirage_portal.html')
        self.assertEqual(self.p.locator('form.upload').count(),0)
        self.assertTrue(self.p.get_by_text('Preview',exact=True).is_visible())
    def test_responsive_back_stop_controls(self):
        for w,h in [(480,320),(640,480),(1280,720)]:
            with self.subTest(w=w):
                self.open('normal',w,h)
                self.touch_bounds(['.back','.topbar .stop'],w,h)

    def test_preview_scoped_resources_in_browser(self):
        base="https://preview-test.invalid"
        env=isolated(["mirage_preview_headers"],dict(request=SimpleNamespace(host_url=base+"/"),re=re))
        headers=env["mirage_preview_headers"](SimpleNamespace(headers={}),"/mirage/portal/content/").headers
        ctx=self.browser.new_context(offline=True,service_workers='block')
        self.addCleanup(ctx.close);self.unexpected=[]
        requested=[]
        document='<link rel="stylesheet" href="/mirage/portal/content/sample.css"><link rel="stylesheet" href="/unrelated.css"><p>Neutral preview</p><script>window.untrustedExecuted=true</script>'
        def route_asset(route):
            url=route.request.url;requested.append(url)
            if url==base+'/mirage/portal/content/index.html':
                route.fulfill(status=200,content_type='text/html',headers=headers,body=document)
            elif url==base+'/mirage/portal/content/sample.css':
                route.fulfill(status=200,content_type='text/css',body='p{color:rgb(1,2,3)}')
            else:
                self.unexpected.append(url);route.abort()
        ctx.route('**/*',route_asset)
        ctx.route("**/static/kiosk-scroll.css", lambda r: r.fulfill(status=200,content_type="text/css",path=ROOT/"static/kiosk-scroll.css"));ctx.route("**/static/kiosk-scroll.js", lambda r: r.fulfill(status=200,content_type="application/javascript",path=ROOT/"static/kiosk-scroll.js"))
        page=ctx.new_page();page.goto(base+'/mirage/portal/content/index.html')
        page.wait_for_function("getComputedStyle(document.querySelector('p')).color==='rgb(1, 2, 3)'")
        self.assertIn(base+'/mirage/portal/content/sample.css',requested)
        self.assertNotIn(base+'/unrelated.css',requested)
        self.assertFalse(page.evaluate('window.untrustedExecuted===true'))

if __name__=="__main__":unittest.main(verbosity=2)
