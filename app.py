import os
import re
import json
import time
import atexit
import threading
import socket
# Keep the normal import order. If a feature cannot initialize, do not
# enter the operational launcher with an incomplete set of dependencies.
try:
    import raton_engine
    import vigie_monitor
    import mole_engine
    import scoutchi_engine
    import hugin
    import hugin_msf
except Exception:
    # Imported callers must still see the original failure. The direct Pi
    # service entry point can instead display a local, inert recovery page.
    if __name__ != "__main__":
        raise
    from startup_recovery import serve
    import sys
    print("Fennec startup unavailable: a component failed to load.",
          file=sys.stderr, flush=True)
    serve()
    raise SystemExit(1)
from flask import Flask, render_template, redirect, url_for, abort, request, jsonify, send_file, send_from_directory, Response, session, g, has_request_context
from activity_safety import TransitionLock, local_states, refusal, owner_for_unit, read_unit_states
from activity_history import summarize_sessions
from progress_observation import ProgressObservation
import sentry_store
import power_store
import allowed_store
import service_health
import secrets
import ipaddress
import pwd
from activity_safety import OWNER_UNITS

app = Flask(__name__)
# The kiosk browser caches static assets; restarting Fennec doesn't clear that
# cache, so updated JS/CSS never reached a running kiosk. Tell the browser not
# to cache static files, and version their URLs (see asset_v below) so a pulled
# change is picked up on the next load without a manual cache clear.
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0


@app.context_processor
def _asset_version():
    try:
        v = int(os.path.getmtime(os.path.join(app.static_folder, "keyboard.js")))
    except Exception:
        v = 0
    return {"asset_v": v, "network_form_token": _allowed_token}


BASE = os.path.dirname(os.path.abspath(__file__))
MIRAGE_PORTAL_DIR = "/opt/fennec-mirage/portal"
MIRAGE_PORTAL_META = "/opt/fennec-mirage/portal.json"
MIRAGE_PORTAL_UPLOAD = "/tmp/fennec-mirage-portal-upload.zip"
MIRAGE_PORTAL_MAX_UPLOAD = 20 * 1024 * 1024
MIRAGE_PORTAL_LIBRARY = "/opt/fennec-mirage/portals"

# Built-in portal themes shipped with Mirage. Each one changes only the copy and
# the look of the captive page; the form (POST / with a `password` field) and the
# capture backend are identical across all of them.
MIRAGE_PORTAL_CATALOG = [
    {"slug": "default-en", "name": "Default", "lang": "EN"},
    {"slug": "default-fr", "name": "Default", "lang": "FR"},
    {"slug": "hotel-en", "name": "Hotel", "lang": "EN"},
    {"slug": "hotel-fr", "name": "Hotel", "lang": "FR"},
    {"slug": "station-en", "name": "Station", "lang": "EN"},
    {"slug": "station-fr", "name": "Station", "lang": "FR"},
]
MIRAGE_PORTAL_LABELS = {
    p["slug"]: "%s (%s)" % (p["name"], p["lang"]) for p in MIRAGE_PORTAL_CATALOG
}
WHITELIST_FILE = os.path.join(BASE, "whitelist.json")
MINE_FILE = os.path.join(BASE, "my_devices.json")
SCAN_FILE  = os.path.join(BASE, "scan_cache.json")
NAMES_FILE  = os.path.join(BASE, "device_names.json")   # {network: {mac: name}}
HISTORY_FILE  = os.path.join(BASE, "traffic_history.json")  # {network: {mac: {domain: ts}}}

app_state = {"active_mode": None, "network": None}

MODES = {
    "cracking":    {"name": "Sly",      "classe": "cass",  "url": None},
    "bjorn":      {"name": "Bjorn",      "classe": "bjorn", "url": None},
    "mirage":     {"name": "Mirage",     "classe": "mirage", "url": None},
}

# ---------- JSON files ----------

