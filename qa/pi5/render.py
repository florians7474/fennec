"""Render only the launcher and the empty viewer into memory, no app import."""
from pathlib import Path
from jinja2 import StrictUndefined
from jinja2.sandbox import SandboxedEnvironment
import sys
def render(root,profile):
    data=dict(connection=dict(type=None,name='<demo>' if profile=='label' else 'Offline'),
              active=None,echo_count="0",crashed=set(),local=profile!='remote',
              points=[],sans_position=0)
    page="map.html" if profile=="empty" else "home.html"
    template=SandboxedEnvironment(autoescape=True,undefined=StrictUndefined).from_string((root/'templates'/page).read_text(encoding="utf8"))
    return template.render(**data)
if __name__=="__main__":
    print(render(Path(sys.argv[1]),sys.argv[2]))
