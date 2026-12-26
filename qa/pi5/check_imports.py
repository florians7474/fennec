"""Simulate one absent feature at a time with empty module placeholders.
Only top-level import declarations for project-local files are examined.
"""
import ast,sys,types
from pathlib import Path
root=Path(sys.argv[1])
tree=ast.parse((root/"app.py").read_text())
items=[n for n in tree.body if isinstance(n,ast.Import) and all((root/(x.name+".py")).is_file() for x in n.names)]
probe=compile(ast.Module(items,[]),"<import-declarations-only>","exec")
missing=[]
for dropped in [a.name for n in items for a in n.names]:
    def mimic(name,*a,**kw):
        if name==dropped:raise ModuleNotFoundError(name)
        return types.ModuleType(name)
    try:exec(probe,{"__builtins__":{"__import__":mimic}})
    except ModuleNotFoundError as e:missing.append(str(e))
print("Interrupted import-only simulations",len(missing),"of",sum(len(n.names) for n in items))
print("Only unconditional local import statements are in scope. This is not a full boot test.")
