"""Local settings and journal persistence. Invalid existing files are never replaced silently."""
import json
import math
import os
import stat
import tempfile
import time


class Unavailable(Exception):
    """The local file could not be verified or safely updated."""


def read(path, default, expected):
    try:
        with open(path, encoding="utf-8") as fp:
            value = json.load(fp)
    except FileNotFoundError:
        # A genuinely absent file is the initial state, not a damaged document.
        if os.path.lexists(path):
            raise Unavailable("Local data unavailable") from None
        return default
    except (OSError, ValueError):
        raise Unavailable("Local data unavailable") from None
    if not isinstance(value, expected):
        raise Unavailable("Unexpected local data format")
    return value


def events(path):
    rows = read(path, [], list)
    for row in rows:
        if not isinstance(row, dict):
            raise Unavailable("Invalid journal entry")
        stamp = row.get("t", 0)
        if type(stamp) not in (int, float):
            raise Unavailable("Invalid journal timestamp")
        try:
            if not math.isfinite(stamp):
                raise ValueError()
            time.localtime(stamp)
        except (OverflowError, OSError, ValueError):
            raise Unavailable("Invalid journal timestamp") from None
        if any(not isinstance(row.get(key, ""), str) for key in ("mod", "level", "msg")):
            raise Unavailable("Invalid journal entry")
    return rows


def write(path, value):
    # Same directory: rename is atomic. Preserve permissions of existing files.
    directory = os.path.dirname(os.path.abspath(path))
    name = None
    try:
        try:
            meta = os.lstat(path)
            if not stat.S_ISREG(meta.st_mode):
                raise Unavailable("Local data is not a regular file")
            mode = stat.S_IMODE(meta.st_mode)
        except FileNotFoundError:
            mode = 0o600
        fd, name = tempfile.mkstemp(prefix=".fennec-state-", dir=directory)
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            os.fchmod(fp.fileno(), mode)
            json.dump(value, fp, ensure_ascii=False, indent=2, allow_nan=False)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(name, path)
        name = None
        # Flush directory metadata where supported. The file is already replaced.
        dfd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except (OSError, ValueError, TypeError):
        raise Unavailable("Local update not confirmed") from None
    finally:
        if name is not None:
            try:
                os.unlink(name)
            except OSError:
                pass
