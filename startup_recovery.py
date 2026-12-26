"""Local, inert startup-failure response.

This server is used only when the direct launcher entry point cannot load
a component. No operational routes, records, settings, or services are
exposed. A real service restart is required to leave this mode.
"""
from wsgiref.simple_server import make_server
from pathlib import Path

_PAGE = b"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Fennec - Startup unavailable</title>
<style>
*{box-sizing:border-box}body{margin:0;min-height:100vh;padding:16px;
background:#0d1117;color:#e6edf3;font:16px system-ui,sans-serif;
display:grid;place-items:center}
main{width:100%;max-width:480px}h1{font-size:20px;margin:0 0 12px}
p{line-height:1.45;color:#b3bdc8}
a{display:inline-flex;min-height:44px;min-width:88px;align-items:center;
justify-content:center;padding:8px 16px;color:#e6edf3;
background:#21262d;border:1px solid #536173;border-radius:8px}
a:focus-visible{outline:2px solid #7bd88f}
</style></head>
<body><main><h1>Fennec startup unavailable</h1>
<p>A required component could not load. Application controls are unavailable.</p>
<p>The maintenance interface is independent of the application engines. Check the installed files and service journal before restarting.</p>
<p>From the installation directory, run <code>python3 scripts/check-installed.py</code>. No files are changed by this check.</p>
<p>Check the installation and restart the Fennec service before retrying.</p>
<a href="/">Retry</a> <a href="/maintenance">Software status</a></main></body></html>"""


def journal_available(path=None):
    """Read only the validity of the existing central journal, independently."""
    try:
        import power_store
        path = Path(__file__).with_name("events.json") if path is None else Path(path)
        # Missing file is a normal empty journal. No data are returned or written.
        power_store.events(path)
        return True
    except Exception:
        return False


def maintenance_page():
    state = b"Journal readable." if journal_available() else b"Journal unavailable. Existing data preserved."
    return _PAGE.replace(b"Fennec startup unavailable</h1>",
                         b"Fennec software status</h1><p>" + state + b"</p>", 1)


def recovery_app(environ, start_response):
    """Serve independent local maintenance status, never an application route."""
    method = environ.get("REQUEST_METHOD")
    if environ.get("REMOTE_ADDR") not in ("127.0.0.1", "::1"):
        status, body = "403 Forbidden", b"Forbidden"
    elif method not in ("GET", "HEAD"):
        status, body = "405 Method Not Allowed", b"Method not allowed"
    elif environ.get("PATH_INFO") == "/maintenance":
        status, body = "200 OK", maintenance_page()
    elif environ.get("PATH_INFO") != "/":
        status, body = "404 Not Found", b"Not found"
    else:
        status, body = "503 Service Unavailable", _PAGE
    headers = [
        ("Content-Type", "text/html; charset=utf-8" if status in ("200 OK", "503 Service Unavailable")
         else "text/plain; charset=utf-8"),
        ("Content-Length", str(len(body))),
        ("Cache-Control", "no-store"),
        ("X-Content-Type-Options", "nosniff"),
        ("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"),
    ]
    if status.startswith("405"):
        headers.append(("Allow", "GET, HEAD"))
    start_response(status, headers)
    return [b"" if method == "HEAD" else body]


def serve():
    # Keep this recovery surface on loopback. Never start, stop, or retry
    # a feature here. The normal kiosk continues to see an honest 503.
    with make_server("127.0.0.1", 5000, recovery_app) as server:
        server.serve_forever()
