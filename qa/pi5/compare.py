"""Compare a run JSON with its group baseline. Do not mask failures."""
import json,sys
from pathlib import Path
if len(sys.argv)!=2:raise SystemExit("usage: python3 compare.py NEW.json")
now=json.loads(Path(sys.argv[1]).read_text())
group=now['group']
if group not in ('core','display','all'):raise SystemExit("unknown group")
keys=['core','display'] if group=='all' else [group]
base=Path(__file__).parent/'baseline'
old=[row for key in keys for row in json.loads((base/(key+'.json')).read_text())['results']]
a={r['id']:r['status'] for r in old}
b={r['id']:r['status'] for r in now['results']}
if len(a)!=len(old) or len(b)!=len(now['results']) or now['tests_run']!=len(b):
    raise SystemExit("Unexpected or duplicate results. Inspect raw output.")
changes={'removed':sorted(a.keys()-b.keys()), 'added':sorted(b.keys()-a.keys()),
 'fixed':sorted(k for k in a.keys()&b.keys() if a[k]!='PASS' and b[k]=='PASS'),
 'regressed':sorted(k for k in a.keys()&b.keys() if a[k]=='PASS' and b[k]!='PASS'),
 'open':sorted(k for k,v in b.items() if v!='PASS')}
# The two historical source heuristics have scoped, explicit successors.
# Report these as test migrations, never fixed original assertions or
# silently removed historical checks.
replacement = {
    'test_launcher.Independence.test_optional_imports_isolated':
    'test_launcher.Independence.test_feature_imports_guarded_before_launcher',
    'test_launcher.Independence.test_no_shared_stop_in_other_handlers':
    'test_launcher.Independence.test_shared_stop_confined_to_serialized_transitions'
}
changes['superseded'] = []
for previous, current in replacement.items():
    if previous in changes['removed'] and current in changes['added']:
        changes['removed'].remove(previous)
        changes['superseded'].append({'previous': previous, 'current': current,
                                      'result': b[current]})
print(json.dumps(changes,indent=2))
raise SystemExit(2 if changes['removed'] or set(b.values())-{'PASS','FAIL'} else int(bool(changes['open'])))