def _load(file):
    try:
        with open(file, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return []

def _save(file, data):
    with open(file, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

_whitelist_lock = threading.RLock()
_scan_lock = threading.RLock()


def load_whitelist():
    with _whitelist_lock:
        return allowed_store.read(WHITELIST_FILE)


def save_whitelist(networks):
    with _whitelist_lock:
        allowed_store.write(WHITELIST_FILE, networks)


@app.errorhandler(allowed_store.Unavailable)
def _allowed_unavailable(error):
    # Other consumers must never mistake an unreadable register for an empty one.
    return "Allowed networks unavailable. Existing data was not silently replaced.", 503

def load_mine():
    return sentry_store.load(MINE_FILE, "mine")[0]

def save_mine(ids):
    _, revision = sentry_store.load(MINE_FILE, "mine")
    sentry_store.replace(MINE_FILE, "mine", ids, revision)

def load_scan():
    with _scan_lock:
        return power_store.read(SCAN_FILE, [], list)


def save_scan(networks):
    with _scan_lock:
        power_store.write(SCAN_FILE, networks)

# ---------- Device settings (per-Pi state, not in the repo) ----------

SETTINGS_FILE = os.path.join(BASE, "settings.json")
_settings_lock = threading.RLock()


def load_settings():
    with _settings_lock:
        return power_store.read(SETTINGS_FILE, {}, dict)


def save_settings(data):
    with _settings_lock:
        # Refuse to replace an unreadable existing file.
        power_store.read(SETTINGS_FILE, {}, dict)
        power_store.write(SETTINGS_FILE, data)

# ---------- Remote-access PIN (the touchscreen on localhost is always exempt) ----------
import hashlib, hmac, secrets

# Restart invalidates old web sessions. A successful PIN change or removal
# revokes the existing sessions without changing the persistent PIN format.
app.secret_key = secrets.token_hex(32)
_pin_generation = secrets.token_hex(32)
_pin_fails = {"n": 0, "until": 0.0}


def _pin_fields(s):
    salt, hashed = s.get("pin_salt"), s.get("pin_hash")
    if "pin_salt" not in s and "pin_hash" not in s:
        return None, None
    if (not isinstance(salt, str) or not re.fullmatch(r"[0-9a-f]{32}", salt) or
            not isinstance(hashed, str) or not re.fullmatch(r"[0-9a-f]{64}", hashed)):
        raise power_store.Unavailable("PIN settings unavailable")
    return salt, hashed


def pin_is_set():
    return _pin_fields(load_settings())[1] is not None


def set_pin(pin):
    global _pin_generation
    with _settings_lock:
        s = load_settings()
        _pin_fields(s)
        salt = secrets.token_hex(16)
        h = hashlib.pbkdf2_hmac("sha256", pin.encode(), salt.encode(), 200_000).hex()
        s["pin_salt"] = salt
        s["pin_hash"] = h
        # Revoke first: even if a durable write is unconfirmed, no previous
        # session may remain trusted while the PIN state is uncertain.
        _pin_generation = secrets.token_hex(32)
        save_settings(s)
        _pin_fails.update(n=0, until=0.0)


def check_pin(pin):
    salt, h = _pin_fields(load_settings())
    if not salt or not h or not isinstance(pin, str):
        return False
    test = hashlib.pbkdf2_hmac("sha256", pin.encode(), salt.encode(), 200_000).hex()
    return hmac.compare_digest(test, h)


def clear_pin():
    global _pin_generation
    with _settings_lock:
        s = load_settings()
        _pin_fields(s)
        s.pop("pin_salt", None)
        s.pop("pin_hash", None)
        _pin_generation = secrets.token_hex(32)
        save_settings(s)
        _pin_fails.update(n=0, until=0.0)


def _is_local():
    return request.remote_addr in ("127.0.0.1", "::1")


@app.before_request
def _require_pin():
    # Local recovery remains possible even if the settings cannot be read.
    if _is_local() or request.endpoint == "static":
        return
    with _settings_lock:
        try:
            configured = pin_is_set()
        except power_store.Unavailable:
            return "Device settings unavailable", 503
        if not configured:
            if request.method == "GET":
                return render_template("needs_pin.html"), 403
            abort(403)
        if request.endpoint == "unlock":
            return
        if session.get("ok") and session.get("pin_generation") == _pin_generation:
            return
        session.pop("ok", None)
        session.pop("pin_generation", None)
    if request.method == "GET":
        return redirect(url_for("unlock"))
    abort(403)

# ---------- Modes ----------

import subprocess
import urllib.request
import base64

# systemd services managed by each mode, in start order
SERVICES = {
    "bjorn": ["bjorn", "bjorn-console"],
    "mirage": ["fennec-mirage"],
    "scoutchi": ["fennec-scoutchi"],
}

import glob

def detect_monitor_iface():
    """Return the name of the first wlan interface capable of monitor mode, else None."""
    for path in sorted(glob.glob("/sys/class/net/wlan*")):
        iface = os.path.basename(path)
        try:
            with open(os.path.join(path, "phy80211/name")) as f:
                phy = f.read().strip()
            info = subprocess.run(
                ["iw", "phy", phy, "info"],
                capture_output=True, text=True, timeout=10,
            ).stdout
            # We target the supported-modes section
            if "* monitor" in info:
                return iface
        except Exception:
            continue
    return None

def _phy_supports_monitor(phy):
    """True only if 'monitor' is in the phy's *Supported interface modes* block
    (not the 'software interface modes' section, which many chips list but can't
    really use as a second card)."""
    try:
        info = subprocess.run(
            ["iw", "phy", phy, "info"],
            capture_output=True, text=True, timeout=10,
        ).stdout
    except Exception:
        return False
    in_block = False
    for line in info.splitlines():
        s = line.strip()
        if s.startswith("Supported interface modes:"):
            in_block = True
            continue
        if in_block:
            if s.startswith("* "):
                if s[2:].strip() == "monitor":
                    return True
            else:
                break
    return False

def _wireless_ifaces():
    """All wireless interfaces (any name), i.e. netdevs that expose a phy80211."""
    names = []
    for path in sorted(glob.glob("/sys/class/net/*")):
        if os.path.isdir(os.path.join(path, "phy80211")):
            names.append(os.path.basename(path))
    return names

def _wifi_iface_connected(iface):
    """Return True when a wireless interface is currently associated as a station."""
    try:
        r = subprocess.run(
            ["iw", "dev", iface, "link"],
            capture_output=True, text=True, timeout=5,
        )
        return r.returncode == 0 and "Connected to " in r.stdout
    except Exception:
        return False

def current_mirage_ap_iface():
    """Return the Wi-Fi interface selected by the running Mirage AP, if known."""
    try:
        with open("/tmp/fennec-mirage/ap_iface", encoding="utf-8") as f:
            iface = f.readline().strip()
        if iface and os.path.exists(f"/sys/class/net/{iface}"):
            return iface
    except OSError:
        pass
    return None

def monitor_iface_except(exclude):
    """Return the first free monitor-capable wireless interface other than `exclude`."""
    for iface in _wireless_ifaces():
        if iface == exclude or _wifi_iface_connected(iface):
            continue
        try:
            with open(f"/sys/class/net/{iface}/phy80211/name") as f:
                phy = f.read().strip()
        except OSError:
            continue
        if _phy_supports_monitor(phy):
            return iface
    return None

def scan_security_channel(bssid, ssid):
    """Security and channel of a target, from an nmcli scan. Match by BSSID first
    (reliable), then by SSID. (sec, chan) or (None, None)."""
    try:
        r = subprocess.run(
            ["nmcli", "-t", "-f", "BSSID,SSID,CHAN,SECURITY", "dev", "wifi", "list", "--rescan", "yes"],
            capture_output=True, text=True, timeout=20,
        )
    except Exception:
        return None, None
    by_ssid = None
    want_b = (bssid or "").upper()
    for line in r.stdout.splitlines():
        fields = re.split(r"(?<!\\):", line)
        if len(fields) < 4:
            continue
        b = fields[0].replace("\\:", ":").upper().strip()
        nm = fields[1].replace("\\:", ":").strip()
        if want_b and b == want_b:
            return (fields[3].strip() or None), (fields[2].strip() or None)
        if ssid and nm == ssid and by_ssid is None:
            by_ssid = (fields[3].strip() or None), (fields[2].strip() or None)
    return by_ssid if by_ssid else (None, None)

def _scan_securities():
    """One nmcli scan -> (by BSSID, by SSID) security maps."""
    by_bssid, by_ssid = {}, {}
    try:
        r = subprocess.run(
            ["nmcli", "-t", "-f", "BSSID,SSID,SECURITY", "dev", "wifi", "list", "--rescan", "auto"],
            capture_output=True, text=True, timeout=20,
        )
    except Exception:
        return by_bssid, by_ssid
    for line in r.stdout.splitlines():
        fields = re.split(r"(?<!\\):", line)
        if len(fields) < 3:
            continue
        b = fields[0].replace("\\:", ":").upper().strip()
        nm = fields[1].replace("\\:", ":").strip()
        sec = fields[2].strip()
        if b and sec:
            by_bssid[b] = sec
        if nm and sec and nm not in by_ssid:
            by_ssid[nm] = sec
    return by_bssid, by_ssid

def _iw_scan():
    """Full scan via the root helper: list of {bssid, ssid, security, pmf, chan}.
    Returns None when the helper is unavailable (then nmcli is used as fallback)."""
    try:
        r = subprocess.run(["sudo", "-n", "/usr/local/bin/fennec-wifi-scan"],
                           capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            return None
        data = json.loads(r.stdout or "[]")
        return data if isinstance(data, list) else None
    except Exception:
        return None


def _scan_networks():
    """(by BSSID, by SSID) maps of {security, pmf, chan}. Prefers iw (sees every AP
    and reads PMF); falls back to nmcli (security only, limited visibility)."""
    by_bssid, by_ssid = {}, {}
    data = _iw_scan()
    if data is not None:
        for n in data:
            b = (n.get("bssid") or "").upper()
            nm = n.get("ssid") or ""
            entry = {"security": n.get("security"), "pmf": n.get("pmf"),
                     "chan": n.get("chan")}
            if b:
                by_bssid[b] = entry
            if nm and nm not in by_ssid:
                by_ssid[nm] = entry
        return by_bssid, by_ssid
    nb, ns = _scan_securities()
    for b, sec in nb.items():
        by_bssid[b] = {"security": sec, "pmf": None, "chan": None}
    for nm, sec in ns.items():
        by_ssid[nm] = {"security": sec, "pmf": None, "chan": None}
    return by_bssid, by_ssid


# A scan is a momentary snapshot: a given AP is not in every scan, so badges
# would flicker. We keep a cache that accumulates what we've seen. The refresh
# runs in a background thread so a page never blocks on the (slow) iw scan; the
# page returns the current cache immediately and new badges show on a later load.
_sec_cache = {"bssid": {}, "ssid": {}, "ts": 0.0}
_sec_refreshing = {"on": False}

def _refresh_sec_cache():
    try:
        by_bssid, by_ssid = _scan_networks()
        _sec_cache["bssid"].update(by_bssid)
        _sec_cache["ssid"].update(by_ssid)
        _sec_cache["ts"] = time.time()
    finally:
        _sec_refreshing["on"] = False

def all_securities():
    """Accumulated (by BSSID, by SSID) maps of {security, pmf, chan}. Non-blocking:
    kicks off a background refresh when the cache is stale and returns at once."""
    now = time.time()
    if now - _sec_cache["ts"] > 20 and not _sec_refreshing["on"]:
        _sec_refreshing["on"] = True
        threading.Thread(target=_refresh_sec_cache, daemon=True).start()
    return _sec_cache["bssid"], _sec_cache["ssid"]


def resolve_target(bssid, ssid):
    """(security, chan, pmf) for a target. Starting the AP is a deliberate action,
    so when the cache has nothing usable we do a direct iw scan (accurate channel),
    then fall back to nmcli as a last resort."""
    b = (bssid or "").upper()
    by_bssid, by_ssid = all_securities()
    e = by_bssid.get(b) or by_ssid.get(ssid)
    if not (e and (e.get("security") or e.get("chan"))):
        for n in (_iw_scan() or []):
            if (n.get("bssid") or "").upper() == b or (ssid and n.get("ssid") == ssid):
                e = {"security": n.get("security"), "pmf": n.get("pmf"),
                     "chan": n.get("chan")}
                break
    if e and (e.get("security") or e.get("chan")):
        return e.get("security"), e.get("chan"), e.get("pmf")
    sec, chan = scan_security_channel(bssid or "", ssid or "")
    return sec, chan, None

def deauth_possible(security, pmf=None):
    """Deauth works on WPA2/WEP/open. It is blocked only when management-frame
    protection (PMF) is *required*, which pure WPA3 (SAE) enforces. A WPA2/WPA3
    transition network advertises PMF as merely *capable*, so its WPA2 clients can
    still be deauthenticated. When PMF is unknown, fall back to the security string
    (unknown security -> allowed, we can't prove it's WPA3-only)."""
    if pmf == "required":
        return False
    if pmf in ("capable", "none"):
        return True
    if not security:
        return True
    s = security.upper()
    return not ("WPA3" in s and "WPA2" not in s)

# Serialize activity-changing requests, including existing stop requests. Passive
# views do not acquire this lock. The guard adds refusals only; it never starts
# an activity or automatically transfers ownership.
_activity_transition = TransitionLock()
_ACTIVITY_TRANSITIONS = frozenset({
    'toggle', 'mirage_start', 'mirage_stop', 'mirage_deauth_start',
    'mirage_deauth_stop', 'mirage_portal_apply', 'mirage_portal_upload',
    'mirage_portal_reset', 'wps_start', 'wps_stop', 'crack_test', 'crack_stop',
    'vigie_monitor_start', 'vigie_monitor_stop', 'vigie_monitor_force', 'vigie_ports', 'vigie_data',
    'scoutchi_toggle', 'mole_toggle', 'mole_crack', 'mole_relay',
    'hugin_msf_scan', 'hugin_msf_connect', 'hugin_msf_disconnect',
    'hugin_run', 'hugin_session_run',
    'connection_to', 'connection_stop', 'connection_recover', 'setup_wifi_connect',
})
# A remote operation has no locally authoritative stop confirmation. Keep its
# actions closed under exclusive mode; local analysis and existing views remain.
_UNVERIFIED_REMOTE_ACTIONS = frozenset({
    'hugin_msf_scan', 'hugin_msf_connect', 'hugin_run', 'hugin_session_run',
})

# Only known stop-only endpoints and explicit intents get priority. Mixed
# routes cannot gain priority by merely adding an unrelated query parameter.
_STOP_ONLY_ENDPOINTS = frozenset({
    'crack_stop', 'wps_stop', 'mirage_stop', 'mirage_deauth_stop',
    'vigie_monitor_stop', 'connection_stop', 'connection_recover',
    'hugin_msf_disconnect',
})
_STOP_INTENT_ENDPOINTS = frozenset({'scoutchi_toggle', 'mole_toggle', 'mole_relay'})


def _explicit_stop_request():
    endpoint = request.endpoint
    if endpoint in _STOP_ONLY_ENDPOINTS:
        return True
    if (getattr(request, 'args', {}) or {}).get('intent') != 'stop':
        return False
    if endpoint in _STOP_INTENT_ENDPOINTS:
        return True
    return endpoint == 'toggle' and (getattr(request, 'view_args', None) or {}).get('name') == 'bjorn'


@app.before_request
def _protect_activity_transition():
    endpoint = request.endpoint
    if endpoint in _UNVERIFIED_REMOTE_ACTIONS:
        # These talk to a remote Metasploit RPC, not the local Wi-Fi adapter, so
        # they sit outside the local activity boundary: they run without the
        # guard and never block or reserve it. Do not refuse them.
        return
    if endpoint not in _ACTIVITY_TRANSITIONS:
        return
    stopping = _explicit_stop_request()
    if stopping:
        # Do not let an invalid local recovery token monopolize the stop queue.
        if endpoint == 'connection_recover' and not _is_local():
            abort(403)
        if endpoint in ('connection_recover', 'connection_stop'):
            _check_allowed_token()
        if not _activity_transition.acquire_stop():
            message = "Stop not executed: another transition has not finished. Retry Stop."
            if endpoint in ('crack_stop', 'vigie_monitor_stop'):
                return jsonify({"ok": False, "active": None, "error": message}), 503
            return render_template("stop_pending.html", message=message), 503, {"Cache-Control": "no-store"}
    elif not _activity_transition.acquire():
        abort(409, description="Another activity transition or Stop is in progress. Request blocked.")
    g.activity_transition_held = True
    g.activity_stop_only = stopping
    if not stopping and _activity_transition.has_pending:
        _activity_transition.observe(_activity_states())

@app.teardown_request
def _release_activity_transition(error):
    if getattr(g, 'activity_transition_held', False):
        g.activity_transition_held = False
        g.activity_stop_only = False
        _activity_transition.release()


def _activity_states():
    try:
        return local_states({
            'cracking': raton_engine.activity_observation(),
            'vigie': vigie_monitor.activity_observation(),
            'mole': mole_engine.crack_state.get('running'),
        })
    except (AttributeError, TypeError, ValueError, OSError):
        # Missing state is uncertainty, not evidence that the activity is idle.
        return {}


def _require_activity_idle(owner, *, reserve=True):
    if not has_request_context() or not getattr(g, 'activity_transition_held', False):
        abort(503, description="Activity safety guard is not held. Request blocked.")
    if getattr(g, 'activity_stop_only', False):
        abort(409, description="Stop-only request cannot start an activity.")
    decision = _activity_transition.check(owner, _activity_states(),
                                          app_state.get('active_mode'), reserve=reserve)
    if decision is not None:
        code, reason = decision
        abort(code, description=reason)


def _systemctl(action, service, *, confirm=True):
    if action == "start":
        # Outside the catch below so a refusal cannot turn into an ignored False.
        _require_activity_idle(owner_for_unit(service))
    try:
        subprocess.run(
            ["sudo", "-n", "/usr/bin/systemctl", action, service],
            check=True, capture_output=True, timeout=20,
        )
        if confirm and action == "stop" and has_request_context() and getattr(g, 'activity_transition_held', False):
            if _activity_transition.has_pending:
                _activity_transition.confirm_stop(owner_for_unit(service), _activity_states())
        return True
    except Exception:
        return False

def start(mode):
    # Report the outcome of the existing calls without retrying or adding actions.
    services = SERVICES.get(mode, [])
    acknowledged = bool(services)
    for service in services:
        if _systemctl("start", service) is not True:
            acknowledged = False
    return acknowledged

def stop(mode):
    # Stop the complete known local service owner, not its start-only list.
    # For example, an auxiliary unit must also stop before owner handover.
    units = OWNER_UNITS.get(mode, ())
    if not SERVICES.get(mode) or not units:
        abort(503, description="No stop target for the selected activity. Request blocked.")
    stopped = True
    for unit in reversed(units):
        if not _systemctl("stop", unit.removesuffix(".service"), confirm=False):
            stopped = False
    if not stopped:
        abort(503, description="Previous activity stop not confirmed. Request blocked.")
    observed = read_unit_states(units)
    if any(observed.get(unit) != "idle" for unit in units):
        abort(503, description="Previous activity stop not confirmed. Request blocked.")
    if has_request_context() and getattr(g, 'activity_transition_held', False):
        _activity_transition.confirm_stop(mode, {mode: "idle"})

def is_active(service):
    try:
        r = subprocess.run(
            ["systemctl", "is-active", service],
            capture_output=True, text=True, timeout=10,
        )
        return r.stdout.strip() == "active"
    except Exception:
        return False

# ---------- Module journal (events) + crash detection ----------
import threading as _threading

EVENTS_FILE = os.path.join(BASE, "events.json")
EVENTS_MAX = 200

# Only read service states. Thread-only activities retain their own observations.
MODULE_SERVICE = {owner: units for owner, units in OWNER_UNITS.items() if units}
MODULE_SERVICE["fennec"] = ("fennec.service",)
MODULE_LABEL = {"bjorn": "Bjorn", "mirage": "Mirage",
                "cracking": "Sly", "vigie": "Sentry", "hugin": "Hugin",
                "mole": "Mole", "echo": "Echo", "scoutchi": "Scoutchi", "fennec": "Fennec"}

_events_lock = _threading.Lock()

def log_event(module, level, message):
    """Append using the existing retention limit. A damaged journal is preserved."""
    entry = {"t": time.time(), "mod": module, "level": level, "msg": str(message)[:200]}
    with _events_lock:
        try:
            events = power_store.events(EVENTS_FILE)
            events.append(entry)
            if len(events) > EVENTS_MAX:
                events = events[-EVENTS_MAX:]
            power_store.write(EVENTS_FILE, events)
            return True
        except power_store.Unavailable:
            # Logging must not make unrelated applications fail or replace data.
            return False


def read_events():
    with _events_lock:
        return sorted(power_store.events(EVENTS_FILE), key=lambda e: e.get("t", 0), reverse=True)


def clear_events():
    with _events_lock:
        power_store.events(EVENTS_FILE)  # No destructive replacement of unreadable data.
        power_store.write(EVENTS_FILE, [])


def _is_failed(service):
    try:
        r = subprocess.run(["systemctl", "is-failed", service],
                           capture_output=True, text=True, timeout=10)
        return r.stdout.strip() == "failed"
    except Exception:
        return False

_failed_seen = set()  # retained for existing selection bookkeeping
_crash_lock = _threading.Lock()
_crash_journal = service_health.CrashJournal()

def refresh_crashed():
    """Journal failed systemd units once, independent of application selection."""
    with _crash_lock:
        units = tuple(unit for group in MODULE_SERVICE.values() for unit in group)
        observed = service_health.failed_units(units)
        return _crash_journal.update(
            MODULE_SERVICE, observed,
            lambda mod, unit: log_event(mod, "error",
                MODULE_LABEL.get(mod, mod) + " service crashed (" + unit + ")"))

# Deduplication state so polled routes log a change once, not on every poll.
_sly_logged = {"bssid": None}
_sly_progress = ProgressObservation()
_sly_history_lock = _threading.Lock()
_sly_history_kind = None
_sly_history_uncertain = False


def sly_history_event(kind, event):
    """Fixed, deduplicated journal markers; never include target or result data."""
    global _sly_history_kind, _sly_history_uncertain
    with _sly_history_lock:
        if event == "start":
            message = "Sly session recorded"
        elif event == "end" and _sly_history_kind == kind:
            message = "Sly session ended"
        elif event == "uncertain" and _sly_history_kind == kind and not _sly_history_uncertain:
            message = "Sly stop unconfirmed"
        else:
            return
        try:
            recorded = log_event("cracking", "warn" if event == "uncertain" else "info", message)
        except (OSError, ValueError, TypeError):
            return
        if event == "start":
            _sly_history_kind = kind
            _sly_history_uncertain = False
        elif event == "end":
            _sly_history_kind = None
            _sly_history_uncertain = False
        elif event == "uncertain" and recorded:
            # One warning per unresolved session. Never clear the pending
            # activity or imply a successful stop. Retry an unavailable write.
            _sly_history_uncertain = True


def sly_private_response(payload):
    response = jsonify(payload)
    response.headers["Cache-Control"] = "no-store"
    return response


def wps_observation():
    observed = read_unit_states(("fennec-wps.service",)).get("fennec-wps.service")
    return True if observed == "busy" else False if observed == "idle" else None

_echo_last = {"count": None, "nogps": None}

def log_echo_health(count, nogps):
    """Log Echo data health once per change: empty wardrive or captures without GPS."""
    if count != _echo_last["count"]:
        _echo_last["count"] = count
        if count == "unavailable":
            log_event("echo", "warn", "Echo: observation data unavailable")
        elif count == 0:
            log_event("echo", "warn", "Echo: wardrive empty (0 networks loaded)")
        else:
            log_event("echo", "info", "Echo: " + str(count) + " networks loaded")
    if nogps != _echo_last["nogps"]:
        _echo_last["nogps"] = nogps
        if nogps:
            log_event("echo", "warn", "Echo: " + str(nogps) + " capture(s) without GPS position")

WIFI_IFACE = "wlan0"  # built-in station interface; USB adapter stays for monitor


def _nmcli_read(args, timeout=4):
    try:
        r = subprocess.run(["nmcli", *args], capture_output=True, text=True, timeout=timeout,
                           env={**os.environ, "LC_ALL": "C"})
        return r.stdout if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _nmcli_split(line):
    """Split an nmcli -t line on unescaped ':' (it escapes field ':' as '\\:')."""
    out, cur, i = [], "", 0
    while i < len(line):
        c = line[i]
        if c == "\\" and i + 1 < len(line):
            cur += line[i + 1]
            i += 2
        elif c == ":":
            out.append(cur)
            cur = ""
            i += 1
        else:
            cur += c
            i += 1
    out.append(cur)
    return out

def station_snapshot():
    raw = _nmcli_read(["-t", "-f", "ACTIVE,SSID,BSSID,DEVICE", "device", "wifi", "list",
                       "ifname", WIFI_IFACE, "--rescan", "no"], timeout=3)
    if raw is None:
        return {"available": False, "ssid": None, "bssid": None}
    for line in raw.splitlines():
        p = _nmcli_split(line)
        if len(p) >= 4 and p[0] == "yes" and p[3] == WIFI_IFACE:
            try:
                return {"available": True, "ssid": p[1] or None, "bssid": allowed_store.identifier(p[2])}
            except ValueError:
                return {"available": False, "ssid": None, "bssid": None}
    return {"available": True, "ssid": None, "bssid": None}


def connection_state():
    """Ethernet has display priority; distinguish unknown evidence from offline."""
    raw = _nmcli_read(["-t", "-f", "DEVICE,TYPE,STATE", "device", "status"], timeout=2)
    if raw is None:
        return {"type": None, "name": "Unknown", "available": False}
    station_status = None
    for line in raw.splitlines():
        p = _nmcli_split(line)
        if len(p) == 3 and p[1] == "ethernet" and p[2] == "connected":
            return {"type": "ethernet", "name": "Ethernet", "iface": p[0], "available": True}
        if len(p) == 3 and p[0] == WIFI_IFACE and p[1] == "wifi":
            station_status = p[2]
    station = station_snapshot()
    if (not station["available"] or station_status not in ("connected", "disconnected")
            or (station_status == "connected" and not station["ssid"])):
        return {"type": None, "name": "Unknown", "available": False, "station": station}
    if station["ssid"] and station_status == "connected":
        return {"type": "wifi", "name": station["ssid"], "iface": WIFI_IFACE,
                "available": True, "station": station}
    if station["ssid"]:
        return {"type": None, "name": "Unknown", "available": False, "station": station}
    return {"type": None, "name": "Offline", "available": True, "station": station}


def primary_ip(conn=None):
    """Report a validated LAN address on the interface actually selected."""
    conn = conn if conn is not None else connection_state()
    iface = conn.get("iface")
    if not conn.get("type") or not iface:
        return None
    raw = _nmcli_read(["-g", "IP4.ADDRESS", "device", "show", iface])
    if raw is None:
        return None
    for line in raw.splitlines():
        try:
            ip = ipaddress.ip_interface(line.strip()).ip
        except ValueError:
            continue
        if ip.version == 4 and not (ip.is_loopback or ip.is_unspecified or ip.is_link_local):
            return str(ip)
    return None


def wifi_active():
    """Compatibility tuple for existing consumers; no USB station selected."""
    station = station_snapshot()
    return station["ssid"], station["bssid"]


def known_wifi_profiles():
    """Read real SSIDs and optional BSSID pins, not human profile labels."""
    raw = _nmcli_read(["-t", "-f", "UUID,TYPE", "connection", "show"])
    if raw is None:
        return None
    profiles = []
    deadline = time.monotonic() + 6
    for line in raw.splitlines():
        if time.monotonic() > deadline:
            return None
        p = _nmcli_split(line)
        if len(p) != 2 or p[1] not in ("802-11-wireless", "wifi"):
            continue
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", p[0]):
            continue
        details = _nmcli_read(["-g", "802-11-wireless.ssid,802-11-wireless.bssid,connection.interface-name",
                               "connection", "show", "uuid", p[0]], timeout=2)
        if details is None:
            return None
        values = details.splitlines()
        if len(values) != 3:
            return None
        ssid, pin, iface = (_nmcli_split(v)[0] for v in values)
        # nmcli escapes colons in terse output; profile BSSID is a single value.
        if iface not in ("", "--", WIFI_IFACE) or not ssid:
            continue
        profiles.append({"ssid": ssid, "bssid": pin.upper() if pin not in ("", "--") else None})
    return profiles


def scan_wifi_simple(rescan=True, deduplicate=True):
    """Only the station interface; unavailable is distinct from a valid empty scan."""
    raw = _nmcli_read(["-t", "-f", "SSID,BSSID,SIGNAL,SECURITY", "device", "wifi", "list",
                       "ifname", WIFI_IFACE, "--rescan", "yes" if rescan else "no"],
                      timeout=20 if rescan else 4)
    if raw is None:
        return None
    best = {}
    malformed = False
    for line in raw.splitlines():
        p = _nmcli_split(line)
        if len(p) != 4:
            malformed = True
            continue
        ssid, bssid, signal, security = p
        if not ssid:
            continue
        try:
            bssid = allowed_store.identifier(bssid)
            sig = max(0, min(100, int(signal)))
        except ValueError:
            malformed = True
            continue
        identity = ssid if deduplicate else bssid
        if identity not in best or sig > best[identity]["signal"]:
            best[identity] = {"ssid": ssid, "bssid": bssid, "signal": sig,
                              "secure": bool(security and security != "--")}
    if raw.strip() and not best and malformed:
        return None
    return sorted(best.values(), key=lambda n: -n["signal"])


def bjorn_wifi_gate():
    """Whether Bjorn may start. Ethernet = implicit authorization (physical act).
    On Wi-Fi, allowed only if the connected SSID is in the whitelist (any band of
    that network). Returns (ok, message)."""
    conn = connection_state()
    if conn["type"] == "ethernet":
        return True, None
    if conn["type"] == "wifi":
        ssid_act, _ = wifi_active()
        if ssid_act and any(r.get("name") == ssid_act for r in load_whitelist()):
            return True, None
        return (False, "This Wi-Fi is not in your allowed networks. "
                       "Connect to an allowed network first.")
    return (False, "Not connected. Plug in Ethernet or join an allowed Wi-Fi first.")

def local_ip():
    """The Pi's first non-loopback IPv4, or None."""
    try:
        r = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=5)
    except Exception:
        return None
    for tok in r.stdout.split():
        if tok.count(".") == 3 and not tok.startswith("127."):
            return tok
    return None

def local_subnet():
    """The Pi's /24 subnet (e.g. 192.168.1.0/24), or None."""
    ip = local_ip()
    return ".".join(ip.split(".")[:3]) + ".0/24" if ip else None

def passerelle_ip():
    """Default gateway IP (the router), or None."""
    try:
        r = subprocess.run(["ip", "route"], capture_output=True, text=True, timeout=5)
    except Exception:
        return None
    m = re.search(r"default via ([\d.]+)", r.stdout)
    return m.group(1) if m else None

class SentryRows(list):
    """Existing list contract, with explicit availability metadata."""
    def __init__(self, rows=(), *, available=True, metadata_available=True, cache_token=None):
        super().__init__(rows)
        self.available = available
        self.metadata_available = metadata_available
        self.cache_token = cache_token


def scan_network():
    """LAN devices via nmap -sn (dedicated sudo script). IP, MAC, vendor."""
    try:
        r = subprocess.run(
            ["sudo", "-n", "/usr/local/bin/fennec-netscan"],
            capture_output=True, text=True, timeout=90,
        )
    except Exception:
        return SentryRows(available=False)
    if r.returncode != 0:
        return SentryRows(available=False)
    appareils, current = [], None
    for line in r.stdout.splitlines():
        m = re.search(r"Nmap scan report for (.+)", line)
        if m:
            target = m.group(1).strip()
            mip = re.search(r"\(([\d.]+)\)", target)
            ip = mip.group(1) if mip else target
            current = {"ip": ip, "mac": None, "vendor": None}
            appareils.append(current)
            continue
        mmac = re.search(r"MAC Address:\s*([0-9A-Fa-f:]{17})\s*(?:\((.*)\))?", line)
        if mmac and current is not None:
            current["mac"] = mmac.group(1).upper()
            v = (mmac.group(2) or "").strip()
            current["vendor"] = v or None
    return SentryRows(appareils)

def vigie_devices():
    """Enriched list for Sentry: type, 'mine', unknown; unknowns first."""
    mienne = local_ip()
    passerelle = passerelle_ip()
    global last_scan, last_scan_network, last_scan_token
    context = network_id()
    try:
        miens = set(load_mine())
        metadata_available = True
    except sentry_store.DataUnavailable:
        miens = set()
        metadata_available = False
    rows = scan_network()
    if not getattr(rows, "available", True):
        # Never pass a failed observation off as a valid cached scan.
        with _sentry_cache_lock:
            last_scan, last_scan_network, last_scan_token = {}, None, None
        return SentryRows(available=False)
    out = []
    for a in rows:
        pi = (a["ip"] == mienne)
        routeur = (a["ip"] == passerelle)
        mac = a["mac"]
        mien = (mac in miens)
        inconnu = not pi and not routeur and not mien
        try:
            name = custom_name(mac, rid=context)
        except sentry_store.DataUnavailable:
            name = None
            metadata_available = False
        out.append({
            "ip": a["ip"],
            "mac": mac,
            "name": name or a["vendor"] or ("This Pi" if pi else ("Router" if routeur else "Unknown device")),
            "type": "pi" if pi else ("router" if routeur else "device"),
            "pi": pi,
            "routeur": routeur,
            "mien": mien,
            "inconnu": inconnu,
        })
    # Unknowns first, then by IP (numeric order on the octets)
    def ip_key(d):
        try:
            return tuple(int(x) for x in d["ip"].split("."))
        except Exception:
            return (999,)
    def rank(d):
        if d["routeur"]:
            return 0
        if d["pi"]:
            return 1
        if d["mien"]:
            return 2
        return 3  # unknown, last
    out.sort(key=lambda d: (rank(d), ip_key(d)))
    # Do not make old or ambiguous observations eligible for another context.
    end_context = network_id()
    if end_context != context:
        with _sentry_cache_lock:
            last_scan, last_scan_network, last_scan_token = {}, None, None
        return SentryRows(available=False)
    if not metadata_available:
        for device in out:
            device["metadata_available"] = False
    with _sentry_cache_lock:
        if context is not None:
            last_scan = {d["ip"]: d.copy() for d in out}
            last_scan_network = context
            last_scan_token = secrets.token_urlsafe(16)
        else:
            last_scan, last_scan_network, last_scan_token = {}, None, None
        return SentryRows(out, metadata_available=metadata_available, cache_token=last_scan_token)


last_scan = {}
last_scan_network = None
last_scan_token = None
_watch_scope = None
_sentry_cache_lock = threading.RLock()


def vigie_cache_token():
    """Only reuse an existing snapshot in its confirmed current network."""
    with _sentry_cache_lock:
        if last_scan_token and last_scan_network is not None and network_id() == last_scan_network:
            return last_scan_token
        return None


def cached_vigie_device(ip, token=None):
    """Deny reuse if the existing cache cannot be attributed; never expand it."""
    with _sentry_cache_lock:
        current = vigie_cache_token()
        if current is None or (token is not None and token != current):
            return None
        device = last_scan.get(ip)
        if not device or not device.get("mac"):
            return None
        observed = arp_mac(ip)
        if observed is None or observed != device["mac"]:
            return None
        return dict(device, _cache_network=last_scan_network, _cache_token=current)


def vigie_context_matches(token):
    """The browser may only modify metadata from its current cached view."""
    return token is None or (bool(token) and token == vigie_cache_token())


def arp_mac(ip):
    """MAC of an IP from the ARP cache (without re-scanning), or None."""
    try:
        r = subprocess.run(["ip", "neigh", "show", ip],
                           capture_output=True, text=True, timeout=5)
        m = re.search(r"lladdr ([0-9a-f:]{17})", r.stdout, re.I)
        return m.group(1).upper() if r.returncode == 0 and m and re.fullmatch(
            r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}", m.group(1), re.I) else None
    except Exception:
        return None

NMAP_OUI = "/usr/share/nmap/nmap-mac-prefixes"
_oui_map = None

def vendor_from_mac(mac):
    """Vendor name for a MAC from nmap's OUI table, or None.

    Lets the device detail name a device even when the scan cache is cold
    (e.g. right after a Fennec restart), instead of falling back to Unknown."""
    global _oui_map
    if not mac:
        return None
    if _oui_map is None:
        _oui_map = {}
        try:
            with open(NMAP_OUI, encoding="utf-8", errors="replace") as f:
                for line in f:
                    if len(line) > 7 and not line.startswith("#"):
                        _oui_map[line[:6].upper()] = line[7:].strip()
        except OSError:
            pass
    return _oui_map.get(mac.upper().replace(":", "")[:6]) or None

def device_pour(ip):
    """Build a device detail for an IP, even outside the last scan."""
    mac = arp_mac(ip)
    pi = (ip == local_ip())
    routeur = (ip == passerelle_ip())
    mien = bool(mac) and mac in set(load_mine())
    vendor = vendor_from_mac(mac)
    try:
        custom = custom_name(mac, rid=network_id())
    except sentry_store.DataUnavailable:
        custom = None
    name = custom or ("This Pi" if pi else
                                ("Router" if routeur else (vendor or "Unknown device")))
    return {"ip": ip, "mac": mac, "vendor": vendor, "name": name,
            "type": "pi" if pi else ("router" if routeur else "device"),
            "pi": pi, "routeur": routeur, "mien": mien,
            "inconnu": not (pi or routeur or mien)}

def host_name(ip):
    """Reverse DNS de l'IP, ou None."""
    try:
        return socket.gethostbyaddr(ip)[0]
    except Exception:
        return None

PORTS_VIGIE = ("21,22,23,25,53,80,110,135,139,143,443,445,515,554,587,631,993,"
               "995,1723,3306,3389,5000,5357,5900,8000,8080,8443,9100,32400,"
               "37777,49152")

def scan_ports(ip):
    """Open TCP ports (targeted list, rootless connect scan, fast)."""
    if not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", ip or ""):
        return SentryRows(available=False)
    try:
        r = subprocess.run(
            ["nmap", "-sT", "-Pn", "-n", "-T4", "--max-retries", "1",
             "--host-timeout", "25s", "-p", PORTS_VIGIE, "--open", ip],
            capture_output=True, text=True, timeout=40,
        )
    except Exception:
        return SentryRows(available=False)
    if r.returncode != 0:
        return SentryRows(available=False)
    ports = []
    for line in r.stdout.splitlines():
        m = re.match(r"(\d+)/tcp\s+open\s+(\S+)", line.strip())
        if m:
            ports.append({"port": int(m.group(1)), "service": m.group(2)})
    return SentryRows(ports)

def guess_type(ports, vendor):
    """Guess the device type from the open ports, then the vendor."""
    svc = {p["port"] for p in ports}
    if 9100 in svc or 631 in svc:
        return "Printer"
    if 554 in svc or 8554 in svc or 37777 in svc:
        return "IP camera"
    if 445 in svc or 139 in svc:
        if 3389 in svc or 5357 in svc:
            return "Windows PC"
        return "File share / NAS"
    if 22 in svc:
        return "Linux / server"
    if 80 in svc or 443 in svc or 8080 in svc:
        return "Web device / IoT"
    v = (vendor or "").lower()
    if any(k in v for k in ["apple", "samsung", "xiaomi", "huawei", "google", "oneplus", "oppo"]):
        return "Phone / mobile"
    if "raspberry" in v:
        return "Raspberry Pi"
    return "Unknown"

# ---------- Sentry: network identity, custom names, traffic history ----------

def network_id():
    """Existing verified router identity; never reuse an ambiguous fallback."""
    pg = passerelle_ip()
    if pg:
        try:
            r = subprocess.run(["ip", "neigh", "show", pg],
                               capture_output=True, text=True, timeout=5)
            m = re.search(r"lladdr ([0-9a-f:]{17})", r.stdout, re.I)
            if r.returncode == 0 and m and re.fullmatch(
                    r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}", m.group(1), re.I):
                return m.group(1).upper()
        except Exception:
            pass
    return None

def custom_name(mac, *, rid=None):
    """Return only the already saved name from a verified network."""
    if not mac:
        return None
    if rid is None or network_id() != rid:
        return None
    noms, _ = sentry_store.load(NAMES_FILE, "names")
    return noms.get(rid, {}).get(mac.upper())


def set_name(mac, name):
    rid = network_id()
    if rid is None:
        raise sentry_store.DataUnavailable("Network identity unavailable")
    name = (name or "").strip()[:40]
    def change(noms):
        if network_id() != rid:
            raise sentry_store.DataUnavailable("Network identity changed")
        noms.setdefault(rid, {})
        if name:
            noms[rid][mac.upper()] = name
        else:
            noms[rid].pop(mac.upper(), None)
        return name or None
    return sentry_store.edit(NAMES_FILE, "names", change)


# Existing history, with serialized updates and revision-checked atomic writes.
_hist = None
_hist_revision = None
_hist_dirty = False
_hist_last = 0.0
_hist_lock = threading.RLock()


def _history_load():
    global _hist, _hist_revision
    with _hist_lock:
        if _hist is None:
            _hist, _hist_revision = sentry_store.load(HISTORY_FILE, "history")
        return _hist


def _history_flush(force=False):
    global _hist_dirty, _hist_last, _hist_revision
    with _hist_lock:
        if _hist is None or not _hist_dirty:
            return
        if not force and (time.time() - _hist_last) < 20:
            return
        _hist_revision = sentry_store.replace(HISTORY_FILE, "history", _hist, _hist_revision)
        _hist_dirty = False
        _hist_last = time.time()


def merge_traffic(mac, live, *, rid=None):
    """Existing history only; never attribute data to an unknown network."""
    global _hist_dirty
    if not mac or rid is None or network_id() != rid:
        raise sentry_store.DataUnavailable("Identity unavailable")
    with _hist_lock:
        h = _history_load()
        dev = h.get(rid, {}).get(mac.upper(), {})
        if live:
            dev = h.setdefault(rid, {}).setdefault(mac.upper(), {})
            for dom, ts in live.items():
                if dom not in dev or ts > dev[dom]:
                    dev[dom] = ts
                    _hist_dirty = True
        _history_flush()
        return dict(dev)


@app.route("/")
def home():
    # First-run onboarding on the touchscreen: if the Pi is offline, send the
    # kiosk straight to the Wi-Fi setup screen (unless skipped this boot). Only
    # on localhost, so remote web users are never forced into it.
    try:
        connection = connection_state()
        if (request.remote_addr in ("127.0.0.1", "::1")
                and connection["type"] is None
                and connection.get("available", True)
                and not session.get("wifi_setup_skipped")):
            return redirect(url_for("setup_wifi"))
        active_mode = app_state["active_mode"]
        # Sly runs in a thread, not a service: the dot follows the engine's real state.
        if active_mode == "cracking" and raton_engine.activity_observation() is False:
            active_mode = None
        vigie_status = vigie_monitor.activity_observation()
        if active_mode == "vigie" and vigie_status is False:
            active_mode = None
        # Adjust only the local display value. GET must not clear a shared selection.
        if active_mode == "scoutchi" and scoutchi_engine.is_active() is False:
            active_mode = None
        # Echo is a viewer, not a service — show how many networks are mapped.
        bssids = set()
        for c in read_handshakes():
            gp = os.path.join(HANDSHAKES_DIR, c["file"].replace(".pcap", ".gps.json"))
            if os.path.exists(gp):
                bssids.add(c["bssid"].upper())
        wd = load_wardrive()
        for b in wd:
            bssids.add(b.upper())
        n = len(bssids)
        echo_count = (f"{n / 1000:.1f}k" if n >= 1000 else str(n)) if getattr(wd, "available", True) else "—"
        crashed = refresh_crashed()
    except OSError:
        # Never pass a partial snapshot to the interactive view. Do not retry
        # operations, change lifecycle state or present an unavailable count as 0.
        return render_template("home.html", summary_unavailable=True, local=_is_local())
    return render_template("home.html", active=active_mode,
                           connection=connection, echo_count=echo_count,
                           crashed=crashed, vigie_status=vigie_status, local=_is_local())

HANDSHAKES_DIR = "/etc/pwnagotchi/handshakes"

_hs_cache = {}

def capture_has_handshake(file):
    """Whether a capture holds a handshake, cached per file (mtime+size)."""
    path = os.path.join(HANDSHAKES_DIR, file)
    try:
        st = os.stat(path)
        key = (st.st_mtime, st.st_size)
    except OSError:
        return False
    hit = _hs_cache.get(path)
    if hit and hit[0] == key:
        return hit[1]
    val = raton_engine.a_un_handshake(path)
    _hs_cache[path] = (key, val)
    return val

def read_handshakes():
    captures = {}
    try:
        files = os.listdir(HANDSHAKES_DIR)
    except OSError:
        return []
    # Several files can share one BSSID (e.g. a stale small capture and the real
    # full one). Process largest first so the file with the actual handshake wins.
    def _size(f):
        try:
            return os.path.getsize(os.path.join(HANDSHAKES_DIR, f))
        except OSError:
            return 0
    for f in sorted(files, key=_size, reverse=True):
        if not f.endswith(".pcap"):
            continue
        base = f[:-5]
        if "_" not in base:
            continue
        name, _, raw = base.rpartition("_")
        raw = raw.lower()
        if len(raw) != 12 or not all(c in "0123456789abcdef" for c in raw):
            continue
        bssid = ":".join(raw[i:i+2] for i in range(0, 12, 2)).upper()
        if bssid not in captures:
            captures[bssid] = {"name": name.strip("-_"), "bssid": bssid, "file": f}
    return sorted(captures.values(), key=lambda c: c["name"].lower())

def direct_scan():
    try:
        res = subprocess.run(
            ["nmcli", "-t", "-f", "SSID,SIGNAL,BSSID", "dev", "wifi", "list", "--rescan", "yes"],
            capture_output=True, text=True, timeout=25
        )
    except Exception:
        raise power_store.Unavailable("Scan not confirmed") from None
    if res.returncode != 0:
        raise power_store.Unavailable("Scan not confirmed")
    networks = {}
    for line in res.stdout.splitlines():
        fields = re.split(r"(?<!\\):", line)
        if len(fields) < 3:
            continue
        ssid = fields[0].replace("\\:", ":").strip()
        signal = fields[1].strip()
        bssid = fields[2].replace("\\:", ":").upper().strip()
        if not bssid or bssid in networks:
            continue
        try:
            dbm = int(signal) // 2 - 100
        except ValueError:
            dbm = None
        networks[bssid] = {"name": ssid or "(hidden)", "bssid": bssid, "signal": dbm}
    if res.stdout.strip() and not networks:
        raise power_store.Unavailable("Scan results not confirmed")
    return sorted(networks.values(), key=lambda r: -(r["signal"] if r["signal"] is not None else -999))

@app.route("/mode/<name>")
def mode(name):
    if name not in MODES:
        abort(404)

    if name == "cracking":
        e = raton_engine.crack_state
        if e.get("active"):
            capture = next((c for c in read_handshakes()
                            if c["bssid"] == e.get("bssid")), None)
            if capture:
                return render_template("crack_result.html", c=capture)
        seen = {r["bssid"] for r in load_whitelist()}
        captures = read_handshakes()
        wd_up = {k.upper(): v for k, v in load_wardrive().items()}
        try:
            verdicts = raton_engine.load_verdicts()
        except Exception:
            verdicts = {}
        for cap in captures:
            # Only check for a handshake on allowed networks (the only ones that
            # show a Test button), to avoid useless scans.
            cap["handshake"] = cap["bssid"] in seen and capture_has_handshake(cap["file"])
            # WPS seen for this BSSID (recorded by the wardrive logger).
            w = wd_up.get(cap["bssid"].upper())
            cap["wps"] = bool(w and w.get("wps"))
            # Sly's own stored outcome for this network, so a tested capture is
            # flagged (cracked = weak key found, robust = survived all stages).
            cap["verdict"] = (verdicts.get(cap["bssid"].upper()) or {}).get("result")
        # Testable captures first (allowed + handshake), then allowed without a
        # handshake, then locked ones; alphabetical within each group.
        captures.sort(key=lambda c: (
            0 if c["handshake"] else (1 if c["bssid"] in seen else 2),
            c["name"].lower(),
        ))
        # The WPS attack needs a monitor-capable adapter.
        wps_ok = detect_monitor_iface() is not None
        return render_template("cracking.html", captures=captures, seen=seen, wps_ok=wps_ok)

    if name == "bjorn":
        active = is_active("bjorn")
        # A passive GET must never assume ownership of an activity.
        selected = app_state["active_mode"] == "bjorn"
        # Just after Start the service is "activating" and its web UI isn't up
        # yet, so show a "starting" view that waits for readiness instead of the
        # pre-start screen (which forced a manual home-and-back).
        starting = (selected and not active
                    and not _is_failed("bjorn"))
        hote = request.host.split(":")[0]
        url_iframe = f"http://{hote}:8000/"
        conn = connection_state()
        reseau_scan = {"type": conn["type"], "name": conn["name"],
                       "sous_reseau": local_subnet()}
        return render_template("mode.html", key=name, info=MODES[name], active=active,
                               starting=starting, bjorn_selected=selected,
                               bjorn_conflict=active and not selected,
                               url_ui=None, url_iframe=url_iframe,
                               reseau_scan=reseau_scan, err=request.args.get("err"))
    if name == "mirage":
        active = is_active("fennec-mirage")
        states = mirage_observations()
        ap_state = states.get("fennec-mirage.service")
        deauth_state = states.get("fennec-mirage-deauth.service")
        uncertain = (ap_state != ("busy" if active else "idle")
                     or deauth_state not in ("busy", "idle")
                     or (not active and deauth_state != "idle"))
        cible = None
        try:
            with open("/tmp/fennec-mirage-target", encoding="utf-8") as f:
                cible = f.readline().strip() or None
        except OSError:
            pass
        observed_meta = mirage_metadata()
        meta = observed_meta or {}
        deauth_active = is_active("fennec-mirage-deauth")
        uncertain = uncertain or deauth_state != ("busy" if deauth_active else "idle")
        if active and not uncertain:
            app_state["active_mode"] = "mirage"
        ap_iface = current_mirage_ap_iface()
        second = monitor_iface_except(ap_iface)
        # WPA3 with PMF blocks deauthentication, so the action is not offered.
        deauth_wpa3 = not deauth_possible(meta.get("security"), meta.get("pmf"))
        deauth_avail = active and not uncertain and observed_meta is not None and bool(second) and not deauth_wpa3
        nets = load_whitelist()
        by_bssid, by_ssid = all_securities()
        for r in nets:
            e = by_bssid.get((r.get("bssid") or "").upper()) or by_ssid.get(r.get("name"))
            if e:
                r["security"] = e.get("security") or None
                r["deauthable"] = deauth_possible(e.get("security"), e.get("pmf"))
            else:
                r["security"] = None
                r["deauthable"] = None
        return render_template("mirage.html", key=name, info=MODES[name],
                               active=active, networks=nets, cible=cible,
                               security=meta.get("security"),
                               deauth_active=deauth_active, deauth_avail=deauth_avail,
                               deauth_wpa3=deauth_wpa3, uncertain=uncertain,
                               metadata_unknown=observed_meta is None,
                               err=request.args.get("err"),
                               portal=mirage_portal_info())
    active = (app_state["active_mode"] == name)
    return render_template("mode.html", key=name, info=MODES[name], active=active,
                           url_ui=None, url_iframe=None)

@app.route("/toggle/<name>")
def toggle(name):
    if name not in MODES:
        return redirect(url_for("home"))
    if name == "bjorn" and request.args.get("intent") == "stop":
        # Explicit stop can never fall through to the existing start path.
        # Preserve a different application's selection.
        stop(name)
        if app_state["active_mode"] == name:
            app_state["active_mode"] = None
        log_event(name, "info", MODULE_LABEL.get(name, name) + " stopped")
        return redirect(url_for("mode", name=name))
    current = app_state["active_mode"]
    if name == "bjorn" and current != name:
        ok, msg = bjorn_wifi_gate()
        if not ok:
            return redirect(url_for("mode", name="bjorn", err=msg))
    if vigie_monitor.monitor_state["active"]:   # existing transition, after validation
        vigie_monitor.stop()
    if current == "vigie":
        current = None
    if current == name:
        stop(name)
        app_state["active_mode"] = None
        log_event(name, "info", MODULE_LABEL.get(name, name) + " stopped")
    else:
        if current:
            stop(current)
            log_event(current, "info", MODULE_LABEL.get(current, current) + " stopped")
        acknowledged = start(name)
        if name == "bjorn" and acknowledged is not True:
            # Do not claim a new selection or a successful start on uncertain results.
            # No extra start/stop calls, retries, or changes to the admission policy.
            log_event(name, "warn", "Bjorn start not confirmed")
            return redirect(url_for("mode", name=name, err="Bjorn start not confirmed."))
        app_state["active_mode"] = name
        _failed_seen.discard(name)
        log_event(name, "info", MODULE_LABEL.get(name, name) + " started")
    return redirect(url_for("mode", name=name))


@app.route("/bjorn/ready")
def bjorn_ready():
    # Bjorn is ready once its service is active AND its web UI answers on :8000.
    ready = is_active("bjorn")
    if ready:
        s = socket.socket()
        s.settimeout(0.5)
        try:
            s.connect(("127.0.0.1", 8000))
        except OSError:
            ready = False
        finally:
            s.close()
    return jsonify(ready=ready)


def _human_bytes(size):
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def mirage_observations():
    units = ("fennec-mirage.service", "fennec-mirage-deauth.service")
    return read_unit_states(units)


def mirage_portal_locked():
    # Lock the portal only while a unit is actually running (busy). A failed or
    # stopped AP reads as "unknown"/"idle" and is not serving the page, so
    # editing it then is safe and must not be blocked.
    states = mirage_observations()
    return any(states.get(unit) == "busy" for unit in
               ("fennec-mirage.service", "fennec-mirage-deauth.service"))


def _mirage_cgroup_empty(unit, control_group):
    """Check recursive cgroup occupancy, including descendants/subgroups."""
    if unit not in ("fennec-mirage.service", "fennec-mirage-deauth.service"):
        return False
    expected = "/system.slice/" + unit
    if control_group not in ("", expected):
        return False
    path = "/sys/fs/cgroup" + expected
    try:
        # A missing unit cgroup is meaningful only on the expected v2 mount.
        os.stat("/sys/fs/cgroup/cgroup.controllers")
        os.stat("/sys/fs/cgroup/system.slice")
        try:
            with open(path + "/cgroup.events", encoding="ascii") as f:
                populated = [line.split() for line in f if line.startswith("populated ")]
            return populated == [["populated", "0"]]
        except FileNotFoundError:
            if control_group:
                return False
            try:
                os.stat(path)
            except FileNotFoundError:
                return True
            return False
    except (OSError, UnicodeError):
        return False


def _mirage_reset_failed_after_stop(unit):
    """Recover only a failed Mirage unit after an acknowledged explicit Stop.

    Keep the global admission policy unchanged. No reset of active/unknown
    units, no start, and no reset if cgroup/process evidence is incomplete.
    """
    if (unit not in ("fennec-mirage.service", "fennec-mirage-deauth.service")
            or not has_request_context()
            or not getattr(g, "activity_transition_held", False)
            or not getattr(g, "activity_stop_only", False)):
        return False
    reason = "unverified"
    try:
        fields = ("Id", "LoadState", "ActiveState", "SubState", "MainPID", "ControlPID",
                  "ControlGroup", "TasksCurrent", "KillMode", "Slice")
        query = ["systemctl", "show", "--no-pager"]
        for field in fields:
            query.extend(("-p", field))
        result = subprocess.run(query + ["--", unit], capture_output=True, text=True,
                                timeout=3, check=False)
        if result.returncode != 0:
            return False
        values = {}
        for line in result.stdout.splitlines():
            key, sep, value = line.partition("=")
            if not sep or key not in fields or key in values:
                return False
            values[key] = value
        if set(values) != set(fields) or values["Id"] != unit:
            return False
        if values["LoadState"] != "loaded" or values["ActiveState"] != "failed":
            return False
        if (values["SubState"] != "failed" or values["MainPID"] != "0"
                or values["ControlPID"] != "0" or values["TasksCurrent"] not in ("0", "[not set]")
                or values["KillMode"] != "control-group" or values["Slice"] != "system.slice"
                or not _mirage_cgroup_empty(unit, values["ControlGroup"])):
            reason = "failed-unit-not-empty-or-unknown"
            return False
        ack = subprocess.run(["sudo", "-n", "/usr/bin/systemctl", "reset-failed", unit],
                             capture_output=True, timeout=5, check=False)
        if ack.returncode != 0:
            reason = "reset-refused"
            return False
        confirmed = read_unit_states((unit,)).get(unit) == "idle"
        reason = "idle-confirmed" if confirmed else "reset-unconfirmed"
        return confirmed
    except (OSError, subprocess.SubprocessError, AttributeError, TypeError, ValueError):
        reason = "observation-unavailable"
        return False
    finally:
        print("Mirage stop recovery: unit=%s result=%s" % (unit, reason), flush=True)


def mirage_metadata():
    """Untrusted optional metadata: malformed records are not valid evidence."""
    try:
        with open("/tmp/fennec-mirage-meta.json", encoding="utf-8") as f:
            value = json.load(f)
        if not isinstance(value, dict):
            return None
        if any(value.get(key) is not None and not isinstance(value[key], str)
               for key in ("bssid", "security", "pmf")):
            return None
        return value
    except (OSError, ValueError, UnicodeError):
        return None


def mirage_read_response(payload, status=200):
    response = jsonify(payload)
    response.headers["Cache-Control"] = "no-store"
    return response, status


def mirage_portal_info():
    """Small read-only summary of the portal currently served by Mirage."""
    meta = {}
    try:
        with open(MIRAGE_PORTAL_META, encoding="utf-8") as f:
            meta = json.load(f)
    except (OSError, ValueError):
        pass

    count = 0
    total = 0
    try:
        for root, _dirs, files in os.walk(MIRAGE_PORTAL_DIR):
            for name in files:
                path = os.path.join(root, name)
                try:
                    if os.path.isfile(path):
                        count += 1
                        total += os.path.getsize(path)
                except OSError:
                    pass
    except OSError:
        pass

    installed = os.path.isfile(os.path.join(MIRAGE_PORTAL_DIR, "index.html"))
    meta = meta if isinstance(meta, dict) else {}
    kind, label, slug = (meta.get(k) if isinstance(meta.get(k), str) else None
                         for k in ("kind", "label", "slug"))
    if kind == "builtin" and slug in MIRAGE_PORTAL_LABELS:
        label = MIRAGE_PORTAL_LABELS[slug]
    if not label:
        label = "Default portal" if installed else "Portal not installed"
    if not kind:
        kind = "default" if installed else "missing"
    return {
        "label": label,
        "kind": kind,
        "slug": slug,
        "files": count,
        "bytes": total,
        "size": _human_bytes(total),
        "installed": installed,
    }


def mirage_portal_catalog(active_slug=None):
    """Built-in themes with on-disk availability and which one is active."""
    items = []
    for p in MIRAGE_PORTAL_CATALOG:
        index = os.path.join(MIRAGE_PORTAL_LIBRARY, p["slug"], "index.html")
        items.append({
            "slug": p["slug"],
            "name": p["name"],
            "lang": p["lang"],
            "available": os.path.isfile(index),
            "active": p["slug"] == active_slug,
        })
    return items


@app.route("/mirage/portal")
def mirage_portal_page():
    portal = mirage_portal_info()
    return render_template(
        "mirage_portal.html",
        portal=portal,
        library=mirage_portal_catalog(portal.get("slug")),
        active=mirage_portal_locked(),
        ok=request.args.get("ok"),
        err=request.args.get("err"),
    )


@app.route("/mirage/portal/apply/<slug>", methods=["POST"])
def mirage_portal_apply(slug):
    if is_active("fennec-mirage") or mirage_portal_locked():
        return redirect(url_for("mirage_portal_page",
                                err="Stop Mirage before changing the portal."))
    if slug not in MIRAGE_PORTAL_LABELS:
        return redirect(url_for("mirage_portal_page", err="Unknown portal."))
    try:
        res = subprocess.run(
            ["sudo", "-n", "/usr/local/bin/fennec-mirage-portal-manage", "apply", slug],
            capture_output=True, text=True, timeout=30)
        if res.returncode != 0:
            msg = (res.stderr or res.stdout or "Could not apply portal.").strip()
            return redirect(url_for("mirage_portal_page", err=msg[:180]))
    except Exception as exc:
        return redirect(url_for("mirage_portal_page", err=str(exc)[:180]))
    return redirect(url_for("mirage_portal_page",
                            ok="Portal set to " + MIRAGE_PORTAL_LABELS[slug] + "."))


@app.route("/mirage/portal/upload", methods=["POST"])
def mirage_portal_upload():
    if is_active("fennec-mirage") or mirage_portal_locked():
        return redirect(url_for("mirage_portal_page",
                                err="Stop Mirage before replacing the portal."))

    upload = request.files.get("portal")
    if not upload or not upload.filename:
        return redirect(url_for("mirage_portal_page", err="Choose a ZIP file first."))
    if not upload.filename.lower().endswith(".zip"):
        return redirect(url_for("mirage_portal_page", err="Portal must be a ZIP archive."))
    if request.content_length and request.content_length > MIRAGE_PORTAL_MAX_UPLOAD + 1024 * 1024:
        return redirect(url_for("mirage_portal_page", err="Portal archive is too large."))

    try:
        upload.save(MIRAGE_PORTAL_UPLOAD)
        if os.path.getsize(MIRAGE_PORTAL_UPLOAD) > MIRAGE_PORTAL_MAX_UPLOAD:
            raise ValueError("Portal archive is too large.")
        r = subprocess.run(
            ["sudo", "-n", "/usr/local/bin/fennec-mirage-portal-manage", "install"],
            capture_output=True, text=True, timeout=30,
        )
        if r.returncode != 0:
            msg = (r.stderr or r.stdout or "Portal installation failed.").strip()
            return redirect(url_for("mirage_portal_page", err=msg[:180]))
    except Exception as exc:
        return redirect(url_for("mirage_portal_page", err=str(exc)[:180]))
    finally:
        try:
            os.remove(MIRAGE_PORTAL_UPLOAD)
        except OSError:
            pass

    return redirect(url_for("mirage_portal_page", ok="Portal replaced."))


@app.route("/mirage/portal/reset", methods=["POST"])
def mirage_portal_reset():
    if is_active("fennec-mirage") or mirage_portal_locked():
        return redirect(url_for("mirage_portal_page",
                                err="Stop Mirage before restoring the portal."))
    try:
        r = subprocess.run(
            ["sudo", "-n", "/usr/local/bin/fennec-mirage-portal-manage", "reset"],
            capture_output=True, text=True, timeout=20,
        )
        if r.returncode != 0:
            msg = (r.stderr or r.stdout or "Portal restore failed.").strip()
            return redirect(url_for("mirage_portal_page", err=msg[:180]))
    except Exception as exc:
        return redirect(url_for("mirage_portal_page", err=str(exc)[:180]))
    return redirect(url_for("mirage_portal_page", ok="Default portal restored."))


@app.route("/mirage/portal/preview")
def mirage_portal_preview():
    return render_template("mirage_portal_preview.html",
                           portal=mirage_portal_info())


def mirage_preview_headers(response, prefix):
    """The preview is untrusted content, not part of the launcher origin."""
    # Limit CSP source syntax to a valid HTTP(S) host. Ignore unsafe Host values.
    from urllib.parse import urlsplit
    source = "'none'"
    try:
        origin = urlsplit(request.host_url)
        if (origin.scheme in ("http", "https")
                and re.fullmatch(r"[A-Za-z0-9.\-:\[\]]+", origin.netloc)):
            source = origin.scheme + "://" + origin.netloc + prefix
    except ValueError:
        pass
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src " + (source + " data:" if source != "'none'" else source) + "; "
        "script-src 'none'; connect-src 'none'; form-action 'none'; "
        "object-src 'none'; base-uri 'none'; frame-src 'none'; "
        "frame-ancestors 'self'; sandbox;"
    )
    return response


@app.route("/mirage/portal/content/")
@app.route("/mirage/portal/content/<path:relpath>")
def mirage_portal_content(relpath="index.html"):
    """Read-only preview. Scripts, forms and network calls are disabled by CSP."""
    if not mirage_portal_info()["installed"]:
        abort(404)
    response = send_from_directory(MIRAGE_PORTAL_DIR, relpath)
    return mirage_preview_headers(response, "/mirage/portal/content/")


@app.route("/mirage/portal/preview/<slug>")
def mirage_portal_preview_builtin(slug):
    if slug not in MIRAGE_PORTAL_LABELS:
        abort(404)
    return render_template(
        "mirage_portal_preview.html",
        portal={"label": MIRAGE_PORTAL_LABELS[slug]},
        preview_src="/mirage/portal/library/" + slug + "/index.html",
    )


@app.route("/mirage/portal/library/<slug>/")
@app.route("/mirage/portal/library/<slug>/<path:relpath>")
def mirage_portal_library_content(slug, relpath="index.html"):
    """Read-only preview of a built-in theme. Scripts and forms disabled by CSP."""
    if slug not in MIRAGE_PORTAL_LABELS:
        abort(404)
    directory = os.path.join(MIRAGE_PORTAL_LIBRARY, slug)
    if not os.path.isfile(os.path.join(directory, "index.html")):
        abort(404)
    response = send_from_directory(directory, relpath)
    return mirage_preview_headers(response, "/mirage/portal/library/" + slug + "/")


@app.route("/mirage/portal/template.zip")
def mirage_portal_template():
    """Download a ready-to-edit portal (the working default) as a starter ZIP."""
    import io
    import zipfile
    src = "/opt/fennec-mirage/default-portal"
    if not os.path.isfile(os.path.join(src, "index.html")):
        src = os.path.join(MIRAGE_PORTAL_LIBRARY, "default-en")
    if not os.path.isfile(os.path.join(src, "index.html")):
        abort(404)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, _dirs, files in os.walk(src):
            for name in files:
                full = os.path.join(root, name)
                zf.write(full, os.path.relpath(full, src))
    buf.seek(0)
    return send_file(buf, mimetype="application/zip",
                     as_attachment=True, download_name="fennec-portal-template.zip")


@app.route("/mirage/start/<bssid>")
def mirage_start(bssid):
    # Gate : Mirage ne peut cloner qu'un reseau de la whitelist.
    net = next((r for r in load_whitelist()
                if r["bssid"].upper() == bssid.upper()), None)
    if not net:
        return redirect(url_for("mode", name="mirage"))
    # Resolve the target's security, channel and PMF before starting the AP.
    sec, chan, pmf = resolve_target(net.get("bssid") or "", net.get("name") or "")
    chan_str = str(chan) if chan else ""
    # The AP launcher reads the SSID then its channel from this file.
    with open("/tmp/fennec-mirage-target", "w", encoding="utf-8") as f:
        f.write((net.get("name") or "") + "\n")
        f.write(chan_str + "\n")
    # Keep the same target metadata for deauthentication gating.
    with open("/tmp/fennec-mirage-meta.json", "w", encoding="utf-8") as f:
        json.dump({"bssid": net["bssid"], "security": sec, "chan": chan_str,
                   "pmf": pmf}, f)
    if vigie_monitor.monitor_state["active"]:
        vigie_monitor.stop()
    if raton_engine.crack_state.get("active"):
        raton_engine.stop(wait_timeout=2.0)
    current = app_state["active_mode"]
    if current in SERVICES and current != "mirage":
        stop(current)
    _systemctl("stop", "fennec-mirage")
    _systemctl("start", "fennec-mirage")
    app_state["active_mode"] = "mirage"
    return redirect(url_for("mode", name="mirage"))

@app.route("/mirage/stop")
def mirage_stop():
    deauth_ok = _systemctl("stop", "fennec-mirage-deauth")
    ap_ok = _systemctl("stop", "fennec-mirage")
    if deauth_ok and ap_ok and mirage_portal_locked():
        # Both requested stop commands succeeded, but a failed unit may
        # remain sticky in systemd. Recover only the individually verified unit.
        states = mirage_observations()
        for unit in ("fennec-mirage-deauth.service", "fennec-mirage.service"):
            if states.get(unit) == "unknown":
                _mirage_reset_failed_after_stop(unit)
    if not (deauth_ok and ap_ok) or mirage_portal_locked():
        return redirect(url_for("mode", name="mirage", err="stop_unconfirmed"))
    _activity_transition.confirm_stop("mirage", _activity_states())
    if app_state["active_mode"] == "mirage":
        app_state["active_mode"] = None
    return redirect(url_for("mode", name="mirage"))

def mirage_hs_filename(ssid, bssid):
    """Sly-compatible capture name: <ssid>_<bssid12hex>.pcap (None if no BSSID)."""
    raw = re.sub(r"[^0-9a-fA-F]", "", bssid or "").lower()
    if len(raw) != 12:
        return None
    name = re.sub(r"[^A-Za-z0-9-]", "", ssid or "") or "mirage"
    return "%s_%s.pcap" % (name, raw)


@app.route("/mirage/deauth/start")
def mirage_deauth_start():
    # Require a second free monitor interface and a target that allows deauthentication.
    iface = monitor_iface_except(current_mirage_ap_iface())
    if not iface:
        return redirect(url_for("mode", name="mirage"))
    meta = mirage_metadata()
    if meta is None:
        return redirect(url_for("mode", name="mirage", err="metadata_unknown"))
    if not deauth_possible(meta.get("security"), meta.get("pmf")):
        return redirect(url_for("mode", name="mirage"))
    # The deauth also forces the target's clients to reconnect, which yields a
    # 4-way handshake. bettercap writes it to Sly's handshake folder for offline
    # cracking. The filename matches what Sly expects (<ssid>_<bssid>.pcap).
    ssid = ""
    try:
        with open("/tmp/fennec-mirage-target", encoding="utf-8") as f:
            ssid = f.readline().strip()
    except OSError:
        pass
    hs_name = mirage_hs_filename(ssid, meta.get("bssid"))
    hs_path = os.path.join(HANDSHAKES_DIR, hs_name) if hs_name else ""
    with open("/tmp/fennec-mirage-deauth", "w", encoding="utf-8") as f:
        f.write((iface or "") + "\n")
        f.write((meta.get("bssid") or "") + "\n")
        f.write((meta.get("chan") or "") + "\n")
        f.write(hs_path + "\n")
    _systemctl("start", "fennec-mirage-deauth")
    return redirect(url_for("mode", name="mirage"))

@app.route("/mirage/deauth/stop")
def mirage_deauth_stop():
    if not _systemctl("stop", "fennec-mirage-deauth"):
        return redirect(url_for("mode", name="mirage", err="deauth_stop_unconfirmed"))
    unit = "fennec-mirage-deauth.service"
    if mirage_observations().get(unit) == "unknown":
        _mirage_reset_failed_after_stop(unit)
    if mirage_observations().get(unit) != "idle":
        return redirect(url_for("mode", name="mirage", err="deauth_stop_unconfirmed"))
    _activity_transition.confirm_stop("mirage", _activity_states())
    return redirect(url_for("mode", name="mirage"))

@app.route("/mirage/handshake")
def mirage_handshake():
    """Whether a crackable handshake has been captured for the current target."""
    ssid = ""
    try:
        with open("/tmp/fennec-mirage-target", encoding="utf-8") as f:
            ssid = f.readline().strip()
    except (OSError, UnicodeError):
        pass
    meta = mirage_metadata()
    if not ssid or meta is None:
        return mirage_read_response({"error": "Status unavailable"}, 503)
    fname = mirage_hs_filename(ssid, meta.get("bssid"))
    if not fname:
        return mirage_read_response({"error": "Status unavailable"}, 503)
    path = os.path.join(HANDSHAKES_DIR, fname)
    captured = os.path.isfile(path) and capture_has_handshake(fname)
    return mirage_read_response({"captured": bool(captured)})

@app.route("/mirage/clients")
def mirage_clients():
    # Clients connectes au faux AP, lus depuis les baux dnsmasq.
    clients = []
    try:
        with open("/tmp/fennec-mirage/leases", encoding="utf-8") as f:
            for line in f:
                p = line.split()
                if len(p) >= 4:
                    clients.append({"mac": p[1], "ip": p[2],
                                    "name": "" if p[3] == "*" else p[3]})
    except (OSError, UnicodeError):
        return mirage_read_response({"error": "Status unavailable"}, 503)
    return mirage_read_response(clients)

@app.route("/mirage/credentials")
def mirage_credentials():
    """Captures for the network currently being cloned, not every network ever seen."""
    import sqlite3
    # The ESSID being cloned right now; each capture is tagged with it.
    essid = None
    try:
        with open("/tmp/fennec-mirage-target", encoding="utf-8") as f:
            essid = f.readline().strip() or None
    except (OSError, UnicodeError):
        pass
    if not essid:
        return mirage_read_response({"error": "Status unavailable"}, 503)
    credentials = []
    conn = None
    try:
        conn = sqlite3.connect("file:/opt/fennec-mirage/credentials.db?mode=ro", uri=True)
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, timestamp, username, password FROM credentials "
            "WHERE essid = ? ORDER BY id DESC LIMIT 10", (essid,)
        )
        rows = cursor.fetchall()
        for row in rows:
            credentials.append({
                "id": row[0],
                "timestamp": row[1],
                "username": row[2] or "",
                "password": row[3] or ""
            })
    except (sqlite3.Error, OSError, TypeError, IndexError, UnicodeError):
        return mirage_read_response({"error": "Status unavailable"}, 503)
    finally:
        if conn is not None:
            conn.close()
    return mirage_read_response(credentials)

