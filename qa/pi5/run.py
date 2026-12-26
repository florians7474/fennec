"""Run from an external directory. No edits to the target repository."""
import argparse, importlib, json, os, sys, unittest, time, hashlib
from pathlib import Path
sys.dont_write_bytecode=True
HERE=Path(__file__).resolve().parent
class Result(unittest.TextTestResult):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.rows=[]
    def record(self,test,status,why=""):
        self.rows.append(dict(id=test.id(),status=status,reason=why[:380]))
    def addSuccess(self,test):
        self.record(test,"PASS");super().addSuccess(test)
    def addFailure(self,test,e):
        self.record(test,"FAIL",str(e[1]).splitlines()[0]);super().addFailure(test,e)
    def addError(self,test,e):
        self.record(test,"ERROR",str(e[1]).splitlines()[0]);super().addError(test,e)
    def addSkip(self,test,reason):
        self.record(test,"SKIP",reason);super().addSkip(test,reason)
def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('root',type=Path,help='Trusted Fennec checkout')
    parser.add_argument('--group',choices=['all','core','display'],default='all')
    parser.add_argument('--out',type=Path,help='New JSON file, outside repository')
    args=parser.parse_args()
    root=args.root.resolve()
    if not all((root/i).is_file() for i in ("app.py","templates/home.html","templates/map.html")):
        parser.error('Expected Fennec root folder')
    if args.out and (args.out.resolve().is_relative_to(root) or args.out.exists()):
        parser.error('Use a new report path outside the target')
    os.environ['FENNEC_ROOT']=str(root)
    suite=unittest.TestSuite()
    for name in (['test_launcher','test_display'] if args.group=='all' else ['test_launcher'] if args.group=='core' else ['test_display']):
        suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(importlib.import_module(name)))
    start=time.monotonic()
    res=unittest.TextTestRunner(verbosity=2,resultclass=Result).run(suite)
    summary={k:sum(r["status"]==k for r in res.rows) for k in ('PASS','FAIL','ERROR','SKIP')}
    print(args.group,summary)
    report=dict(group=args.group,tests_run=res.testsRun,results=res.rows,summary=summary,
                duration_seconds=round(time.monotonic()-start,2),python=sys.version.split()[0],
                input_sha256={i:hashlib.sha256((root/i).read_bytes()).hexdigest() for i in ('app.py','templates/home.html','templates/map.html')})
    if args.out:
        with args.out.open('x',encoding='utf-8') as fp:json.dump(report,fp,indent=2,ensure_ascii=False)
    return 2 if res.errors or res.skipped or not res.testsRun else int(bool(res.failures))
if __name__=='__main__':sys.exit(main())
