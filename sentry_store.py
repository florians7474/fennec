"""Private, local Sentry JSON persistence. No collection or retention policy."""
import hashlib
import json
import math
import os
import tempfile
import threading

_lock = threading.RLock()


class DataUnavailable(Exception):
    """Existing contents or write acknowledgement could not be established."""


def _valid(data, kind):
    if kind == "mine":
        return isinstance(data, list) and all(isinstance(v, str) for v in data)
    if kind not in ("names", "history") or not isinstance(data, dict):
        return False
    for devices in data.values():
        if not isinstance(devices, dict):
            return False
        for value in devices.values():
            if kind == "names":
                if not isinstance(value, str):
                    return False
            elif not isinstance(value, dict) or any(
                type(ts) not in (int, float) or not math.isfinite(ts) or ts < 0
                for ts in value.values()
            ):
                return False
    return True


def load(path, kind):
    """Return validated contents and a revision marker; only absence is empty."""
    try:
        with open(path, "rb") as f:
            raw = f.read()
        data = json.loads(raw)
        if not _valid(data, kind):
            raise DataUnavailable("Invalid Sentry data")
        return data, hashlib.sha256(raw).digest()
    except FileNotFoundError:
        if os.path.lexists(path):
            raise DataUnavailable("Sentry data unavailable") from None
        return ([] if kind == "mine" else {}), None
    except (OSError, ValueError, TypeError, OverflowError) as exc:
        raise DataUnavailable("Sentry data unavailable") from exc


def replace(path, kind, data, expected):
    """Write atomically if the existing validated revision still matches."""
    with _lock:
        if not _valid(data, kind):
            raise DataUnavailable("Invalid Sentry data")
        if load(path, kind)[1] != expected:
            raise DataUnavailable("Sentry data changed")
        raw = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")
        pending = None
        try:
            fd, pending = tempfile.mkstemp(prefix=".sentry-", dir=os.path.dirname(path) or ".")
            with os.fdopen(fd, "wb") as f:
                os.fchmod(f.fileno(), 0o600)
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
            if load(path, kind)[1] != expected:
                raise DataUnavailable("Sentry data changed")
            os.replace(pending, path)
            return hashlib.sha256(raw).digest()
        except (OSError, ValueError, TypeError) as exc:
            raise DataUnavailable("Sentry write not confirmed") from exc
        finally:
            if pending is not None:
                try:
                    os.unlink(pending)
                except FileNotFoundError:
                    pass


def edit(path, kind, change):
    """Serialize existing local read/modify/write operations."""
    with _lock:
        data, revision = load(path, kind)
        result = change(data)
        replace(path, kind, data, revision)
        return result