@app.route("/cracking/test/<bssid>")
def crack_test(bssid):
    autorises = {r["bssid"] for r in load_whitelist()}
    if bssid not in autorises:
        return redirect(url_for("mode", name="cracking"))
    capture = next((c for c in read_handshakes() if c["bssid"] == bssid), None)
    if not capture:
        return redirect(url_for("mode", name="cracking"))
    if _activity_states().get("cracking") != "idle":
        abort(409, description="Sly activity is not confirmed idle.")
    # Sly takes over: stop the running modes (Bjorn / Sentry)
    if is_active("bjorn"):
        stop("bjorn")
    if vigie_monitor.monitor_state["active"]:
        vigie_monitor.stop()
    _require_activity_idle("cracking")
    app_state["active_mode"] = "cracking"
    app_state["network"] = capture["name"]
    pcap = os.path.join(HANDSHAKES_DIR, capture["file"])
    raton_engine.launch(pcap, bssid, capture["name"])
    _sly_logged["bssid"] = None
    sly_history_event("local", "start")
    return render_template("crack_result.html", c=capture)

@app.route("/cracking/export/<bssid>")
def crack_export(bssid):
    autorises = {r["bssid"] for r in load_whitelist()}
    if bssid not in autorises:
        return jsonify({"ok": False, "error": "Network not in allowed list"})
    capture = next((c for c in read_handshakes() if c["bssid"] == bssid), None)
    if not capture:
        return jsonify({"ok": False, "error": "No handshake for this network"})
    pcap = os.path.join(HANDSHAKES_DIR, capture["file"])
    output = "/tmp/raton_export_" + bssid.replace(":", "") + ".hc22000"
    try:
        subprocess.run(
            ["hcxpcapngtool", "-o", output, pcap],
            capture_output=True, text=True, timeout=30,
        )
    except Exception as ex:
        return jsonify({"ok": False, "error": "Conversion failed: " + str(ex)})
    try:
        with open(output) as f:
            hash_hc = f.read().strip()
    except OSError:
        hash_hc = ""
    if not hash_hc:
        return jsonify({"ok": False, "error": "No crackable handshake in this capture"})
    file = os.path.basename(output)
    profile = raton_engine.profile_for_essid(capture["name"])
    fmt = (profile or {}).get("format") or {}
    mask = fmt.get("mask", "")
    if profile and profile.get("algo") == "mask" and "?" in mask:
        command = "cd ~/Downloads && hashcat -m 22000 " + file + " -a 3 " + mask
        type_attaque = "mask"
    else:
        command = ("cd ~/Downloads && hashcat -m 22000 " + file
                    + " /usr/share/wordlists/rockyou.txt"
                    + " -r /usr/share/hashcat/rules/best64.rule")
        type_attaque = "wordlist"
    return jsonify({
        "ok": True,
        "file": file,
        "hash": hash_hc,
        "command": command,
        "download": "/cracking/download/" + bssid,
        "type": type_attaque,
    })

