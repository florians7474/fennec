"""Offline Power menu and settings UI. No actual commands, live routes or credentials."""
import json
import os
import subprocess
import unittest
from pathlib import Path
from playwright.sync_api import sync_playwright
ROOT=Path(os.environ.get('FENNEC_ROOT','.')).resolve()
BASE='https://power-display.invalid'
PAGES={'/':'home.html','/journal':'journal.html','/settings/password':'settings_password.html','/access':'settings_access.html','/pin':'pin.html','/unlock':'unlock.html'}


def render(name,angle,mode,scenario):
    return subprocess.check_output([os.getenv('JINJA_PYTHON','/usr/bin/python3'),'-B','-c','''
import ast,sys
from pathlib import Path
from jinja2 import StrictUndefined
from jinja2.sandbox import SandboxedEnvironment
root=Path(sys.argv[1]); page=sys.argv[2]; angle=int(sys.argv[3]); mode=sys.argv[4]; scenario=sys.argv[5]
ctx=dict(connection=dict(type=None,name='Offline'),active=None,echo_count='0',crashed=set(),local=mode!='remote',points=[],sans_position=0,rows=[] if scenario=='unavailable' else [dict(time='12:01',label='Fennec',color='#01F994',level='info',msg='Neutral fixture'),dict(time='12:00',label='Fixture',color='#999999',level='warn',msg='Warning fixture')],pin_set=True,unavailable=scenario=='unavailable',user='fixture',host='fixture',port=5000,nets=[dict(iface='eth0',ip='192.0.2.1'),dict(iface='wlan0',ip='192.0.2.2'),dict(iface='other',ip='192.0.2.3')])
html=SandboxedEnvironment(autoescape=True,undefined=StrictUndefined).from_string((root/'templates'/page).read_text()).render(**ctx)
if angle:
 p=ast.parse((root/'app.py').read_text());nodes=[n for n in p.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id in ('_PORTRAIT_BASE','_ROTATION_CSS') for t in n.targets)];e={};exec(compile(ast.Module(nodes,[]),'<css-only>','exec'),e)
 html=html.replace('</head>','<style>'+e['_ROTATION_CSS'][angle]+'</style></head>',1)
 if angle in (90,270):html=html.replace('<html',f'<html data-portrait="1" data-rot="{angle}"',1)
print(html)
''',str(ROOT),name,str(angle),mode,scenario],text=True)


class PowerDisplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw=sync_playwright().start();cls.browser=cls.pw.chromium.launch(executable_path=os.getenv('CHROMIUM_PATH'),headless=True,args=['--disable-gpu']);cls.html={}
    @classmethod
    def tearDownClass(cls):cls.browser.close();cls.pw.stop()
    def open(self,path='/',scenario='success',angle=0,width=480,height=320,mode='local'):
        ctx=self.browser.new_context(viewport={'width':width,'height':height},offline=True,has_touch=True,service_workers='block');self.addCleanup(ctx.close);unexpected=[];nav=[]
        ctx.add_init_script('window.scenario='+json.dumps(scenario)+''';
        window.calls=[];window.sessionStorage.setItem('fennec_booted','1');
        if(scenario==='pending'){
          const timer=window.setTimeout.bind(window);window.setTimeout=(fn,ms,...a)=>timer(fn,([8000,18000,22000].includes(ms)?120:ms),...a);
        }
        window.fetch=(url,options={})=>{const u=String(url);calls.push([u,options.method||'GET']);
          const resp=(x,status=200)=>Promise.resolve(new Response(JSON.stringify(x),{status,headers:{'Content-Type':'application/json'}}));
          const mutation=u.startsWith('/power/')||['/rotate/toggle','/journal/clear','/pin/clear','/pin/set','/unlock','/settings/password/change'].includes(u);
          if(mutation && scenario==='pending')return new Promise((resolve,reject)=>{options.signal.addEventListener('abort',()=>reject(Error('Fixture timeout')),{once:true});});
          if(u.startsWith('/power/'))return scenario==='failure'?resp({},503):Promise.resolve(new Response(null,{status:204}));
          if(u==='/rotate/toggle')return scenario==='failure'?resp({},500):resp({ok:true,rotation:90});
          if(mutation)return scenario==='failure'?resp({ok:false,error:'Synthetic failure'},503):resp({ok:true});
          if(u.includes('connection'))return resp({name:'Fixture',type:'wifi'});
          return resp({active:false,connected:false,activity:'idle'});
        };
        if(scenario==='copy-fail'){Object.defineProperty(navigator,'clipboard',{value:undefined,configurable:true});document.execCommand=()=>false;}
        if(scenario==='copy-success')Object.defineProperty(navigator,'clipboard',{value:{writeText:()=>Promise.resolve()},configurable:true});
        ''')
        def route(r):
            path=r.request.url[len(BASE):]
            if path in PAGES and r.request.method=='GET':
                nav.append(path);k=(path,angle,mode,scenario=='unavailable')
                if k not in self.html:self.html[k]=render(PAGES[path],angle,mode,scenario)
                r.fulfill(status=200,content_type='text/html',body=self.html[k])
            elif path.startswith('/static/') and r.request.method=='GET':
                f=ROOT/'static'/path.split('/')[-1];r.fulfill(path=f) if f.is_file() else r.fulfill(status=200,body='')
            else:unexpected.append(path);r.abort()
        ctx.route('**/*',route);ctx.route("**/static/kiosk-scroll.css", lambda r: r.fulfill(status=200,content_type="text/css",path=ROOT/"static/kiosk-scroll.css"));ctx.route("**/static/kiosk-scroll.js", lambda r: r.fulfill(status=200,content_type="application/javascript",path=ROOT/"static/kiosk-scroll.js"));p=ctx.new_page();p.set_default_timeout(2500);p.goto(BASE+path);p.wait_for_timeout(60);self.addCleanup(lambda:self.assertEqual(unexpected,[]));return p,nav,ctx
    def posts(self,p):return p.evaluate('calls.filter(x=>x[1]==="POST")')
    def test_power_needs_second_explicit_confirmation(self):
        p,n,c=self.open();p.locator('.power').click();p.locator('.pwr-reboot:visible').click();self.assertEqual(self.posts(p),[]);self.assertTrue(p.locator('#pwr-confirm').is_visible());p.locator('.pwr-cancel').click();self.assertEqual(self.posts(p),[])
    def test_power_single_post_after_confirmation(self):
        for selector,action in (('.pwr-reboot:visible','reboot'),('.pwr-off:visible','poweroff')):
            with self.subTest(action=action):
                p,n,c=self.open();p.locator('.power').click();p.locator(selector).click();p.locator('#pwr-confirm').click();p.wait_for_timeout(80);self.assertEqual(self.posts(p),[['/power/'+action,'POST']]);self.assertTrue(p.locator('#pwr-confirm').is_disabled());self.assertIn('requested',p.locator('.pwr-title').inner_text())
    def test_power_error_dismissible(self):
        p,n,c=self.open(scenario='failure');p.locator('.power').click();p.locator('.pwr-reboot:visible').click();p.locator('#pwr-confirm').click();p.wait_for_timeout(80);self.assertIn('unconfirmed',p.locator('.pwr-title').inner_text());self.assertTrue(p.locator('.pwr-cancel').is_enabled())
    def test_power_timeout_not_confirmed(self):
        p,n,c=self.open(scenario='pending');p.locator('.power').click();p.locator('.pwr-reboot:visible').click();p.locator('#pwr-confirm').click();p.wait_for_timeout(250);self.assertIn('unconfirmed',p.locator('.pwr-title').inner_text())
    def test_rotate_success_reload(self):
        p,n,c=self.open();p.locator('.power').click();p.locator('.pwr-rotate').click();p.wait_for_timeout(120);self.assertGreater(len(n),1)
    def test_rotation_rejection_and_timeout_stay_visible(self):
        for scenario in ['failure','pending']:
            p,n,c=self.open(scenario=scenario);p.locator('.power').click();p.locator('.pwr-rotate').click();p.wait_for_timeout(250);self.assertEqual(len(n),1);self.assertIn('not confirmed',p.locator('.pwr-title').inner_text());self.assertTrue(p.locator('.pwr-rotate').is_enabled())
    def test_access_copy_real_acknowledgement(self):
        for scenario,label in [('copy-fail','Not copied'),('copy-success','Copied')]:
            p,n,c=self.open('/access',scenario=scenario);button=p.get_by_role('button',name='Copy').first;button.click();self.assertEqual(p.get_by_role('button').first.inner_text(),label)
    def test_pin_clear_explicit_and_unconfirmed(self):
        p,n,c=self.open('/pin','failure');p.locator('#removePin').click();self.assertEqual(self.posts(p),[]);p.locator('#removePin').click();p.wait_for_timeout(100);self.assertEqual(n[-1],'/pin');self.assertIn('not confirmed',p.locator('#msg').inner_text());self.assertTrue(p.locator('#removePin').is_enabled())
    def test_pin_clear_success(self):
        p,n,c=self.open('/pin');p.locator('#removePin').click();p.locator('#removePin').click();p.wait_for_timeout(120);self.assertEqual(n[-1],'/')
    def test_pin_set_rejection_timeout(self):
        for scenario in ['failure','pending']:
            p,n,c=self.open('/pin',scenario);p.evaluate("pin='123456';submit()");p.wait_for_timeout(250);self.assertIn('not confirmed',p.locator('#msg').inner_text());self.assertTrue(p.locator('.pad button').first.is_enabled())
    def test_pin_set_timeout_not_redirect(self):
        p,n,c=self.open('/pin','pending');p.evaluate('pin="123456";submit()');p.wait_for_timeout(200);self.assertEqual(n[-1],'/pin')
    def test_pin_remote_restricted_and_unavailable(self):
        p,n,c=self.open('/pin',mode='remote');self.assertEqual(p.locator('#removePin').count(),0);p,n,c=self.open('/pin',scenario='unavailable');self.assertIn('unavailable',p.locator('.title').inner_text());self.assertEqual(p.locator('.pad').count(),0)
    def test_unlock_timeout(self):
        p,n,c=self.open('/unlock','pending');p.evaluate("pin='123456';submit()");p.wait_for_timeout(250);self.assertIn('not confirmed',p.locator('#err').inner_text());self.assertEqual(n[-1],'/unlock')
    def test_password_success_failure_timeout(self):
        for scenario in ['success','failure','pending']:
            p,n,c=self.open('/settings/password',scenario);p.locator('#current').fill('fixture old');p.locator('#new').fill('fixture new');p.locator('#confirm').fill('fixture new');p.locator('#save').click();p.wait_for_timeout(250);self.assertTrue(p.locator('#save').is_enabled());self.assertTrue(p.locator('#ok' if scenario=='success' else '#err').is_visible())
    def test_journal_unavailable_is_distinct_from_empty(self):
        p,n,c=self.open('/journal','unavailable');self.assertIn('Journal unavailable',p.locator('.empty').inner_text());self.assertEqual(p.locator('#clearBtn').count(),0)
    def test_journal_filter_and_clear_failure(self):
        p,n,c=self.open('/journal','failure');p.locator('#filterBtn').click();self.assertEqual(p.locator('.row:visible').count(),1);p.on('dialog',lambda dialog:dialog.accept());p.locator('#clearBtn').click();p.wait_for_timeout(100);self.assertTrue(p.locator('#journalNotice').is_visible());self.assertEqual(n[-1],'/journal')
    def test_480x320_controls_all_orientations(self):
        for angle in [0,90,180,270]:
            for path,sel in [('/','#pwrdlg button:visible'),('/pin','.pad button:not(.blank),.link,.back'),('/unlock','.pad button:not(.blank)'),('/access','.back'),('/settings/password','.back,.key')]:
                with self.subTest(angle=angle,path=path):
                    p,n,c=self.open(path,angle=angle)
                    if path=='/':p.locator('.power').click()
                    boxes=p.locator(sel).evaluate_all('els=>els.map(e=>{let r=e.getBoundingClientRect();return [r.left,r.top,r.right,r.bottom,r.width,r.height]})')
                    self.assertTrue(boxes)
                    for l,t,r,b,w,h in boxes:self.assertTrue(l>=-1 and t>=-1 and r<=481 and b<=321 and min(w,h)>=43, (path,angle,l,t,r,b,w,h))
                    c.close()
    def test_access_scroll_inside_rotated_body(self):
        for angle in (0,90,180,270):
            p,n,c=self.open('/access',angle=angle);data=p.locator('.barbody').evaluate('e=>{e.scrollTop=e.scrollHeight;return [e.scrollTop,e.scrollHeight,e.clientHeight]}');self.assertGreater(data[0],0);self.assertGreater(data[1],data[2]);c.close()
    def test_larger_viewports_keep_primary_controls_reachable(self):
        for w,h in [(640,480),(1280,720)]:
            for path in ['/','/pin','/unlock','/access','/settings/password','/journal']:
                p,n,c=self.open(path,width=w,height=h)
                if path=='/':p.locator('.power').click()
                self.assertTrue(p.locator('#pwrdlg' if path=='/' else 'body').is_visible());c.close()


if __name__=='__main__':unittest.main()
