"""Sentry monitoring engine. The sudo script /usr/local/bin/fennec-monitor starts
bettercap (arp.spoof) to route the subnet through the Pi, then two capture
sources whose lines are merged on the same stdout:

  - dnsmasq, acting as the DNS resolver: every port-53 query transiting the Pi
    is redirected to it, so it logs the full domain name per device, even for a
    device pointed at a public resolver. Lines:  query[A] <domain> from <ip>
  - tshark: SNI of plain TLS (TCP/443) AND of QUIC (UDP/443, HTTP/3), the
    destination of encrypted handshakes, and VPN control packets (WireGuard,
    OpenVPN, IPsec/IKEv2) used to flag a tunnelling device by protocol.
    Tab fields:  ip.src  ip.dst  sni  dns  protocol

Aggregated per device, key = source IP (the device IP in both sources).
"""
import os
import re
import socket
import signal
import subprocess
import threading
import time
from collections import deque, OrderedDict

monitor_state = {
    "active": False,
    "depuis": None,
    "hosts": {},                 # ip -> OrderedDict(domain -> ts)
    "raw": deque(maxlen=250),   # last raw lines (debugging)
}

_proc = None
_thread = None
_launch_failed = False
_lock = threading.Lock()
_force_dns = False   # "Force DNS": DoT/DoH blocked to flush out hardened devices

_RE_IP = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")
_IGNORER_DOM = re.compile(r"(\.lan|\.local|\.arpa|\.home|\.internal)$", re.I)
# dnsmasq query log line: "query[A] example.com from 192.168.1.42"
_RE_DNSMASQ = re.compile(
    r"query\[[^\]]+\]\s+(\S+)\s+from\s+(\d{1,3}(?:\.\d{1,3}){3})")
# tshark protocol-column name -> VPN label (for detection)
_VPN_PROTO = {
    "wireguard": "WireGuard",
    "openvpn": "OpenVPN",
    "isakmp": "IPsec/IKEv2",
}
_RE_PRIVE = re.compile(r"^(10\.|127\.|192\.168\.|169\.254\.|172\.(1[6-9]|2\d|3[01])\.|224\.|0\.)")
_cache_rdns = {}
_seen_dst = {}   # (src, dst) -> last ts, to avoid reprocessing the QUIC flow
_vpn = {}      # device ip -> {"type", "endpoint", "ip", "ts"} (tunnel detected)


def _is_private(ip):
    return bool(_RE_PRIVE.match(ip))


def _rdns(ip):
    """Reverse DNS of a destination IP (cached), else the raw IP."""
    if ip in _cache_rdns:
        return _cache_rdns[ip]
    name = None
    try:
        name = socket.gethostbyaddr(ip)[0].lower().rstrip(".")
    except Exception:
        name = None
    val = name if (name and not _IGNORER_DOM.search(name)) else ip
    # Cap the cache so a long Watch can't grow it without bound (one entry per
    # distinct destination IP). Same clear-at-limit approach as _seen_dst.
    if len(_cache_rdns) > 2000:
        _cache_rdns.clear()
    _cache_rdns[ip] = val
    return val


def _record(ip, domain):
    with _lock:
        d = monitor_state["hosts"].setdefault(ip, OrderedDict())
        d[domain] = time.time()
        while len(d) > 60:
            d.popitem(last=False)


def _record_vpn(ip, type_, dst):
    # Resolve before taking the lock: gethostbyaddr can block, and holding the
    # lock through it would stall snapshots, polling and capture recording.
    endpoint = _rdns(dst)
    with _lock:
        _vpn[ip] = {"type": type_, "endpoint": endpoint, "ip": dst,
                    "ts": time.time()}


def _process(line):
    # dnsmasq query log: "query[TYPE] <domain> from <device-ip>"
    m = _RE_DNSMASQ.search(line)
    if m:
        dom = m.group(1).lower().rstrip(".")
        src = m.group(2).strip()
        if (_is_private(src) and dom and not _RE_IP.match(dom)
                and not _IGNORER_DOM.search(dom)):
            _record(src, dom)
        return
    # tshark fields: ip.src <TAB> ip.dst <TAB> sni <TAB> dns <TAB> protocol
    fields = line.rstrip("\n").split("\t")
    while len(fields) < 5:
        fields.append("")
    src = fields[0].strip()
    dst = fields[1].strip()
    sni = fields[2].strip().split(",")[0].strip()
    dns = fields[3].strip().split(",")[0].strip()
    proto = fields[4].strip().lower()
    # The source must be a local device (filters out server->client reply packets)
    if not _RE_IP.match(src) or not _is_private(src):
        return
    # VPN control packet (WireGuard / OpenVPN / IPsec-IKEv2): the device is
    # tunneling to dst. Record it and stop — do not log the endpoint as a domain.
    vpn = _VPN_PROTO.get(proto)
    if vpn and _RE_IP.match(dst) and not _is_private(dst):
        _record_vpn(src, vpn, dst)
        return
    dom = (sni or dns).lower().rstrip(".")
    if dom:
        if _RE_IP.match(dom) or _IGNORER_DOM.search(dom):
            return
        _record(src, dom)
        return
    # Neither SNI nor DNS (encrypted handshake, e.g. QUIC/ECH): record the destination.
    if not _RE_IP.match(dst) or _is_private(dst):
        return
    key = (src, dst)
    now = time.time()
    if now - _seen_dst.get(key, 0) < 3:   # anti-flood: once / 3s per (src,dst)
        return
    _seen_dst[key] = now
    if len(_seen_dst) > 5000:
        _seen_dst.clear()
    _record(src, _rdns(dst))