@app.route("/cracking/download/<bssid>")
def crack_download(bssid):
    autorises = {r["bssid"] for r in load_whitelist()}
    if bssid not in autorises:
        abort(404)
    output = "/tmp/raton_export_" + bssid.replace(":", "") + ".hc22000"
    if not (os.path.exists(output) and os.path.getsize(output) > 0):
        capture = next((c for c in read_handshakes() if c["bssid"] == bssid), None)
        if not capture:
            abort(404)
        pcap = os.path.join(HANDSHAKES_DIR, capture["file"])
        try:
            subprocess.run(["hcxpcapngtool", "-o", output, pcap],
                           capture_output=True, text=True, timeout=30)
        except Exception:
            abort(404)
    if not (os.path.exists(output) and os.path.getsize(output) > 0):
        abort(404)
    from flask import send_file
    return send_file(output, as_attachment=True,
                     download_name=os.path.basename(output),
                     mimetype="text/plain")

@app.route("/cracking/gpu/<bssid>")
def crack_gpu(bssid):
    capture = next((c for c in read_handshakes() if c["bssid"] == bssid), None)
    name = capture["name"] if capture else bssid
    return render_template("crack_gpu.html", bssid=bssid, name=name)

@app.route("/cracking/state")
def crack_status():
    e = raton_engine.crack_state
    if e.get("found") and e.get("key") and not e.get("saved"):
        with _whitelist_lock:
            networks = load_whitelist()
            for r in networks:
                if r["bssid"] == e.get("bssid"):
                    r["key"] = e["key"]
                    break
            save_whitelist(networks)
        e["saved"] = True
    observed = raton_engine.activity_observation()
    snapshot = dict(e)
    snapshot["active"] = observed
    snapshot["finished"] = observed is False and bool(e.get("finished") or e.get("stopped"))
    snapshot["stop_pending"] = bool(e.get("stopped") and observed is not False)
    # Presentation only: an active process is not proof of progress. Timed
    # and indeterminate views already use a different display contract.
    progress, diagnostic = _sly_progress.observe(
        active=observed, finished=snapshot["finished"], stop_pending=snapshot["stop_pending"],
        determinate=not (snapshot.get("time_gauge") or snapshot.get("streaming")),
        phase=snapshot.get("stage_num"), count=snapshot.get("tested"),
    )
    snapshot["progress_observation"] = progress
    if diagnostic:
        # Fixed, deduplicated categories only; no target, candidate or result.
        print("Sly progress diagnostic: " + diagnostic, flush=True)
    # A recorded stop or an incomplete result is never a robustness verdict.
    if observed is False:
        sly_history_event("local", "end")
    if snapshot["finished"] and _sly_logged["bssid"] != e.get("bssid"):
        _sly_logged["bssid"] = e.get("bssid")
        net = e.get("network") or e.get("bssid") or "?"
        suffix = " (" + str(net) + ")"
        if e.get("stopped"):
            log_event("cracking", "info", "Sly: test stopped" + suffix)
        elif e.get("no_handshake"):
            log_event("cracking", "warn", "Sly: no usable handshake" + suffix)
        elif e.get("found") and e.get("key"):
            log_event("cracking", "info", "Sly: key found" + suffix)
        else:
            log_event("cracking", "info", "Sly: no conclusive result" + suffix)
    return sly_private_response(snapshot)

