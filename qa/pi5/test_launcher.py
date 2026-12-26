"""Non-regression checks for the Pi 5 shell. Never import or start the application.
Run only against trusted local source. No network, credentials or board required.
"""
import ast, json, os, re, subprocess, sys, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
ROOT=Path(os.environ.get("FENNEC_ROOT",".")).resolve()
def source(path):
    return (ROOT/path).read_text(encoding="utf-8")
tree=ast.parse(source("app.py"))
defs={n.name:n for n in tree.body if isinstance(n,ast.FunctionDef)}
def calls(n):
    return [ast.unparse(c.func) for c in ast.walk(n) if isinstance(c,ast.Call)]
NAMES=["Scoutchi","Echo","Sly","Mirage","Bjorn","Hugin","Sentry","Mole"]
def home(offline=False,skip=False,trouble=None,active=None,vigie_state=False,network_unknown=False):
    """Run the reviewed display function in isolation with inert collaborators.
    Stop for review if a future version introduces unexpected calls or attributes.
    This is a test adapter, not a sandbox for hostile code."""
    fn=ast.parse(ast.unparse(defs["home"])).body[0]
    fn.decorator_list=[]
    allowed={"connection_state","connection.get","session.get","redirect","url_for","raton_engine.activity_observation",
      "vigie_monitor.activity_observation","scoutchi_engine.is_active","set","read_handshakes",
      "os.path.join","os.path.exists","bssids.add","load_wardrive","len","str","getattr","render_template",
      "refresh_crashed","_is_local","c['file'].replace","c['bssid'].upper","b.upper"}
    unknown=set(calls(fn))-allowed
    if unknown or any(isinstance(n,(ast.Import,ast.ImportFrom)) or
          isinstance(n,ast.Attribute) and n.attr.startswith("_") for n in ast.walk(fn)):
        raise RuntimeError("Review isolated adapter against new home() implementation")
    conn=Mock(return_value={"type":None if offline or network_unknown else "ethernet","name":"Unknown" if network_unknown else "Offline" if offline else "Ethernet","available":not network_unknown})
    state={"active_mode":active}
    env=dict(request=SimpleNamespace(remote_addr="127.0.0.1"),session={"wifi_setup_skipped":skip},
        connection_state=conn,app_state=state,_is_local=lambda:True,render_template=lambda page,**kw:dict(page=page,**kw),
        url_for=lambda page:page,redirect=lambda page:{"page":page},refresh_crashed=Mock(return_value=set()),
        read_handshakes=Mock(return_value=[]),load_wardrive=Mock(return_value={}),
        scoutchi_engine=SimpleNamespace(is_active=Mock(return_value=False)),
        raton_engine=SimpleNamespace(activity_observation=Mock(return_value=False),crack_state={}),vigie_monitor=SimpleNamespace(activity_observation=Mock(return_value=vigie_state),monitor_state={}),
        __builtins__={"len":len,"str":str,"set":set,"getattr":getattr,"Exception":Exception,"OSError":OSError,"TimeoutError":TimeoutError})
    if trouble:
        env[trouble].side_effect=TimeoutError("synthetic: optional source unavailable")
    exec(compile(ast.Module(body=[fn],type_ignores=[]),"<isolated-home>","exec"),env)
    return env["home"](),conn.call_count,state
class HomeTests(unittest.TestCase):
    def test_normal_home(self):
        self.assertEqual(home()[0]["page"],"home.html")
    def test_empty_counter(self):
        self.assertEqual(str(home()[0]["echo_count"]),"0")
    def test_offline_entry(self):
        self.assertEqual(home(offline=True)[0]["page"],"setup_wifi")
    def test_unavailable_network_does_not_force_onboarding(self):
        self.assertEqual(home(network_unknown=True)[0]["page"],"home.html")
    def test_offline_skipped(self):
        self.assertEqual(home(offline=True,skip=True)[0]["page"],"home.html")
    def test_one_snapshot_per_render(self):
        self.assertEqual(home()[1],1,"two connection reads during one local render")
    def test_optional_counter_timeout(self):
        self._survives("load_wardrive")
    def test_optional_status_timeout(self):
        self._survives("refresh_crashed")
    def _survives(self,name):
        try: result=home(trouble=name)[0]
        except TimeoutError: self.fail("unhandled synthetic timeout at display boundary: "+name)
        self.assertEqual(result["page"],"home.html")
    def test_stopped_view_does_not_hide_home(self):
        self.assertEqual(home(active="scoutchi")[0]["page"],"home.html")
    def test_display_is_read_only(self):
        self.assertEqual(home(active="scoutchi")[2]["active_mode"],"scoutchi",
                         "reading home changed the shared selection")
    def test_offline_setup_independent_of_status(self):
        self.assertEqual(home(offline=True,trouble="refresh_crashed")[0]["page"],"setup_wifi")
