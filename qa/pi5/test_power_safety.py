"""Power settings and journal tests. Only isolated functions, synthetic files and mocks."""
import ctypes
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from test_bjorn_hugin_integration import isolate, ROOT
import sys
sys.path.insert(0,str(ROOT))
import power_store


class Storage(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.p=Path(self.tmp.name)/'state.json'
    def test_missing_is_initial(self):self.assertEqual(power_store.read(self.p,{},dict),{})
    def test_json_corruption_is_not_empty(self):
        self.p.write_text('{broken');self.assertRaises(power_store.Unavailable,power_store.read,self.p,{},dict)
    def test_wrong_type_is_not_empty(self):
        self.p.write_text('[]');self.assertRaises(power_store.Unavailable,power_store.read,self.p,{},dict)
    def test_atomic_replacement_keeps_original_on_failure(self):
        self.p.write_text('{"fixture":1}');original=self.p.read_bytes()
        with patch.object(power_store.os,'replace',side_effect=OSError('fixture')):
            self.assertRaises(power_store.Unavailable,power_store.write,self.p,{'fixture':2})
        self.assertEqual(self.p.read_bytes(),original);self.assertEqual(list(self.p.parent.iterdir()),[self.p])
    def test_existing_mode_and_data_preserved(self):
        self.p.write_text('{}');self.p.chmod(0o640);power_store.write(self.p,{'fixture':1});self.assertEqual(self.p.stat().st_mode&0o777,0o640);self.assertEqual(power_store.read(self.p,{},dict),{'fixture':1})
    def test_symlink_not_replaced(self):
        target=self.p.with_name('target');target.write_text('{}');self.p.symlink_to(target);self.assertRaises(power_store.Unavailable,power_store.write,self.p,{'fixture':1});self.assertTrue(self.p.is_symlink())
    def test_journal_bad_rows_are_not_dropped(self):
        for rows in ([None],[{'t':'bad'}],[{'t':float('inf')}],[{'mod':[]}],{'fixture':1}):
            with self.subTest(rows=rows):
                self.p.write_text(json.dumps(rows));self.assertRaises(power_store.Unavailable,power_store.events,self.p)
    def test_journal_empty_valid(self):
        self.p.write_text('[]');self.assertEqual(power_store.events(self.p),[])
    def test_log_and_clear_preserve_existing_cap(self):
        e=isolate('app.py',{'log_event','read_events','clear_events'},dict(power_store=power_store,EVENTS_FILE=self.p,EVENTS_MAX=200,_events_lock=threading.Lock(),time=SimpleNamespace(time=lambda:1)))
        rows=[{'t':i,'mod':'fixture','msg':str(i),'level':'info'} for i in range(200)];power_store.write(self.p,rows)
        self.assertTrue(e['log_event']('fixture','info','new'));saved=power_store.events(self.p);self.assertEqual(len(saved),200);self.assertEqual(saved[0]['msg'],'1');self.assertEqual(saved[-1]['msg'],'new')
        e['clear_events']();self.assertEqual(e['read_events'](),[])
    def test_log_and_clear_refuse_corrupt_existing_data(self):
        self.p.write_text('{broken');original=self.p.read_bytes()
        e=isolate('app.py',{'log_event','read_events','clear_events'},dict(power_store=power_store,EVENTS_FILE=self.p,EVENTS_MAX=200,_events_lock=threading.Lock(),time=time))
        self.assertFalse(e['log_event']('fixture','info','new'));self.assertRaises(power_store.Unavailable,e['clear_events']);self.assertEqual(self.p.read_bytes(),original)
    def test_settings_save_refuses_corrupt_document(self):
        self.p.write_text('{broken');original=self.p.read_bytes();e=isolate('app.py',{'load_settings','save_settings'},dict(power_store=power_store,SETTINGS_FILE=self.p,_settings_lock=threading.RLock()));self.assertRaises(power_store.Unavailable,e['save_settings'],{'rotation':90});self.assertEqual(self.p.read_bytes(),original)
    def test_journal_unavailable_rendered_and_clear_not_confirmed(self):
        e=isolate('app.py',{'journal','journal_clear'},dict(power_store=power_store,refresh_crashed=Mock(),read_events=Mock(side_effect=power_store.Unavailable()),clear_events=Mock(side_effect=power_store.Unavailable()),render_template=lambda p,**kw:kw,jsonify=lambda **kw:kw));view,code=e['journal']();self.assertTrue(view['unavailable']);self.assertEqual(code,503);self.assertEqual(e['journal_clear']()[1],503)


class Settings(unittest.TestCase):
    def env(self,state=None):
        state={} if state is None else state
        e=isolate('app.py',{'_pin_fields','pin_is_set','set_pin','clear_pin','check_pin','_valid_pin','_settings_input','_require_pin','pin_set','pin_clear','unlock','rotate_toggle'},dict(
            power_store=power_store,load_settings=lambda:dict(state),save_settings=lambda s:(state.clear(),state.update(s)),
            _settings_lock=threading.RLock(),_pin_generation='initial',_pin_fails={'n':0,'until':0.0},secrets=secrets,hashlib=hashlib,hmac=hmac,re=re,time=time,
            _is_local=lambda:True,request=SimpleNamespace(endpoint='fixture',method='GET',is_json=True,get_json=lambda **kw:{},form={}),session=Session(),jsonify=lambda **kw:kw,
            render_template=lambda p,**kw:p,redirect=lambda url:'redirect:'+url,url_for=lambda p:p,abort=lambda status:(_ for _ in ()).throw(Rejected(status))))
        return e,state
    def test_rotation_cycle_preserves_other_settings(self):
        e,state=self.env({'rotation':0,'other':'fixture'});self.assertEqual([e['rotate_toggle']()['rotation'] for _ in range(4)],[90,180,270,0]);self.assertEqual(state['other'],'fixture')
    def test_invalid_rotation_refuses_no_write(self):
        e,state=self.env({'rotation':'invalid','other':'fixture'});self.assertEqual(e['rotate_toggle']()[1],503);self.assertEqual(state['rotation'],'invalid')
    def test_rotation_write_failure_not_success(self):
        e,state=self.env();e['save_settings']=Mock(side_effect=power_store.Unavailable());self.assertEqual(e['rotate_toggle']()[1],503)
    def test_pin_roundtrip_and_rotation_independent(self):
        e,s=self.env({'rotation':270});e['set_pin']('123456');self.assertTrue(e['check_pin']('123456'));self.assertNotIn('123456',json.dumps(s));e['clear_pin']();self.assertFalse(e['pin_is_set']());self.assertEqual(s['rotation'],270)
    def test_session_revoked_after_change_and_clear(self):
        e,state=self.env();e['set_pin']('123456');e['_is_local']=lambda:False;e['session'].update(ok=True,pin_generation=e['_pin_generation']);self.assertIsNone(e['_require_pin']());e['set_pin']('654321');self.assertEqual(e['_require_pin'](),'redirect:unlock');e['session'].update(ok=True,pin_generation=e['_pin_generation']);e['clear_pin']();self.assertEqual(e['_require_pin']()[1],403)
    def test_invalid_pin_data_denies_remote_and_preserves_local(self):
        e,state=self.env({'pin_hash':'broken'});e['_is_local']=lambda:False;self.assertEqual(e['_require_pin']()[1],503);e['_is_local']=lambda:True;self.assertIsNone(e['_require_pin']())
    def test_pin_invalid_shapes_rejected(self):
        for data in ([1],{'pin':123456},{'pin':'１２３４５６'},{'pin':'12345'}):
            e,state=self.env();e['request'].get_json=lambda **kw:data;self.assertEqual(e['pin_set']()[1],400);self.assertEqual(state,{})
    def test_pin_write_failure_not_confirmed(self):
        e,state=self.env();e['request'].get_json=lambda **kw:{'pin':'123456'};e['save_settings']=Mock(side_effect=power_store.Unavailable());self.assertEqual(e['pin_set']()[1],503);self.assertEqual(state,{})
    def test_pin_clear_failure_not_confirmed(self):
        e,state=self.env();e['set_pin']('123456');e['save_settings']=Mock(side_effect=power_store.Unavailable());self.assertEqual(e['pin_clear']()[1],503);self.assertTrue(e['pin_is_set']())
    def test_pin_change_still_local_only(self):
        e,state=self.env();e['_is_local']=lambda:False
        for fn in ('pin_set','pin_clear'):
            with self.assertRaises(Rejected):e[fn]()
    def test_unlock_issues_current_generation(self):
        e,state=self.env();e['set_pin']('123456');e['request'].method='POST';e['request'].get_json=lambda **kw:{'pin':'123456'};self.assertEqual(e['unlock'](),{'ok':True});self.assertEqual(e['session']['pin_generation'],e['_pin_generation'])
    def test_unlock_malformed_is_controlled(self):
        e,state=self.env();e['request'].method='POST';e['request'].get_json=lambda **kw:{'pin':123456};self.assertEqual(e['unlock']()[1],400)


class Session(dict):pass
class Rejected(Exception):pass


class Password(unittest.TestCase):
    def route(self,values):
        return isolate('app.py',{'_settings_input','settings_password_change'},dict(request=SimpleNamespace(is_json=True,get_json=lambda **kw:values,form={}),jsonify=lambda **kw:kw,_PASSWD_ERRORS={k:'fixture' for k in ('BAD_CURRENT','TOO_SHORT','SAME','NO_USER','ERROR','INVALID')},subprocess=SimpleNamespace(run=Mock(return_value=SimpleNamespace(returncode=0,stdout='OK')))))
    def test_api_invalid_shapes_never_reach_helper(self):
        for values in ([1],{'new':7,'confirm':7},{'current':'fixture','new':'invalid\nvalue','confirm':'invalid\nvalue'},{'current':'fixture','new':'x'*1025,'confirm':'x'*1025}):
            e=self.route(values);self.assertEqual(e['settings_password_change']()[1],400);e['subprocess'].run.assert_not_called()
    def test_password_route_confirmed_only_on_status_and_token(self):
        e=self.route({'current':'fixture old','new':'fixture new','confirm':'fixture new'});self.assertEqual(e['settings_password_change'](),{'ok':True});e['subprocess'].run.return_value=SimpleNamespace(returncode=1,stdout='OK');self.assertEqual(e['settings_password_change']()[1],400)
    def test_helper_loads_on_python_313_without_removed_module(self):
        # Compare one synthetic verification using the installed system libcrypt.
        e=isolate('system/fennec-passwd',{'verify_current'},dict(ctypes=ctypes,hmac=hmac))
        lib=ctypes.CDLL('libcrypt.so.1');fn=lib.crypt;fn.argtypes=[ctypes.c_char_p,ctypes.c_char_p];fn.restype=ctypes.c_char_p
        neutral=fn(b'fixture only',b'$6$fixture-salt$').decode('ascii');self.assertTrue(e['verify_current']('fixture only',neutral));self.assertFalse(e['verify_current']('other fixture',neutral))
    def test_system_yescrypt_fixture(self):
        e=isolate('system/fennec-passwd',{'verify_current'},dict(ctypes=ctypes,hmac=hmac))
        lib=ctypes.CDLL('libcrypt.so.1');salt=lib.crypt_gensalt
        salt.argtypes=[ctypes.c_char_p,ctypes.c_ulong,ctypes.c_char_p,ctypes.c_int];salt.restype=ctypes.c_char_p
        setting=salt(b'$y$',0,b'fixture-only-test',17);self.assertIsNotNone(setting)
        fn=lib.crypt;fn.argtypes=[ctypes.c_char_p,ctypes.c_char_p];fn.restype=ctypes.c_char_p
        neutral=fn(b'fixture only',setting).decode('ascii');self.assertTrue(e['verify_current']('fixture only',neutral));self.assertFalse(e['verify_current']('other fixture',neutral))
    def helper(self,stdin='fixture old\nfixture new\n',uid=1000,verified=True):
        return isolate('system/fennec-passwd',{'main'},dict(os=SimpleNamespace(environ={'SUDO_USER':'fixture','SUDO_UID':'1000'}),pwd=SimpleNamespace(getpwnam=lambda _:SimpleNamespace(pw_uid=uid)),sys=SimpleNamespace(stdin=io.StringIO(stdin)),MIN_LEN=6,MAX_LEN=1024,shadow_hash=Mock(return_value='fixture-hash'),verify_current=Mock(return_value=verified),subprocess=SimpleNamespace(run=Mock(return_value=SimpleNamespace(returncode=0)))))
    def run_helper(self,e):
        with redirect_stdout(io.StringIO()) as out:status=e['main']()
        return status,out.getvalue().strip()
    def test_helper_rejects_malformed_input_and_uid(self):
        for env in (self.helper(stdin='fixture\nfixture new\nextra\n'),self.helper(uid=0),self.helper(uid=1001)):
            self.assertEqual(self.run_helper(env)[0],1);env['subprocess'].run.assert_not_called()
    def test_helper_wrong_password_refuses_change(self):
        e=self.helper(verified=False);self.assertEqual(self.run_helper(e),(1,'BAD_CURRENT'));e['subprocess'].run.assert_not_called()
    def test_helper_accepts_mocked_own_account_and_never_uses_args_for_secret(self):
        e=self.helper();self.assertEqual(self.run_helper(e),(0,'OK'));self.assertEqual(e['subprocess'].run.call_args.args[0],['/usr/sbin/chpasswd'])


if __name__=='__main__':unittest.main()