@app.route("/cracking/wps/<bssid>")
def wps_start(bssid):
    # WPS pixie-dust (reaver) sur une cible autorisee. Gate : whitelist + carte monitor.
    net = next((r for r in load_whitelist()
                if r["bssid"].upper() == bssid.upper()), None)
    iface = detect_monitor_iface()
    if not net or not iface:
        return redirect(url_for("mode", name="cracking"))
    if _activity_states().get("cracking") != "idle":
        abort(409, description="Sly activity is not confirmed idle.")
    w = {k.upper(): v for k, v in load_wardrive().items()}.get(bssid.upper()) or {}
    chan = w.get("channel") or ""
    with open("/tmp/fennec-wps-target", "w", encoding="utf-8") as f:
        f.write("%s\n%s\n%s\n" % (iface, bssid, chan))
    try:
        os.remove("/tmp/fennec-wps-result.json")
    except OSError:
        pass
    _systemctl("stop", "fennec-wps")
    if _systemctl("start", "fennec-wps"):
        sly_history_event("wps", "start")
    return render_template("wps.html", bssid=bssid, name=net.get("name") or bssid)

@app.route("/cracking/wps/state")
def wps_state():
    active = wps_observation()
    res = {}
    try:
        with open("/tmp/fennec-wps-result.json", encoding="utf-8") as f:
            res = json.load(f)
            if not isinstance(res, dict):
                res = {}
    except (OSError, ValueError):
        pass
    log = ""
    try:
        with open("/tmp/fennec-wps.log", encoding="utf-8") as f:
            raw = f.read()
        skip = ("Reaver v", "Copyright", "Tactical Network", "cheffner",
                "WiFi Protected Setup Attack Tool")
        kept = [ln for ln in raw.splitlines() if not any(s in ln for s in skip)]
        log = "\n".join(kept).strip()[-1600:]
    except OSError:
        pass
    # On success, write the recovered key into the whitelist once.
    if res.get("status") == "found" and res.get("psk"):
        with _whitelist_lock:
            nets = load_whitelist()
            for r in nets:
                if r["bssid"].upper() == str(res.get("bssid", "")).upper() and r.get("key") != res["psk"]:
                    r["key"] = res["psk"]
                    save_whitelist(nets)
                    break
    if active is False:
        sly_history_event("wps", "end")
    return sly_private_response(dict(active=active, status=res.get("status"),
                                     psk=res.get("psk"), log=log))

@app.route("/cracking/wps/stop")
def wps_stop():
    if _systemctl("stop", "fennec-wps") and wps_observation() is False:
        sly_history_event("wps", "end")
        return redirect(url_for("mode", name="cracking"))
    sly_history_event("wps", "uncertain")
    return redirect(url_for("mode", name="cracking", err="wps_stop"))

@app.route("/cracking/stop")
def crack_stop():
    before = raton_engine.stop_observation()
    acknowledged = raton_engine.stop(wait_timeout=2.0) is True
    after = raton_engine.stop_observation()
    print("Sly stop diagnostic: " + json.dumps(
        {"before": before, "after": after, "acknowledged": acknowledged},
        sort_keys=True), flush=True)
    if acknowledged:
        states = _activity_states()
        _activity_transition.confirm_stop("cracking", states)
        sly_history_event("local", "end")
        # A local stop acknowledgement is not proof that every associated
        # service is idle. Preserve the existing owner-wide guard.
        return jsonify({"ok": True, "owner_idle": states.get("cracking") == "idle"})
    sly_history_event("local", "uncertain")
    return jsonify({"ok": False}), 503

WARDRIVE_FILE = "/etc/pwnagotchi/wardrive.json"

class WardriveSnapshot(dict):
    """Dict-compatible existing reader with explicit read availability."""
    def __init__(self, data=None, *, available):
        super().__init__(data or {})
        self.available = available