class Independence(unittest.TestCase):
    def test_feature_imports_guarded_before_launcher(self):
        # A failed feature import must not enter the normal launcher. This is
        # fail-closed startup recovery, not proof of lazy/per-app isolation.
        features = {'raton_engine', 'vigie_monitor', 'mole_engine',
                    'scoutchi_engine', 'hugin', 'hugin_msf'}
        all_imports = [n for n in ast.walk(tree) if isinstance(n, ast.Import)
                       and any(a.name in features for a in n.names)]
        guards = [n for n in tree.body if isinstance(n, ast.Try)
                  and any(x in all_imports for x in n.body)]
        self.assertEqual(len(guards), 1)
        guard = guards[0]
        self.assertEqual(set(all_imports), set(guard.body))
        self.assertEqual({a.name for n in all_imports for a in n.names}, features)
        self.assertEqual(len(guard.handlers), 1)
        self.assertEqual(ast.unparse(guard.handlers[0].type), 'Exception')
        self.assertIn('serve', calls(guard.handlers[0]))
        self.assertTrue(any(isinstance(n, ast.Raise) for n in guard.handlers[0].body))
        launcher = next(n for n in tree.body if isinstance(n, ast.Assign)
                        and any(isinstance(t, ast.Name) and t.id == 'app' for t in n.targets))
        self.assertLess(guard.end_lineno, launcher.lineno)
    def test_display_no_direct_cross_stop(self):
        self.assertFalse(set(calls(defs['home']))&{'stop','start','_systemctl'})
    def test_viewer_does_not_directly_start_or_stop_services(self):
        self.assertFalse(set(calls(defs['map_view']))&{'start','stop','_systemctl'})
    def test_viewer_no_direct_engine_access(self):
        ids={n.id for n in ast.walk(defs["map_view"]) if isinstance(n,ast.Name)}
        self.assertNotIn("scoutchi_engine",ids)
    def test_empty_view_no_compulsory_peer_link(self):
        self.assertNotIn('href="/scoutchi"',source("templates/map.html"))
    def test_launcher_service_dependencies(self):
        text=source("system/fennec.service")
        self.assertNotRegex(text,r'(?m)^(?:Requires|BindsTo|PartOf)=.*\.service')
    def test_boot_not_gated_by_feature_config(self):
        self.assertNotRegex(source('system/fennec-firstboot.service'),r'(?m)^ConditionPathExists=.*/pwnagotchi/')
    def test_shared_stop_confined_to_serialized_transitions(self):
        # The owner requires exclusive active operations, with Echo available
        # for passive consultation. The pre-v1.4 zero-stop rule is superseded.
        # Inspect *every* direct caller, including ones without active_mode.
        declaration = next(n for n in tree.body if isinstance(n, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == '_ACTIVITY_TRANSITIONS'
                    for t in n.targets))
        transitions = ast.literal_eval(declaration.value.args[0])
        callers = {n.name for n in defs.values()
                   if n.name != 'stop' and 'stop' in calls(n)}
        self.assertTrue(callers, "expected existing explicit transition callers")
        self.assertLessEqual(callers, transitions,
                             "shared stop outside the serialized transition policy")
        self.assertNotIn('map_view', transitions)
        self.assertFalse(callers & {'home', 'map_view', 'journal'})
        self.assertIn('_activity_transition.acquire', calls(defs['_protect_activity_transition']))
        self.assertIn('_activity_transition.release', calls(defs['_release_activity_transition']))
    def test_freshness_of_counter_is_explicit(self):
        # Conservative review flag. Detect the current snapshot label. A different
        # implementation requires a new behavioral assertion in the browser suite.
        t=source("templates/home.html")
        self.assertFalse("{{ echo_count }} mapped</div>" in t,
                         "snapshot displayed without a freshness indication")
    def test_journal_not_tied_to_engine_variables(self):
        for token in ("active_mode","scoutchi_engine","raton_engine","vigie_monitor"):
            self.assertNotIn(token,source("templates/journal.html"))
    def test_home_offline_skipped_with_no_selection(self):
        d,_,state=home(offline=True,skip=True)
        self.assertEqual((d['active'],state['active_mode']),(None,None))
    def test_route_uniqueness(self):
        routes=[]
        for fn in defs.values():
            for d in fn.decorator_list:
                if isinstance(d,ast.Call) and ast.unparse(d.func)=="app.route" and d.args and isinstance(d.args[0],ast.Constant):
                    methods=next((ast.literal_eval(k.value) for k in d.keywords if k.arg=="methods"),["GET"])
                    routes.extend((d.args[0].value,m) for m in methods)
        self.assertTrue(routes)
        self.assertEqual(len(routes),len(set(routes)))
    def test_unique_view_names(self):
        from collections import Counter
        self.assertEqual([], [k for k,n in Counter(x.name for x in tree.body if isinstance(x,ast.FunctionDef)).items() if n>1])