def _read(proc):
    try:
        for line in iter(proc.stdout.readline, ""):
            line = line.rstrip("\n")
            if not line:
                continue
            monitor_state["raw"].append(line)
            try:
                _process(line)
            except Exception:
                pass
    finally:
        # EOF is not an acknowledgement that all activity/resources stopped.
        with _lock:
            if _proc is proc and monitor_state["active"] is True:
                monitor_state["active"] = None


def activity_observation():
    """True: local process observed; False: known idle; None: unconfirmed."""
    with _lock:
        state = monitor_state["active"]
        if state is True:
            try:
                if _proc is None or _proc.poll() is not None:
                    return None
            except Exception:
                return None
        return state


def start(prefix=None):
    """Existing start path; never accept an unconfirmed preceding state."""
    global _proc, _thread, _force_dns, _launch_failed
    state = activity_observation()
    if state is True:
        return True
    if state is not False:
        return False
    with _lock:
        monitor_state["active"] = None
        _launch_failed = False
    try:
        _proc = subprocess.Popen(
            ["sudo", "-n", "/usr/local/bin/fennec-monitor"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
            bufsize=1, start_new_session=True,
        )
    except Exception:
        _proc = None
        with _lock:
            # The launch returned no process. Require explicit stop to release
            # the existing admission reservation; do not silently retry.
            _launch_failed = True
            monitor_state["active"] = None
        return False
    try:
        if _proc.poll() is not None:
            with _lock:
                monitor_state["active"] = None
                _force_dns = None
            return False
    except Exception:
        with _lock:
            monitor_state["active"] = None
            _force_dns = None
        return False
    _force_dns = False
    with _lock:
        monitor_state["active"] = True
        monitor_state["depuis"] = time.time()
        monitor_state["hosts"] = {}
        _vpn.clear()
        monitor_state["raw"].clear()
    try:
        _thread = threading.Thread(target=_read, args=(_proc,), daemon=True)
        _thread.start()
    except Exception:
        with _lock:
            monitor_state["active"] = None
        return False
    return activity_observation() is True


def _stop_exit_observed(proc):
    """Require exit of the tracked process, its session group and reader."""
    try:
        if proc.poll() is None or type(proc.pid) is not int or proc.pid <= 1:
            return False
        if _thread is not None and _thread.is_alive():
            return False
    except Exception:
        return False
    # start_new_session=True establishes the tracked group id as the PID.
    # Signal zero only observes existence. Permission errors or a remaining
    # descendant are not evidence of shutdown; never signal a new target here.
    try:
        os.killpg(proc.pid, 0)
    except ProcessLookupError:
        return True
    except Exception:
        return False
    return False


def stop():
    """Cancel the tracked session; confirm only verified exit."""
    global _proc, _force_dns, _launch_failed
    p = _proc
    if p is None:
        with _lock:
            if _launch_failed:
                # The serialized start call failed before returning a process.
                _launch_failed = False
                monitor_state["active"] = False
                _force_dns = False
                return True
            return monitor_state["active"] is False
    with _lock:
        monitor_state["active"] = None
    helper_status = "not-needed"
    confirmed = _stop_exit_observed(p)
    if not confirmed:
        # The original sudo leader can disappear while privileged children
        # retain its session. The dedicated stop-only helper verifies the
        # actual monitor shell, service cgroup and private session before
        # signaling members. Never target a PID by name or guess its group.
        helper_status = "invalid-tracked-pid"
        if type(p.pid) is int and p.pid > 1:
            try:
                result = subprocess.run(
                    ["sudo", "-n", "/usr/local/bin/fennec-monitor-stop", str(p.pid)],
                    capture_output=True, timeout=12, check=False,
                )
                helper_status = "exit-" + str(result.returncode)
            except (OSError, subprocess.SubprocessError):
                helper_status = "unavailable"
            deadline = time.monotonic() + 2.0
            while True:
                confirmed = _stop_exit_observed(p)
                remaining = deadline - time.monotonic()
                if confirmed or remaining <= 0:
                    break
                time.sleep(min(0.05, remaining))
    print("Sentry stop diagnostic: tracked_pid=%s helper=%s confirmed=%s" %
          (p.pid, helper_status, confirmed), flush=True)
    with _lock:
        if confirmed:
            _proc = None
            monitor_state["active"] = False
            _force_dns = False
        else:
            monitor_state["active"] = None
            _force_dns = None
    return confirmed


def force_dns(active):
    """Existing helper; do not report the requested state on a failed call."""
    global _force_dns
    if activity_observation() is not True:
        return None
    try:
        result = subprocess.run(
            ["sudo", "-n", "/usr/local/bin/fennec-dns-force",
             "on" if active else "off"],
            timeout=10,
        )
        _force_dns = bool(active) if result.returncode == 0 else None
    except Exception:
        _force_dns = None
    return _force_dns


def vpn_info(keys):
    """VPN tunnel detected for one of these keys (device IP), else None."""
    with _lock:
        for key in keys:
            v = _vpn.get(key)
            if v:
                return {"type": v["type"], "endpoint": v["endpoint"], "ip": v["ip"]}
    return None


def timestamps(keys):
    """Domains + last timestamp for one or more keys (IP)."""
    out = {}
    with _lock:
        for key in keys:
            for dom, ts in monitor_state["hosts"].get(key, {}).items():
                if dom not in out or ts > out[dom]:
                    out[dom] = ts
    return out


def snapshot():
    """JSON-able view: active + domains per device + last raw lines."""
    with _lock:
        hosts = {ip: [k for k, _ in sorted(d.items(), key=lambda kv: kv[1], reverse=True)]
                 for ip, d in monitor_state["hosts"].items()}
        raw = list(monitor_state["raw"])[-60:]
    active = activity_observation()
    return {"active": active, "force": _force_dns if active is True else (False if active is False else None),
            "hosts": hosts, "raw": raw}