def load_wardrive():
    try:
        with open(WARDRIVE_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
            if isinstance(d, dict) and all(isinstance(v, dict) for v in d.values()):
                return WardriveSnapshot(d, available=True)
    except (OSError, ValueError):
        pass
    return WardriveSnapshot(available=False)


def _bettercap_creds():
    user = pw = ""
    try:
        with open("/etc/pwnagotchi/pwnagotchi-auto.cap", encoding="utf-8") as f:
            for line in f:
                m = re.match(r"\s*set\s+api\.rest\.username\s+(\S+)", line)
                if m:
                    user = m.group(1)
                m = re.match(r"\s*set\s+api\.rest\.password\s+(\S+)", line)
                if m:
                    pw = m.group(1)
    except OSError:
        pass
    return user, pw


@app.route("/gps")
def gps_state():
    # Live GPS status read from bettercap (up while Scoutchi runs, which carries
    # the bettercap REST API on the same port), so the Echo can show a fix
    # indicator on the device — no SSH needed in the car.
    import base64
    user, pw = _bettercap_creds()
    try:
        auth = base64.b64encode(f"{user}:{pw}".encode()).decode()
        req = urllib.request.Request(
            "http://127.0.0.1:8081/api/session",
            headers={"Authorization": "Basic " + auth})
        with urllib.request.urlopen(req, timeout=3) as r:
            g = json.load(r).get("gps") or {}
        if "NumSatellites" not in g or "FixQuality" not in g:
            return jsonify(ok=False)
        sats, fix = int(g["NumSatellites"]), str(g["FixQuality"])
        if sats < 0 or not fix.isdecimal():
            return jsonify(ok=False)
        return jsonify(ok=True, sats=sats, fix=fix)
    except Exception:
        return jsonify(ok=False)  # bettercap/Scoutchi not running


def _risk_level(enc, wps):
    # Colour only on concrete, observed facts (no guessing a weak factory key
    # from the name — unreliable). Real crackability is decided by Raton, whose
    # verdict overrides this in map_view. "unknown" with no observed encryption,
    # "crit" open/WEP, "high" WPS enabled, "low" otherwise.
    if not enc:
        return "unknown"
    e = enc.upper()
    if e in ("OPEN", "NONE") or "WEP" in e:
        return "crit"
    if wps:
        return "high"
    return "low"


@app.route("/map")
def map_view():
    try:
        seen = {r["bssid"].upper() for r in load_whitelist()}
        whitelist_available = True
    except allowed_store.Unavailable:
        # Passive observations remain readable when the separate register fails.
        seen = set()
        whitelist_available = False
    wd = load_wardrive()
    source_available = getattr(wd, "available", True)
    wd_up = {k.upper(): v for k, v in wd.items()}  # for enc/wps lookup by BSSID
    try:
        verdicts = raton_engine.load_verdicts()
    except Exception:
        verdicts = {}

    def risk_for(key, enc, wps, essid, handshake):
        # A real Raton verdict wins over the heuristic (truth for audited boxes).
        v = verdicts.get(key)
        if v:
            return "crit" if v.get("result") == "cracked" else "low"
        # A captured handshake means the network is WPA/WPA2-PSK.
        if handshake and not enc:
            enc = "WPA2"
        return _risk_level(enc, wps)
    pts = {}  # keyed by uppercase BSSID so handshake and wardrive points dedup
    sans_position = 0
    # Handshake points (orange, or green if whitelisted) — take precedence.
    for c in read_handshakes():
        gps_path = os.path.join(HANDSHAKES_DIR, c["file"].replace(".pcap", ".gps.json"))
        try:
            with open(gps_path, "r", encoding="utf-8") as f:
                g = json.load(f)
            lat, lon = g.get("Latitude"), g.get("Longitude")
        except (FileNotFoundError, json.JSONDecodeError):
            lat = lon = None
        if lat and lon:
            key = c["bssid"].upper()
            w = wd_up.get(key, {})
            pts[key] = {
                "name": c["name"],
                "bssid": c["bssid"],
                "lat": lat,
                "lon": lon,
                "autorise": key in seen,
                "handshake": True,
                "risk": risk_for(key, w.get("enc"), w.get("wps"), c["name"], True),
                "verdict": (verdicts.get(key) or {}).get("result"),
            }
        else:
            sans_position += 1
    # Wardrive points (grey): every AP seen with a GPS fix, no handshake needed.
    # Their lat/lon is the signal-weighted centroid = estimated AP position.
    for bssid, w in wd.items():
        key = bssid.upper()
        if key in pts:
            continue  # already plotted via its handshake
        lat, lon = w.get("lat"), w.get("lon")
        if lat and lon:
            pts[key] = {
                "name": w.get("name") or bssid,
                "bssid": bssid,
                "lat": lat,
                "lon": lon,
                "autorise": key in seen,
                "handshake": False,
                "risk": risk_for(key, w.get("enc"), w.get("wps"), w.get("name"), False),
                "verdict": (verdicts.get(key) or {}).get("result"),
            }
    log_echo_health(len(wd) if source_available else "unavailable", sans_position)
    return render_template("map.html", points=list(pts.values()),
                           sans_position=sans_position,
                           source_available=source_available,
                           whitelist_available=whitelist_available)


# ---------- Offline map tiles ----------
# Fennec serves OSM tiles from a local cache so the map works with no internet
# (nomadic use). A requested tile is served from disk if cached; otherwise, when
# online, it is fetched from OSM, saved, and served; offline and uncached, a
# neutral placeholder is returned. Public-area prefetch is disabled.

TILES_DIR = os.path.join(BASE, "tiles")
import base64 as _b64
_TILE_PLACEHOLDER = _b64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGO4//gFAAVPAqtspm6mAAAAAElFTkSuQmCC"
)


def fetch_osm_tile(z, x, y):
    url = f"https://tile.openstreetmap.org/{z}/{x}/{y}.png"
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "Fennec/1.0 (personal pentest console)"})
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.read()
    except Exception:
        return None


@app.route("/tiles/<int:z>/<int:x>/<int:y>.png")
def tile(z, x, y):
    path = os.path.join(TILES_DIR, str(z), str(x), f"{y}.png")
    if os.path.exists(path):
        return send_file(path, mimetype="image/png")
    data = fetch_osm_tile(z, x, y)
    if data:
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(data)
        except OSError:
            pass
        return Response(data, mimetype="image/png")
    return Response(_TILE_PLACEHOLDER, mimetype="image/png")


_tiles_dl = {"active": False, "done": 0, "total": 0, "failures": 0}