class Shell(unittest.TestCase):
    def test_profiles(self):
        for name in ['waveshare35c','cuqi35','hdmi','headless']:
            self.assertIn(name,source('system/display-profiles/README.md'))
            self.assertIn(name,source('install.sh'))
    def test_spi_window(self):
        self.assertIn('--window-size=480,320',source("system/xinitrc"))
    def test_ci_checks_each_script_individually(self):
        lines=source(".github/workflows/ci.yml").splitlines()
        bad=[s for s in lines if s.strip().startswith("bash -n ") and len(s.split())>3]
        self.assertFalse(bad,"bash -n checks only the first script in a positional list")
    def test_display_setup_syntax(self):
        for path in ('system/xinitrc','system/display-profiles/hdmi/xinitrc','system/bash_profile_kiosk','system/fennec-firstboot','install.sh'):
            r=subprocess.run(["/bin/bash","--noprofile","--norc","-n",str(ROOT/path)],env={},capture_output=True,timeout=5)
            self.assertEqual(r.returncode,0,path)
    def test_boot_rejects_bad_http_and_timeout(self):
        issues=[]
        for path in ('system/xinitrc','system/display-profiles/hdmi/xinitrc'):
            txt=source(path)
            if not re.search(r'--fail\b|(?:^|\s)-[a-zA-Z]*f[a-zA-Z]*\s',txt):issues.append(path+' HTTP')
            if not re.search(r'--max-time\b|(?:^|\s)-m\s',txt):issues.append(path+' deadline')
        self.assertFalse(issues,"kiosk readiness checks to review: "+', '.join(issues))
    def test_ui_image_paths(self):
        for file in re.findall(r'<img[^>]+src="/(static/[^"]+)"',source("templates/home.html")):
            self.assertTrue((ROOT/file).is_file(),file)
    def test_templates_parse(self):
        from jinja2 import Environment
        for file in (ROOT/"templates").glob("*.html"):
            Environment().parse(file.read_text())
    def test_home_and_map_static_routes(self):
        links=set(re.findall(r'href="(/[^"]*)"',source('templates/home.html')))
        self.assertTrue({'/map','/scoutchi'}<=links)
        self.assertIn('href="/"',source("templates/map.html"))
    def test_visible_names(self):
        self.assertCountEqual(re.findall(r'<div class="name">([^<]+)</div>',source('templates/home.html')),NAMES)
    def test_home_settings_local(self):
        from render import render
        self.assertIn('class="pwr-act pwr-pin"',render(ROOT,"local"))
        self.assertNotIn('class="pwr-act pwr-pin"',render(ROOT,"remote"))
    def test_home_offline_escaped_label(self):
        from render import render
        self.assertIn('&lt;demo&gt;',render(ROOT,"label"))
    def test_temporary_empty_view(self):
        from render import render
        page=render(ROOT,"empty")
        self.assertIn('class="vide"',page)
        self.assertIn('href="/"',page)
    def test_docs_consistent_module_status(self):
        doc=source("README.md").lower()
        self.assertFalse('in progress' in doc and 'all modules are operational' in doc)
if __name__=="__main__":unittest.main()
