#!/usr/bin/env python3
"""Hugin - Metasploit RPC link (phase 3, brick 1).

Metasploit never runs on the Pi. It runs on a separate lab machine as
`msfrpcd -P <password> -S` (SSL off). The Pi only talks to it over the network
with a tiny msgpack-RPC client: detect the host, log in, show the state.
"""
import os
import re
import json
import time
import socket
import subprocess
import urllib.request
import urllib.error

try:
    import msgpack
except ImportError:  # installed via apt (python3-msgpack) by install.sh
    msgpack = None

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(BASE, "msf_config.json")
DEFAULT_PORT = 55553
RPC_USER = "msf"


def load_config():
    try:
        with open(CONFIG, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, OSError, ValueError):
        return {}


def _write_private_json(path, data):
    """Replace local JSON only after a private temporary file is fully written."""
    import tempfile

    fd, pending = tempfile.mkstemp(prefix=".hugin-", dir=os.path.dirname(path) or ".")
    try:
        # Set permissions before writing any private data. Never suppress errors.
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = None
            json.dump(data, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(pending, path)
    finally:
        if fd is not None:
            os.close(fd)
        try:
            os.unlink(pending)
        except FileNotFoundError:
            pass


def save_config(host, port, password):
    data = {"host": host, "port": int(port), "password": password}
    _write_private_json(CONFIG, data)
    return data


def clear_config():
    try:
        os.remove(CONFIG)
    except OSError:
        pass


def _norm(obj):
    """msfrpcd packs strings as msgpack raw, so msgpack-python hands them back as
    bytes. Decode keys and values to str so the rest of the code can read plain
    string keys ('result', 'token', 'error_message', ...)."""
    if isinstance(obj, bytes):
        try:
            return obj.decode("utf-8")
        except UnicodeDecodeError:
            return obj
    if isinstance(obj, dict):
        return {_norm(k): _norm(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_norm(v) for v in obj]
    return obj


def _rpc(host, port, method, *args, token=None):
    """One msgpack-RPC call to msfrpcd (SSL off). Returns the decoded reply."""
    if msgpack is None:
        raise RuntimeError("msgpack not installed")
    payload = [method]
    if token is not None:
        payload.append(token)
    payload.extend(args)
    body = msgpack.packb(payload, use_bin_type=False)
    req = urllib.request.Request(
        f"http://{host}:{port}/api/", data=body,
        headers={"Content-Type": "binary/message-pack"},
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            return _norm(msgpack.unpackb(r.read(), raw=False, strict_map_key=False))
    except urllib.error.HTTPError as e:
        # msfrpcd puts the real reason in the msgpack body even on 401/500.
        try:
            data = _norm(msgpack.unpackb(e.read(), raw=False, strict_map_key=False))
        except Exception:
            raise
        if isinstance(data, dict):
            m = (data.get("error_message") or data.get("error_string")
                 or data.get("message"))
            if m:
                raise RuntimeError(str(m))
        raise


def login(host, port, password):
    """(token, version) on success; raises on failure.
    The version call is best-effort: a valid auth.login is enough to be connected."""
    res = _rpc(host, port, "auth.login", RPC_USER, password)
    if not isinstance(res, dict) or res.get("result") != "success":
        raise RuntimeError("authentication refused")
    token = res["token"]
    version = ""
    try:
        ver = _rpc(host, port, "core.version", token=token)
        if isinstance(ver, dict):
            version = ver.get("version", "")
    except Exception:
        version = ""
    return token, version


def connect(host, port, password):
    """Test the link and, on success, save the config. Returns a state dict."""
    port = int(port or DEFAULT_PORT)
    try:
        _token, version = login(host, port, password)
    except Exception as e:
        return {"connected": False, "error": _friendly(e)}
    save_config(host, port, password)
    return {"connected": True, "host": host, "port": port, "version": version}


def state():
    """Current link state, re-checked live from the saved config."""
    cfg = load_config()
    if not cfg.get("host"):
        return {"configured": False, "connected": False}
    try:
        _token, version = login(cfg["host"], cfg["port"], cfg["password"])
        return {"configured": True, "connected": True,
                "host": cfg["host"], "port": cfg["port"], "version": version}
    except Exception as e:
        return {"configured": True, "connected": False,
                "host": cfg["host"], "port": cfg["port"], "error": _friendly(e)}


def _friendly(exc):
    msg = str(exc).lower()
    if "refused" in msg and "auth" not in msg:
        return "Host reachable but no Metasploit RPC there (is msfrpcd running?)."
    if ("authentication" in msg or "password" in msg or "invalid user" in msg
            or "login failed" in msg or "401" in msg):
        return "Wrong RPC password."
    if "timed out" in msg or "timeout" in msg:
        return "No answer (host off, or a firewall blocks the port)."
    if "msgpack" in msg:
        return "msgpack missing on the Pi (reinstall)."
    return "Could not connect: " + str(exc)[:180]


def detect(subnet):
    """Scan the subnet for a host answering on the Metasploit RPC port.
    Rootless connect scan on a single port; returns a list of IPs."""
    if not subnet:
        return []
    try:
        r = subprocess.run(
            ["nmap", "-sT", "-p", str(DEFAULT_PORT), "--open", "-oG", "-", subnet],
            capture_output=True, text=True, timeout=90,
        )
    except Exception:
        return []
    hosts = []
    for line in r.stdout.splitlines():
        if f"{DEFAULT_PORT}/open" in line:
            m = re.search(r"Host:\s+([\d.]+)", line)
            if m:
                hosts.append(m.group(1))
    return hosts


# --- Phase 3 brick 3: run a module via RPC, record the result ----------------

RUNS = os.path.join(BASE, "hugin_runs.json")


def run_module(fullname, options, wait=15):
    """Run a Metasploit module on the remote msfrpcd and watch for a session.

    Correlation/execution happens on the remote lab machine, never on the Pi.
    Returns a status dict: 'session' (a session opened), 'no_session' (ran, no
    session within the wait window), or 'error'.
    """
    cfg = load_config()
    if not cfg.get("host"):
        return {"status": "error", "error": "Not connected to Metasploit."}
    host, port = cfg["host"], int(cfg["port"])
    try:
        token, _v = login(host, port, cfg["password"])
    except Exception as e:
        return {"status": "error", "error": _friendly(e)}
    mtype, _, refname = fullname.partition("/")
    if not mtype or not refname:
        return {"status": "error", "error": "Bad module name."}
    try:
        before = set((_rpc(host, port, "session.list", token=token) or {}).keys())
        res = _rpc(host, port, "module.execute", mtype, refname, options, token=token)
    except Exception as e:
        return {"status": "error", "error": _friendly(e)}
    if not isinstance(res, dict) or res.get("error"):
        detail = ""
        if isinstance(res, dict):
            detail = res.get("error_message") or res.get("error_string") or ""
        return {"status": "error", "error": detail or "Module did not start."}
    job_id = res.get("job_id")
    session = None
    end = time.time() + wait
    while time.time() < end:
        time.sleep(2)
        try:
            cur = _rpc(host, port, "session.list", token=token) or {}
        except Exception:
            break
        new = set(cur.keys()) - before
        if new:
            sid = sorted(new, key=lambda x: str(x))[0]
            s = cur.get(sid, {}) if isinstance(cur, dict) else {}
            session = {
                "id": str(sid),
                "type": s.get("type", ""),
                "peer": s.get("tunnel_peer", "") or s.get("session_host", ""),
                "info": s.get("info", ""),
            }
            break
    return {"status": "session" if session else "no_session",
            "job_id": job_id, "session": session}


def list_sessions():
    """Active sessions held by the remote msfrpcd. Re-queried live."""
    cfg = load_config()
    if not cfg.get("host"):
        return {"connected": False, "sessions": []}
    host, port = cfg["host"], int(cfg["port"])
    try:
        token, _v = login(host, port, cfg["password"])
        raw = _rpc(host, port, "session.list", token=token) or {}
    except Exception as e:
        return {"connected": False, "error": _friendly(e), "sessions": []}
    sessions = []
    if isinstance(raw, dict):
        for sid, s in raw.items():
            s = s if isinstance(s, dict) else {}
            sessions.append({
                "id": str(sid),
                "type": s.get("type", ""),
                "info": s.get("info", "") or s.get("desc", ""),
                "target": (s.get("session_host") or s.get("target_host")
                           or s.get("tunnel_peer") or ""),
                "via": s.get("via_exploit", ""),
            })
    return {"connected": True, "sessions": sessions}


def session_run(sid, cmd, wait=2.0):
    """Run one command inside an open session and return its output.
    Works for command-shell and meterpreter sessions."""
    cfg = load_config()
    if not cfg.get("host"):
        return {"ok": False, "error": "Not connected to Metasploit."}
    host, port = cfg["host"], int(cfg["port"])
    try:
        token, _v = login(host, port, cfg["password"])
        lst = _rpc(host, port, "session.list", token=token) or {}
    except Exception as e:
        return {"ok": False, "error": _friendly(e)}
    real_key, meta = None, {}
    if isinstance(lst, dict):
        for k, v in lst.items():
            if str(k) == str(sid):
                real_key = k
                meta = v if isinstance(v, dict) else {}
                break
    if real_key is None:
        return {"ok": False, "error": "Session not found (it may have closed)."}
    stype = (meta.get("type") or "").lower()
    try:
        if stype == "meterpreter":
            _rpc(host, port, "session.meterpreter_run_single", real_key, cmd, token=token)
            time.sleep(wait)
            out = _rpc(host, port, "session.meterpreter_read", real_key, token=token)
        else:
            _rpc(host, port, "session.shell_read", real_key, token=token)  # flush
            _rpc(host, port, "session.shell_write", real_key, cmd + "\n", token=token)
            time.sleep(wait)
            out = _rpc(host, port, "session.shell_read", real_key, token=token)
    except Exception as e:
        return {"ok": False, "error": _friendly(e)}
    data = out.get("data", "") if isinstance(out, dict) else ""
    return {"ok": True, "output": data}


class RunRead(list):
    """Existing history rows, with absent/unreadable states kept distinct.

    `corrupt` means the file exists but its content is unusable (invalid JSON or
    wrong shape), as opposed to a transient I/O error where the real history may
    still be there and must not be overwritten.
    """
    def __init__(self, rows=(), *, available, missing=False, corrupt=False):
        super().__init__(rows)
        self.available = available
        self.missing = missing
        self.corrupt = corrupt


def read_runs():
    try:
        with open(RUNS, encoding="utf-8") as f:
            rows = json.load(f)
    except FileNotFoundError:
        # A dangling symlink is not a new history file.
        return RunRead(available=False, missing=not os.path.lexists(RUNS))
    except ValueError:
        # Present but not valid JSON: unusable content, safe to start over.
        return RunRead(available=False, corrupt=True)
    except OSError:
        # Transient I/O: the real history may still be there, keep it.
        return RunRead(available=False)
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or
        any(not isinstance(row.get(key), str) or not row[key].strip()
            for key in ("module", "ts", "ip"))
        for row in rows
    ):
        return RunRead(available=False, corrupt=True)
    return RunRead(rows, available=True)


def log_run(entry):
    import logging

    runs = read_runs()
    if not runs.available and not runs.missing and not runs.corrupt:
        # Unreadable for a transient reason: do not overwrite real history.
        logging.warning("Hugin: existing activity history unavailable; not overwritten")
        return False
    if runs.corrupt:
        # The stored history is unusable anyway; start a fresh one.
        logging.warning("Hugin: activity history corrupt; starting a fresh history")
        runs = RunRead(available=True)
    runs.insert(0, entry)
    try:
        _write_private_json(RUNS, runs[:100])
        return True
    except (OSError, ValueError, TypeError):
        logging.warning("Hugin: activity history write not confirmed")
        return False