def _deg2tile(lat, lon, z):
    import math
    n = 2 ** z
    xt = int((lon + 180.0) / 360.0 * n)
    yt = int((1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n)
    return xt, yt


def _download_area(tiles):
    _tiles_dl.update({"active": True, "done": 0, "total": len(tiles), "failures": 0})
    for (z, x, y) in tiles:
        path = os.path.join(TILES_DIR, str(z), str(x), f"{y}.png")
        if not os.path.exists(path):
            data = fetch_osm_tile(z, x, y)
            if data:
                try:
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    with open(path, "wb") as f:
                        f.write(data)
                except OSError:
                    _tiles_dl["failures"] += 1
                time.sleep(0.05)  # be gentle on the OSM tile servers
            else:
                _tiles_dl["failures"] += 1
        _tiles_dl["done"] += 1
    _tiles_dl["active"] = False


@app.route("/tiles/save", methods=["POST"])
def tiles_save():
    if _tiles_dl["active"]:
        return jsonify(error="A download is already running"), 409
    try:
        south = float(request.form["south"]); west = float(request.form["west"])
        north = float(request.form["north"]); east = float(request.form["east"])
        zmin = int(request.form.get("zmin", 13)); zmax = int(request.form.get("zmax", 16))
    except (KeyError, ValueError):
        return jsonify(error="Bad bounds"), 400
    tiles = []
    for z in range(zmin, zmax + 1):
        x1, y1 = _deg2tile(north, west, z)
        x2, y2 = _deg2tile(south, east, z)
        for x in range(min(x1, x2), max(x1, x2) + 1):
            for y in range(min(y1, y2), max(y1, y2) + 1):
                tiles.append((z, x, y))
    CAP = 1500
    if len(tiles) > CAP:
        return jsonify(error=f"Too many tiles ({len(tiles)}). Zoom in first.",
                       count=len(tiles)), 400
    threading.Thread(target=_download_area, args=(tiles,), daemon=True).start()
    return jsonify(total=len(tiles))


@app.route("/tiles/status")
def tiles_status():
    return jsonify(_tiles_dl)


# ---------- Connection ----------

# ---------- Normal station connection management ----------

_NETWORK_MESSAGES = {
    "connected": "Connection confirmed.",
    "disconnected": "Wi-Fi disconnected.",
    "unknown": "Network status unavailable.",
    "invalid": "Select a valid network.",
    "unlisted": "Network is no longer in Allowed networks.",
    "register": "Allowed networks unavailable. The current connection can still be managed.",
    "busy": "An activity is running or its state is unconfirmed. Stop it explicitly before changing Wi-Fi.",
    "failed": "Connection change not confirmed. No existing profile was intentionally removed.",
    "restored": "Connection change failed. NetworkManager restored its previous configuration.",
    "uncertain": "Connection change or restoration not confirmed. Check the local screen.",
    "helper": "Network helper requires an update. No connection change was attempted.",
    "stop_recovered": "Pending stops confirmed. You can retry the connection separately.",
    "stop_pending": "A stop remains unconfirmed. No connection change was attempted.",
}


def _network_idle():
    states = _activity_states()
    return not _activity_transition.has_pending and all(states.get(owner) == "idle" for owner in OWNER_UNITS)


def _network_redirect(page, code):
    return redirect(url_for(page, notice=code), code=303)


def _network_helper(bssid=None, ssid=None, key=""):
    """Never place a key in argv, URLs, diagnostic output or logs."""
    helper = "/usr/local/bin/fennec-wifi-connect"
    try:
        protocol = subprocess.run(["sudo", "-n", helper, "--protocol"],
                                  capture_output=True, text=True, timeout=5)
        if protocol.returncode != 0 or protocol.stdout.strip() != "fennec-network-v2":
            return "helper"
        if bssid is None:
            args = ["sudo", "-n", "/usr/local/bin/fennec-wifi-disconnect"]
            payload = ""
        else:
            args = ["sudo", "-n", helper]
            payload = json.dumps({"bssid": bssid, "ssid": ssid, "key": key}, ensure_ascii=False)
        r = subprocess.run(args, input=payload, capture_output=True, text=True, timeout=115)
    except (OSError, subprocess.SubprocessError, ValueError):
        return "uncertain"
    if r.returncode == 0:
        return "disconnected" if bssid is None else "connected"
    return {1: "failed", 2: "restored", 3: "uncertain"}.get(r.returncode, "uncertain")


@app.route("/connection")
def connection():
    conn = connection_state()
    station = conn.get("station") or station_snapshot()
    ssid_act, bssid_act = station["ssid"], station["bssid"]
    profiles = known_wifi_profiles()
    nearby = scan_wifi_simple(rescan=False, deduplicate=False)
    observed = {n["bssid"]: n["ssid"] for n in nearby or []}
    try:
        saved = load_whitelist()
        available = True
    except allowed_store.Unavailable:
        saved = []
        available = False
    networks = []
    for row in saved:
        bssid = row["bssid"]
        ssid = observed.get(bssid) or row.get("ssid") or row.get("name")
        connected = bool(conn.get("available", True) and station["available"] and bssid_act and bssid_act == bssid)
        known = any((p["bssid"] == bssid or (not p["bssid"] and p["ssid"] == ssid))
                    for p in profiles or [])
        networks.append({"name": row.get("name") or ssid or bssid, "bssid": bssid,
                         "ssid": ssid, "connected": connected,
                         "connectable": bool(row.get("key")) or known})
    current = {"name": ssid_act, "bssid": bssid_act} if ssid_act else None
    networks.sort(key=lambda r: (0 if r["connected"] else 1 if r["connectable"] else 2,
                                 r["name"].lower()))
    return render_template("connection.html", networks=networks, current=current, conn=conn,
                           station=station, available=available, profiles_available=profiles is not None,
                           err=_NETWORK_MESSAGES.get(request.args.get("notice")),
                           allowed_token=_allowed_token(),
                           pending_recovery=_is_local() and _activity_transition.has_pending)


@app.route("/connection/recover", methods=["POST"])
def connection_recover():
    """Local, explicit stop-only recovery; never try a new activity or Wi-Fi."""
    if not _is_local():
        abort(403)
    _check_allowed_token()
    if not getattr(g, 'activity_transition_held', False):
        abort(503)
    for owner in _activity_transition.pending_owners():
        if owner not in OWNER_UNITS:
            continue
        acknowledged = True
        # The existing in-process cancellation paths are separate from units.
        if owner == "cracking":
            acknowledged = raton_engine.stop() is True
        elif owner == "vigie":
            acknowledged = vigie_monitor.stop() is True
        for service in reversed(OWNER_UNITS[owner]):
            # Only known local units. Do not clear the reservation part-way
            # through a group of stop requests.
            if _systemctl("stop", service.removesuffix(".service"), confirm=False) is not True:
                acknowledged = False
        if acknowledged:
            _activity_transition.confirm_stop(owner, _activity_states())
    return _network_redirect("connection", "stop_recovered" if _network_idle() else "stop_pending")


@app.route("/connection/to/<bssid>", methods=["POST"])
def connection_to(bssid):
    _check_allowed_token()
    if not _network_idle():
        return _network_redirect("connection", "busy")
    try:
        ident = allowed_store.identifier(bssid)
        target = next((r for r in load_whitelist() if r["bssid"] == ident), None)
    except ValueError:
        return _network_redirect("connection", "invalid")
    except allowed_store.Unavailable:
        return _network_redirect("connection", "register")
    if not target:
        return _network_redirect("connection", "unlisted")
    # The helper resolves the selected BSSID to the actual station SSID. A
    # user-assigned display label never determines which network is joined.
    return _network_redirect("connection", _network_helper(ident, None, target.get("key") or ""))


@app.route("/connection/stop", methods=["POST"])
def connection_stop():
    _check_allowed_token()
    if not _network_idle():
        return _network_redirect("connection", "busy")
    return _network_redirect("connection", _network_helper())


@app.route("/connection/state")
def connection_state_json():
    return jsonify(connection_state())


# ---------- First-run Wi-Fi onboarding ----------

@app.route("/setup/wifi")
def setup_wifi():
    # A fresh station scan may interrupt the radio. Share the existing
    # transition lock, but fall back to cached observations when busy.
    rescan = False
    if _activity_transition.acquire():
        try:
            rescan = _network_idle() and not request.args.get("notice")
            networks = scan_wifi_simple(rescan=rescan)
        finally:
            _activity_transition.release()
    else:
        networks = scan_wifi_simple(rescan=False)
    return render_template("setup_wifi.html", networks=networks or [],
                           scan_available=networks is not None, scan_deferred=not rescan,
                           conn=connection_state(), err=_NETWORK_MESSAGES.get(request.args.get("notice")),
                           allowed_token=_allowed_token())


@app.route("/setup/wifi/connect", methods=["POST"])
def setup_wifi_connect():
    _check_allowed_token()
    if not _network_idle():
        return _network_redirect("setup_wifi", "busy")
    ssid = request.form.get("ssid", "")
    key = request.form.get("key", "")
    try:
        bssid = allowed_store.identifier(request.form.get("bssid"))
        if not 1 <= len(ssid.encode("utf-8")) <= 32 or "\0" in ssid or len(key) > 1024 or "\0" in key:
            raise ValueError()
    except ValueError:
        return _network_redirect("setup_wifi", "invalid")
    outcome = _network_helper(bssid, ssid, key)
    if outcome != "connected":
        return _network_redirect("setup_wifi", outcome)
    session.pop("wifi_setup_skipped", None)
    return redirect(url_for("setup_done"), code=303)


@app.route("/setup/done")
def setup_done():
    conn = connection_state()
    try:
        user = pwd.getpwuid(os.geteuid()).pw_name
    except (KeyError, OSError):
        user = "your-user"
    return render_template("setup_done.html", conn=conn, ip=primary_ip(conn), user=user)


@app.route("/setup/wifi/skip")
def setup_wifi_skip():
    session["wifi_setup_skipped"] = True
    return redirect(url_for("home"))

# ---------- Sentry ----------

@app.route("/hugin")
def hugin_page():
    return render_template("hugin.html",
                           machines=hugin.read_machines(),
                           stats=hugin.read_stats())

@app.route("/hugin/machine/<mac>")
def hugin_machine(mac):
    m = hugin.get_machine(mac)
    if not m:
        return redirect(url_for("hugin_page"))
    return render_template("hugin_machine.html", m=m)

@app.route("/hugin/msf")
def hugin_msf_page():
    cfg = hugin_msf.load_config()
    return render_template("hugin_msf.html", cfg=cfg, subnet=local_subnet(),
                           default_port=hugin_msf.DEFAULT_PORT,
                           err=request.args.get("err"))

@app.route("/hugin/msf/scan")
def hugin_msf_scan():
    return jsonify({"hosts": hugin_msf.detect(local_subnet())})

@app.route("/hugin/msf/state")
def hugin_msf_state():
    return jsonify(hugin_msf.state())

@app.route("/hugin/msf/connect", methods=["POST"])
def hugin_msf_connect():
    host = request.form.get("host", "").strip()
    port = request.form.get("port", "").strip() or hugin_msf.DEFAULT_PORT
    password = request.form.get("password", "").strip()
    if not host or not password:
        return redirect(url_for("hugin_msf_page", err="Host and password are required."))
    res = hugin_msf.connect(host, port, password)
    if not res.get("connected"):
        log_event("hugin", "warn", "Metasploit RPC unreachable (" + host + ")")
        return redirect(url_for("hugin_msf_page",
                                err=res.get("error") or "Connection failed.", host=host))
    log_event("hugin", "info", "Metasploit RPC connected (" + host + ")")
    return redirect(url_for("hugin_msf_page"))

@app.route("/hugin/msf/disconnect")
def hugin_msf_disconnect():
    hugin_msf.clear_config()
    return redirect(url_for("hugin_msf_page"))

@app.route("/hugin/plan")
def hugin_plan():
    module = request.args.get("module", "")
    ip = request.args.get("ip", "")
    cve = request.args.get("cve", "")
    port = request.args.get("port", "")
    if not hugin.module_known(module):
        abort(404)
    machine = next((m for m in hugin.read_machines() if m["ip"] == ip), None)
    if not machine:
        abort(404)
    rc = hugin.build_rc(module, ip, machine.get("hostname", ""), cve, port)
    if request.args.get("dl") == "1":
        from flask import Response
        fname = module.replace("/", "_") + ".rc"
        return Response(rc, mimetype="text/plain",
                        headers={"Content-Disposition": f'attachment; filename="{fname}"'})
    return render_template("hugin_plan.html", module=module, ip=ip, cve=cve, rc=rc)

@app.route("/hugin/run", methods=["POST"])
def hugin_run():
    module = request.form.get("module", "")
    ip = request.form.get("ip", "")
    cve = request.form.get("cve", "")
    port = request.form.get("port", "")
    if not hugin.module_known(module):
        return jsonify({"status": "error", "error": "Unknown module."})
    machine = next((m for m in hugin.read_machines() if m["ip"] == ip), None)
    if not machine:
        return jsonify({"status": "error", "error": "Unknown target."})
    opts = {"RHOSTS": ip}
    if port:
        opts["RPORT"] = port
    res = hugin_msf.run_module(module, opts)
    hugin_msf.log_run({
        "ts": time.strftime("%Y-%m-%d %H:%M"),
        "ip": ip, "hostname": machine.get("hostname", ""),
        "module": module, "cve": cve,
        "status": res.get("status"), "session": res.get("session"),
        "error": res.get("error", ""),
    })
    return jsonify(res)

@app.route("/hugin/sessions")
def hugin_sessions():
    return jsonify(hugin_msf.list_sessions())

@app.route("/hugin/session/run", methods=["POST"])
def hugin_session_run():
    sid = request.form.get("sid", "")
    cmd = request.form.get("cmd", "").strip()
    if not sid or not cmd:
        return jsonify({"ok": False, "error": "Missing session or command."})
    return jsonify(hugin_msf.session_run(sid, cmd))

@app.route("/hugin/activity")
def hugin_activity():
    return render_template("hugin_activity.html", runs=hugin_msf.read_runs())

@app.route("/hugin/files")
def hugin_files():
    return render_template("hugin_files.html", groups=hugin.list_files())

@app.route("/hugin/file")
def hugin_file():
    path = hugin.safe_output_path(request.args.get("path", ""))
    if not path:
        abort(404)
    if request.args.get("dl") == "1":
        from flask import send_file
        return send_file(path, as_attachment=True,
                         download_name=os.path.basename(path))
    name = os.path.basename(path)
    text_format = hugin.is_text(name)
    content, truncated = (hugin.read_text(path) if text_format
                          else (None, False))
    return render_template("hugin_file.html", name=name,
                           rel=request.args.get("path", ""),
                           content=content, truncated=truncated,
                           preview_unavailable=text_format and content is None)

@app.route("/vigie")
def vigie():
    return render_template("vigie.html", cache_token=vigie_cache_token())

@app.route("/vigie/data")
def vigie_data():
    _require_activity_idle("vigie", reserve=False)
    appareils = vigie_devices()
    if not appareils.available:
        return jsonify({"available": False, "error": "Device scan unavailable."}), 503
    inconnus = sum(1 for a in appareils if a["inconnu"])
    return jsonify({"available": True, "appareils": appareils, "total": len(appareils),
                    "inconnus": inconnus, "metadata_available": appareils.metadata_available,
                    "cache_token": appareils.cache_token})

def _vigie_edit_mine(mac, mine):
    if not vigie_context_matches(request.args.get("context")):
        return jsonify({"ok": False, "error": "Device context unavailable."}), 409
    mac = mac.upper()
    def change(ids):
        if mine and mac not in ids:
            ids.append(mac)
        elif not mine:
            ids[:] = [i for i in ids if i.upper() != mac]
    try:
        sentry_store.edit(MINE_FILE, "mine", change)
    except sentry_store.DataUnavailable:
        return jsonify({"ok": False, "error": "Device change not confirmed."}), 503
    return jsonify({"ok": True})

@app.route("/vigie/mine/<mac>")
def vigie_mine(mac):
    return _vigie_edit_mine(mac, True)

@app.route("/vigie/notmine/<mac>")
def vigie_notmine(mac):
    return _vigie_edit_mine(mac, False)

@app.route("/vigie/device/<ip>")
def vigie_device(ip):
    if not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", ip):
        return redirect(url_for("vigie"))
    token = request.args.get("context")
    d = cached_vigie_device(ip, token)
    available = d is not None
    if not available:
        d = {"ip": ip, "mac": None, "vendor": None, "name": "Device identity unavailable",
             "pi": False, "routeur": False, "mien": False}
    return render_template("vigie_detail.html", d=d, identity_available=available,
                           cache_token=d["_cache_token"] if available else None)

@app.route("/vigie/ports/<ip>")
def vigie_ports(ip):
    if not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", ip):
        return jsonify({"available": False}), 400
    _require_activity_idle("vigie", reserve=False)
    d = cached_vigie_device(ip, request.args.get("context"))
    if d is None:
        return jsonify({"available": False, "error": "Device identity unavailable."}), 409
    ports = scan_ports(ip)
    if not getattr(ports, "available", True):
        return jsonify({"available": False, "error": "Port scan unavailable."}), 503
    return jsonify({"available": True, "ports": ports,
                    "type": guess_type(ports, d.get("vendor")),
                    "hote": host_name(ip)})

@app.route("/vigie/monitor/start")
def vigie_monitor_start():
    global _watch_scope
    # Existing takeover and admission order; no new start or retry.
    if app_state["active_mode"] in SERVICES:
        stop(app_state["active_mode"])
    if raton_engine.crack_state.get("active"):
        raton_engine.stop()
    ip = local_ip()
    prefix = ".".join(ip.split(".")[:3]) + "." if ip else None
    _require_activity_idle("vigie")
    was_active = vigie_monitor.activity_observation() is True
    # Restrict later attribution to the already confirmed context; no new
    # collection or association is performed here.
    scope = None
    with _sentry_cache_lock:
        if not was_active and vigie_cache_token() is not None:
            scope = (last_scan_network, {key: d.get("mac") for key, d in last_scan.items()})
    ok = vigie_monitor.start(prefix)
    observed = vigie_monitor.activity_observation()
    if ok is True and observed is True:
        if not was_active:
            _watch_scope = scope
        app_state["active_mode"] = "vigie"
        log_event("vigie", "info", "Watch process observed running")
        return jsonify({"ok": True, "active": True})
    log_event("vigie", "warn", "Watch start not confirmed")
    return jsonify({"ok": False, "active": observed, "error": "Watch start not confirmed."}), 503

@app.route("/vigie/monitor/stop")
def vigie_monitor_stop():
    stopped = vigie_monitor.stop()
    if stopped is not True or vigie_monitor.activity_observation() is not False:
        log_event("vigie", "warn", "Watch stop not confirmed")
        return jsonify({"ok": False, "active": None, "error": "Watch stop not confirmed."}), 503
    _activity_transition.confirm_stop("vigie", _activity_states())
    if app_state["active_mode"] == "vigie":
        app_state["active_mode"] = None
        log_event("vigie", "info", "Watch process stop observed")
    try:
        _history_flush(force=True)
    except sentry_store.DataUnavailable:
        log_event("vigie", "warn", "History write not confirmed")
        return jsonify({"ok": True, "active": False, "history_saved": False,
                        "error": "Watch stopped; history write not confirmed."})
    return jsonify({"ok": True, "active": False, "history_saved": True})

@app.route("/vigie/monitor/data")
def vigie_monitor_data():
    return jsonify(vigie_monitor.snapshot())

@app.route("/vigie/monitor/force")
def vigie_monitor_force():
    observed = vigie_monitor.activity_observation()
    if observed is not True:
        return jsonify({"ok": False, "active": observed, "force": None,
                        "error": "Watch state not confirmed."}), 409
    _require_activity_idle("vigie")
    force = vigie_monitor.force_dns(request.args.get("on") == "1")
    if force is None:
        log_event("vigie", "warn", "DNS setting change not confirmed")
        return jsonify({"ok": False, "active": vigie_monitor.activity_observation(),
                        "force": None, "error": "DNS setting change not confirmed."}), 503
    return jsonify({"ok": True, "active": vigie_monitor.activity_observation(), "force": force})

@app.route("/vigie/traffic/<ip>")
def vigie_traffic(ip):
    observed = vigie_monitor.activity_observation()
    if not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", ip):
        return jsonify({"available": False, "active": observed}), 400
    d = cached_vigie_device(ip, request.args.get("context"))
    if d is None:
        return jsonify({"available": False, "active": observed,
                        "error": "Device identity unavailable."}), 409
    mac = d["mac"]
    rid = d["_cache_network"]
    # Only keep associations that were already possible at Watch start AND
    # whose existing identity is still confirmed. Do not broaden matches.
    scope_ok = (_watch_scope is not None and _watch_scope[0] == rid
                and _watch_scope[1].get(ip) == mac)
    live, vpn = {}, None
    if scope_ok and observed is not None:
        hote = (host_name(ip) or "").lower().rstrip(".")
        keys = [c for c in (ip, hote) if c]
        live = vigie_monitor.timestamps(keys)
        vpn = vigie_monitor.vpn_info(keys)
    if vigie_cache_token() != d["_cache_token"]:
        return jsonify({"available": False, "active": observed,
                        "error": "Device identity unavailable."}), 409
    try:
        dom_ts = merge_traffic(mac, live, rid=rid)
    except sentry_store.DataUnavailable:
        return jsonify({"available": False, "active": observed,
                        "error": "History unavailable or write not confirmed."}), 503
    items = sorted(dom_ts.items(), key=lambda kv: kv[1], reverse=True)
    return jsonify({
        "available": True, "active": observed,
        "live_available": scope_ok and observed is not None,
        "vpn": vpn,
        "domains": [{"d": dom, "t": ts} for dom, ts in items],
    })

@app.route("/vigie/rename/<mac>", methods=["POST"])
def vigie_rename(mac):
    if not vigie_context_matches(request.args.get("context")):
        return jsonify({"ok": False, "error": "Device context unavailable."}), 409
    try:
        name = set_name(mac, request.form.get("name", ""))
    except sentry_store.DataUnavailable:
        return jsonify({"ok": False, "error": "Name change not confirmed."}), 503
    return jsonify({"ok": True, "name": name})

# ---------- Mole (drop-box LAN credential capture) ----------

@app.route("/mole")
def mole():
    return render_template("mole.html", snap=mole_engine.snapshot(),
                           conn=connection_state(), err=request.args.get("err"))

def _mole_stop_confirmed(kind, stop_action):
    if not has_request_context() or not getattr(g, "activity_transition_held", False):
        return False
    if stop_action() is not True or mole_engine.activity_observation().get(kind) != "idle":
        log_event("mole", "warn", "Mole stop not confirmed")
        return False
    _activity_transition.confirm_stop("mole", _activity_states())
    log_event("mole", "info", "Mole " + kind + " stopped")
    return True


def _mole_request_check(kind, stop, peer):
    intent = request.args.get("intent")
    state = mole_engine.activity_observation()
    if intent == "stop":
        # Explicit stop never falls through to a start, including stale pages.
        if state.get(kind) == "idle" and not _activity_transition.is_pending("mole"):
            return redirect(url_for("mole"))
        ok = _mole_stop_confirmed(kind, stop)
        return redirect(url_for("mole", err=None if ok else "stop"))
    if (intent != "start" or state.get(kind) != "idle" or
            state.get("worker", {}).get("running") is not False or
            state.get(peer) not in ("idle", "busy")):
        return redirect(url_for("mole", err="state"))
    return None


def _mole_peer_check(kind, peer, peer_stop):
    state = mole_engine.activity_observation()
    if (state.get(kind) != "idle" or state.get(peer) not in ("idle", "busy") or
            state.get("worker", {}).get("running") is not False):
        return redirect(url_for("mole", err="state"))
    # The existing peer stop is allowed; its result must be acknowledged.
    if state.get(peer) == "busy":
        if not _mole_stop_confirmed(peer, peer_stop):
            return redirect(url_for("mole", err="stop"))
    state = mole_engine.activity_observation()
    if (state.get(kind) != "idle" or state.get(peer) != "idle" or
            state.get("worker", {}).get("running") is not False):
        return redirect(url_for("mole", err="state"))
    return None


@app.route("/mole/toggle")
def mole_toggle():
    refused = _mole_request_check("capture", mole_engine.stop, "relay")
    if refused is not None:
        return refused
    conn = connection_state()
    if conn["type"] != "ethernet":
        return redirect(url_for("mole", err="eth"))
    refused = _mole_peer_check("capture", "relay", mole_engine.stop_relay)
    if refused is not None:
        return refused
    if vigie_monitor.monitor_state["active"]:
        vigie_monitor.stop()
    _require_activity_idle("mole")
    if mole_engine.start():
        log_event("mole", "info", "Mole started on " + conn["name"])
    else:
        return redirect(url_for("mole", err="start"))
    return redirect(url_for("mole"))

@app.route("/mole/state")
def mole_state():
    return jsonify(mole_engine.snapshot())

@app.route("/mole/crack")
def mole_crack():
    state = mole_engine.activity_observation()
    # The offline John pass runs on hashes already on disk; it needs no live
    # service. Block it only if a service is actually running (CPU/NIC in use)
    # or a crack is already in flight — not when a unit is failed or stopped.
    if (state.get("capture") == "busy" or state.get("relay") == "busy" or
            state.get("worker", {}).get("running") is not False):
        return jsonify({"started": False}), 409
    _require_activity_idle("mole")
    return jsonify({"started": mole_engine.crack()})

@app.route("/mole/relay")
def mole_relay():
    refused = _mole_request_check("relay", mole_engine.stop_relay, "capture")
    if refused is not None:
        return refused
    conn = connection_state()
    if conn["type"] != "ethernet":
        return redirect(url_for("mole", err="eth"))
    refused = _mole_peer_check("relay", "capture", mole_engine.stop)
    if refused is not None:
        return refused
    if vigie_monitor.monitor_state["active"]:
        vigie_monitor.stop()
    _require_activity_idle("mole")
    if mole_engine.start_relay():
        log_event("mole", "info", "Mole relay started on " + conn["name"])
    else:
        return redirect(url_for("mole", err="start"))
    return redirect(url_for("mole"))

# ---------- Scoutchi (handshake harvester) ----------

@app.route("/scoutchi")
def scoutchi():
    nets = load_whitelist()
    nets.sort(key=lambda r: (r.get("name") or "").lower())
    rows, history_available = scoutchi_session_history()
    recorded_start = rows[0]["start"] if rows and rows[0]["state"] == "No recorded stop" else None
    return render_template("scoutchi.html", whitelist=nets,
                           err=request.args.get("err"), recorded_start=recorded_start,
                           history_available=history_available)


def scoutchi_session_history(module="scoutchi"):
    try:
        return summarize_sessions(read_events(), module), True
    except (OSError, TypeError, ValueError, AttributeError, power_store.Unavailable):
        return [], False


@app.route("/scoutchi/history")
def scoutchi_history():
    return render_session_history("scoutchi", "scoutchi_history.html")


@app.route("/cracking/history")
def sly_history():
    return render_session_history("cracking", "sly_history.html")


def render_session_history(module, template):
    rows, available = scoutchi_session_history(module)
    def stamp(value):
        if value is None:
            return "—"
        try:
            return time.strftime("%Y-%m-%d %H:%M", time.localtime(value))
        except (OverflowError, OSError, ValueError):
            return "—"
    def duration(value):
        if value is None:
            return "—"
        hours, remainder = divmod(value, 3600)
        minutes, _ = divmod(remainder, 60)
        return f"{hours}h {minutes:02}m"
    sessions = [dict(start=stamp(row["start"]), end=stamp(row["end"]),
                     duration=duration(row["duration"]), state=row["state"])
                for row in rows]
    return render_template(template, sessions=sessions, available=available)


@app.route("/scoutchi/state")
def scoutchi_state():
    snapshot = scoutchi_engine.snapshot()
    snapshot["stop_pending"] = _activity_transition.is_pending("scoutchi")
    return jsonify(snapshot)

@app.route("/scoutchi/toggle")
def scoutchi_toggle():
    """Start or stop the Wide sweep (Scoutchi's single harvesting mode)."""
    active = scoutchi_engine.is_active()
    explicit_stop = request.args.get("intent") == "stop"
    if active is None and not explicit_stop:
        log_event("scoutchi", "warn", "Scoutchi state unconfirmed")
        return redirect(url_for("scoutchi", err="state"))
    if active or _activity_transition.is_pending("scoutchi") or explicit_stop:
        if not scoutchi_engine.stop() or scoutchi_engine.is_active() is not False:
            log_event("scoutchi", "warn", "Scoutchi stop unconfirmed")
            return redirect(url_for("scoutchi", err="stop"))
        _activity_transition.confirm_stop("scoutchi", _activity_states())
        if _activity_transition.is_pending("scoutchi"):
            log_event("scoutchi", "warn", "Scoutchi stop unconfirmed")
            return redirect(url_for("scoutchi", err="stop"))
        if app_state["active_mode"] == "scoutchi":
            app_state["active_mode"] = None
        log_event("scoutchi", "info", "Scoutchi stopped")
        return redirect(url_for("scoutchi"))
    # Scoutchi drives the monitor adapter, so it takes over from the other radio
    # modes (Mirage, Bjorn) and from Sentry's MITM.
    if app_state["active_mode"] in SERVICES:
        stop(app_state["active_mode"])
    if vigie_monitor.monitor_state["active"]:
        vigie_monitor.stop()
    if raton_engine.crack_state.get("active"):
        raton_engine.stop(wait_timeout=2.0)
    _require_activity_idle("scoutchi")
    if scoutchi_engine.start("wide"):
        app_state["active_mode"] = "scoutchi"
        log_event("scoutchi", "info", "Scoutchi sweeping")
    else:
        # A failed start can still have left a delayed service job. Reconcile
        # only through the existing stop action and an authoritative idle check.
        if scoutchi_engine.stop() is True and scoutchi_engine.is_active() is False:
            _activity_transition.confirm_stop("scoutchi", _activity_states())
        if _activity_transition.is_pending("scoutchi"):
            log_event("scoutchi", "warn", "Scoutchi stop unconfirmed")
            return redirect(url_for("scoutchi", err="stop"))
        return redirect(url_for("scoutchi", err="start"))
    return redirect(url_for("scoutchi"))

# ---------- Whitelist (routes) ----------

_ALLOWED_MESSAGES = {
    "added": "Network added.",
    "updated": "Network updated.",
    "duplicate": "Network is already allowed. Existing details were kept.",
    "removed": "Network removed.",
    "cleared": "Allowed networks cleared.",
    "scan-cleared": "Selected list cleared.",
    "scan-failed": "Scan not confirmed. Showing the last saved results.",
    "clear-failed": "Clear not confirmed. Check the existing data.",
}


def _allowed_token():
    token = session.get("allowed_token")
    if not isinstance(token, str):
        token = secrets.token_hex(32)
        session["allowed_token"] = token
    return token


def _check_allowed_token():
    token = session.get("allowed_token")
    supplied = request.form.get("allowed_token", "")
    if (not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{64}", supplied)
            or not hmac.compare_digest(token, supplied)):
        abort(403, description="Open Allowed networks again and retry.")


def _allowed_view(message=None, status=200):
    try:
        nets = load_whitelist()
        nets.sort(key=lambda r: (0 if r.get("key") else 1, (r.get("name") or "").lower()))
        available = True
    except allowed_store.Unavailable:
        nets = []
        available = False
        message = "Allowed networks unavailable. Existing data was not silently replaced."
        status = 503
    return render_template("whitelist_page.html", networks=nets, available=available,
                           message=message, allowed_token=_allowed_token()), status


def _allowed_destination(notice, back="", source="direct"):
    if back == "scan":
        return redirect(url_for("scan", source="captures" if source == "captures" else "direct",
                                notice=notice), code=303)
    return redirect(url_for("whitelist_page", notice=notice), code=303)


@app.route("/whitelist")
def whitelist_page():
    return _allowed_view(_ALLOWED_MESSAGES.get(request.args.get("notice")))


@app.route("/whitelist/add", methods=["POST"])
def whitelist_add():
    _check_allowed_token()
    name = request.form.get("name", "")
    key = request.form.get("key", "")
    back = request.form.get("back", "")
    source = request.form.get("source", "direct")
    try:
        bssid = allowed_store.identifier(request.form.get("bssid"))
    except ValueError:
        return _allowed_view("Enter a valid BSSID.", 400)
    try:
        with _whitelist_lock:
            networks = load_whitelist()
            if any(r["bssid"] == bssid for r in networks):
                return _allowed_destination("duplicate", back, source)
            entry = {"name": name or "Unnamed", "bssid": bssid}
            if key:
                entry["key"] = key
            networks.append(entry)
            save_whitelist(networks)
    except allowed_store.Unavailable:
        return _allowed_view("Network update not confirmed. Check the existing data.", 503)
    return _allowed_destination("added", back, source)


@app.route("/whitelist/edit", methods=["POST"])
def whitelist_edit():
    _check_allowed_token()
    try:
        bssid = allowed_store.identifier(request.form.get("bssid"))
    except ValueError:
        return _allowed_view("Enter a valid BSSID.", 400)
    try:
        with _whitelist_lock:
            networks = load_whitelist()
            row = next((r for r in networks if r["bssid"] == bssid), None)
            if row is None:
                return _allowed_view("Network no longer exists.", 404)
            name = request.form.get("name")
            if name:
                row["name"] = name
            if "key" in request.form:
                key = request.form["key"]
                if key:
                    row["key"] = key
                else:
                    row.pop("key", None)
            save_whitelist(networks)
    except allowed_store.Unavailable:
        return _allowed_view("Network update not confirmed. Check the existing data.", 503)
    return _allowed_destination("updated")


@app.route("/whitelist/remove/<bssid>", methods=["POST"])
def whitelist_remove(bssid):
    _check_allowed_token()
    try:
        bssid = allowed_store.identifier(bssid)
    except ValueError:
        return _allowed_view("Enter a valid BSSID.", 400)
    try:
        with _whitelist_lock:
            previous = load_whitelist()
            networks = [r for r in previous if r["bssid"] != bssid]
            if len(networks) == len(previous):
                return _allowed_view("Network no longer exists.", 404)
            save_whitelist(networks)
            if app_state["network"] and app_state["network"]["bssid"].upper() == bssid:
                app_state["network"] = None
    except allowed_store.Unavailable:
        return _allowed_view("Removal not confirmed. Check the existing data.", 503)
    return _allowed_destination("removed")


@app.route("/whitelist/reset", methods=["POST"])
def whitelist_reset():
    _check_allowed_token()
    try:
        with _whitelist_lock:
            save_whitelist([])
            app_state["network"] = None
    except allowed_store.Unavailable:
        return _allowed_view("Clear not confirmed. Check the existing data.", 503)
    return _allowed_destination("cleared")


@app.route("/scan")
def scan():
    source = request.args.get("source", "direct")
    message = _ALLOWED_MESSAGES.get(request.args.get("notice"))
    if source == "captures":
        networks = read_handshakes()
    else:
        source = "direct"
        if request.args.get("rescan"):
            try:
                with _scan_lock:
                    save_scan(direct_scan())
            except power_store.Unavailable:
                return redirect(url_for("scan", source="direct", notice="scan-failed"))
            return redirect(url_for("scan", source="direct"))
        try:
            networks = load_scan()
        except power_store.Unavailable:
            networks = []
            message = "Saved scan results unavailable."
    try:
        seen = {r["bssid"] for r in load_whitelist()}
        available = True
    except allowed_store.Unavailable:
        seen = set()
        available = False
        message = "Allowed networks unavailable. No changes can be made to the register."
    return render_template("scan.html", networks=networks, seen=seen, source=source,
                           message=message, available=available, allowed_token=_allowed_token())


@app.route("/scan/vider/<source>", methods=["POST"])
def scan_clear(source):
    _check_allowed_token()
    if source == "captures":
        try:
            subprocess.run(
                ["sudo", "-n", "/usr/local/bin/fennec-clear-handshakes"],
                check=True, capture_output=True, timeout=20,
            )
        except Exception:
            return redirect(url_for("scan", source="captures", notice="clear-failed"), code=303)
    elif source == "direct":
        try:
            save_scan([])
        except power_store.Unavailable:
            return redirect(url_for("scan", source="direct", notice="clear-failed"), code=303)
    else:
        abort(404)
    return redirect(url_for("scan", source=source, notice="scan-cleared"), code=303)

@app.route("/rotate/toggle", methods=["POST"])
def rotate_toggle():
    # Rotate by +90° only after the current settings are verified.
    with _settings_lock:
        try:
            s = load_settings()
            current = s.get("rotation", 0)
            if type(current) not in (int, str) or str(current) not in ("0", "90", "180", "270"):
                raise power_store.Unavailable("Invalid screen rotation")
            s["rotation"] = (int(current) + 90) % 360
            save_settings(s)
        except power_store.Unavailable:
            return jsonify(ok=False, error="Rotation not confirmed. Check device settings."), 503
    return jsonify(ok=True, rotation=s["rotation"])


# CSS applied to <body> for each orientation. 90° and 270° are portrait:
# the body logical size is swapped to 320x480 and rotated to fill the
# physical 480x320 panel, so the landscape layout reflows into portrait.
# Shared portrait tweaks: body is pinned absolutely (so the <html> flex box
# can't shrink it and warp the rotation geometry), and the home grid spreads
# its rows over the full height instead of staying landscape-centered.
_PORTRAIT_BASE = (
    "html{overflow:hidden!important;}"
    "body{position:absolute!important;top:0;left:0;"
    "width:320px!important;height:480px!important;transform-origin:top left;"
    # Put the rotated body on its own compositing layer, so a child repaint
    # (e.g. a blinking indicator) doesn't re-rasterize the rotation and make
    # the whole page jitter sideways each frame.
    "backface-visibility:hidden!important;}"
    ".grille{align-content:space-evenly!important;gap:10px 24px!important;"
    "padding:8px!important;}"
    # Narrow header: drop the network name, keep only the icon (green when
    # connected, grey when not) so the power button stays reachable.
    ".conn #conn-name{display:none!important;}"
    ".conn{max-width:none!important;padding:0!important;"
    "border:none!important;background:none!important;}"
    ".conn svg{width:22px!important;height:22px!important;}"
    ".conn.ok{color:#01F994!important;}"
    # Every app page: in portrait, drop the module name from the top bar and
    # keep only its icon. The title stays as a flex spacer that pushes the
    # action buttons to the right, but can shrink to nothing (min-width:0) so
    # it never forces the buttons onto a second line.
    ".topbar .title{visibility:hidden;flex:1 1 0;min-width:0;}"
)

_ROTATION_CSS = {
    90:  _PORTRAIT_BASE + "body{transform:rotate(90deg) translate(0,-100%);}",
    180: "body{transform:rotate(180deg);transform-origin:50% 50%;}",
    270: _PORTRAIT_BASE + "body{transform:rotate(270deg) translate(-100%,0);}",
}


@app.after_request
def apply_screen_rotation(response):
    # Inject the orientation CSS into every full HTML page. Done centrally
    # here so no individual template needs touching.
    try:
        rotation = int(load_settings().get("rotation", 0))
        css_rule = _ROTATION_CSS.get(rotation)
        if not css_rule:
            return response
        if response.direct_passthrough:
            return response
        if "text/html" not in response.headers.get("Content-Type", ""):
            return response
        html = response.get_data(as_text=True)
        if "</head>" not in html:
            return response
        css = '<style id="fennec-rotate">' + css_rule + '</style>'
        html = html.replace("</head>", css + "</head>", 1)
        # Mark the document as portrait so each page can add its own
        # portrait-only layout rules (html[data-portrait] ...), applied only
        # when rotated 90/270. Media queries can't do this: the framebuffer
        # stays 480x320 landscape and portrait is only a CSS transform.
        if rotation in (90, 270):
            html = html.replace(
                "<html", '<html data-portrait="1" data-rot="%d"' % rotation, 1)
        response.set_data(html)
    except Exception:
        pass
    return response


def _settings_input():
    data = request.get_json(silent=True) if request.is_json else request.form
    if not hasattr(data, "get"):
        return None
    return data


def _valid_pin(pin):
    return isinstance(pin, str) and re.fullmatch(r"[0-9]{6}", pin) is not None


@app.route("/unlock", methods=["GET", "POST"])
def unlock():
    if request.method == "GET":
        return render_template("unlock.html")
    data = _settings_input()
    pin = data.get("pin") if data is not None else None
    with _settings_lock:
        now = time.time()
        if now < _pin_fails["until"]:
            return jsonify(ok=False, wait=max(1, int(_pin_fails["until"] - now))), 429
        if not _valid_pin(pin):
            return jsonify(ok=False, error="Enter six digits."), 400
        try:
            if check_pin(pin):
                _pin_fails["n"] = 0
                session["ok"] = True
                session["pin_generation"] = _pin_generation
                session.permanent = True
                return jsonify(ok=True)
        except power_store.Unavailable:
            return jsonify(ok=False, error="Device settings unavailable."), 503
        _pin_fails["n"] += 1
        if _pin_fails["n"] >= 5:
            _pin_fails["until"] = now + 30
            _pin_fails["n"] = 0
        return jsonify(ok=False), 401


@app.route("/pin/state")
def pin_state():
    try:
        return jsonify(set=pin_is_set())
    except power_store.Unavailable:
        return jsonify(ok=False, error="PIN settings unavailable."), 503


@app.route("/pin/set", methods=["POST"])
def pin_set():
    if not _is_local():
        abort(403)
    data = _settings_input()
    pin = data.get("pin") if data is not None else None
    if not _valid_pin(pin):
        return jsonify(ok=False, error="Enter six digits."), 400
    try:
        set_pin(pin)
    except power_store.Unavailable:
        return jsonify(ok=False, error="PIN update not confirmed."), 503
    return jsonify(ok=True)


@app.route("/pin/clear", methods=["POST"])
def pin_clear():
    if not _is_local():
        abort(403)
    try:
        clear_pin()
    except power_store.Unavailable:
        return jsonify(ok=False, error="PIN removal not confirmed."), 503
    return jsonify(ok=True)


@app.route("/pin")
def pin_page():
    try:
        return render_template("pin.html", pin_set=pin_is_set(), local=_is_local())
    except power_store.Unavailable:
        return render_template("pin.html", pin_set=False, local=_is_local(), unavailable=True), 503


# ---------- System (SSH) password ----------

_PASSWD_ERRORS = {
    "BAD_CURRENT": "Current password is wrong.",
    "TOO_SHORT": "The new password must be at least 6 characters.",
    "SAME": "The new password must be different from the current one.",
    "NO_USER": "Could not read the account.",
    "INVALID": "Password contains unsupported characters or is too long.",
    "ERROR": "Could not change the password.",
}


@app.route("/access")
def access():
    """Remote-access reminder: the SSH command and web URL for this device, with the
    Pi's current IPs filled in dynamically."""
    import pwd
    try:
        user = pwd.getpwuid(os.getuid()).pw_name
    except Exception:
        user = os.environ.get("USER", "pi")
    host = socket.gethostname()
    nets = []
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show", "scope", "global"],
                            capture_output=True, text=True, timeout=5).stdout
        for line in out.splitlines():
            p = line.split()
            if len(p) >= 4 and p[2] == "inet":
                nets.append({"iface": p[1], "ip": p[3].split("/")[0]})
    except Exception:
        pass
    return render_template("settings_access.html", user=user, host=host,
                           port=5000, nets=nets)


@app.route("/settings/password")
def settings_password():
    return render_template("settings_password.html")


@app.route("/settings/password/change", methods=["POST"])
def settings_password_change():
    data = _settings_input()
    if data is None:
        return jsonify(ok=False, error="Invalid password request."), 400
    current, new, confirm = (data.get(key) for key in ("current", "new", "confirm"))
    if any(not isinstance(value, str) or len(value) > 1024 or
           any(c in value for c in ("\r", "\n", "\0")) for value in (current, new, confirm)):
        return jsonify(ok=False, error=_PASSWD_ERRORS["INVALID"]), 400
    if new != confirm:
        return jsonify(ok=False, error="The new passwords do not match."), 400
    if len(new) < 6:
        return jsonify(ok=False, error=_PASSWD_ERRORS["TOO_SHORT"]), 400
    try:
        r = subprocess.run(
            ["sudo", "-n", "/usr/local/bin/fennec-passwd"],
            input="%s\n%s\n" % (current, new),
            text=True, capture_output=True, timeout=15,
        )
    except Exception:
        return jsonify(ok=False, error=_PASSWD_ERRORS["ERROR"]), 500
    token = (r.stdout or "").strip().splitlines()
    token = token[-1].strip() if token else ""
    if r.returncode == 0 and token == "OK":
        return jsonify(ok=True)
    return jsonify(ok=False, error=_PASSWD_ERRORS.get(token, _PASSWD_ERRORS["ERROR"])), 400


MODULE_COLOR = {"bjorn": "#6f9bc8", "mirage": "#f0689b",
                "cracking": "#ffb020", "vigie": "#28c0d4", "hugin": "#a78bfa",
                "echo": "#2a3566", "fennec": "#01F994"}

@app.route("/journal")
def journal():
    rows = []
    try:
        refresh_crashed()
        events = read_events()
    except power_store.Unavailable:
        return render_template("journal.html", rows=[], unavailable=True), 503
    for e in events:
        mod = e.get("mod", "fennec")
        rows.append({
            "time": time.strftime("%H:%M", time.localtime(e.get("t", 0))),
            "label": MODULE_LABEL.get(mod, mod),
            "color": MODULE_COLOR.get(mod, "#8b949e"),
            "level": e.get("level", "info"),
            "msg": e.get("msg", ""),
        })
    return render_template("journal.html", rows=rows)


@app.route("/journal/clear", methods=["POST"])
def journal_clear():
    try:
        clear_events()
    except power_store.Unavailable:
        return jsonify(ok=False, error="Journal clear not confirmed."), 503
    return jsonify(ok=True)


@app.errorhandler(409)
def _activity_conflict(error):
    # Preserve the denial status and guard. Other conflicts keep their
    # existing behavior; no retry or state mutation from this page.
    if error.description == "Sly activity is not confirmed idle.":
        return render_template("sly_conflict.html"), 409, {"Cache-Control": "no-store"}
    return error


@app.errorhandler(503)
def _activity_unavailable(error):
    if error.description in (
        "No stop target for the selected activity. Request blocked.",
        "Previous activity stop not confirmed. Request blocked.",
    ):
        return render_template("stop_pending.html", message=error.description), 503, {"Cache-Control": "no-store"}
    return error


@app.errorhandler(500)
def _log_app_error(e):
    try:
        log_event("fennec", "error",
                  "App error: " + str(getattr(e, "original_exception", e)))
    except Exception:
        pass
    return "Internal error", 500


@app.route("/power/<action>", methods=["POST"])
def power(action):
    # Power off / reboot the Pi from the screen (keyboard-less kiosk).
    if action not in ("poweroff", "reboot"):
        abort(404)
    try:
        subprocess.run(
            ["sudo", "-n", "/usr/bin/systemctl", action],
            check=True, capture_output=True, timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return ("Power request unconfirmed", 503)
    return ("", 204)

# On Fennec shutdown, stop bettercap so the network is not left under ARP
# spoofing (otherwise the connection stays disrupted after exit).
atexit.register(vigie_monitor.stop)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, threaded=True,
            debug=os.environ.get("FENNEC_DEBUG", "0") == "1")
