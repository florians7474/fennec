"""Integrity checks for the local Allowed networks register.

The existing JSON format and user-supplied values are retained. The launcher
serializes read/modify/write operations inside its single service process.
"""
import re
import power_store


class Unavailable(Exception):
    """The register could not be read or safely updated."""


def identifier(value):
    if not isinstance(value, str):
        raise ValueError("Invalid network identifier")
    value = value.strip().upper()
    if not re.fullmatch(r"[0-9A-F]{2}(?::[0-9A-F]{2}){5}", value):
        raise ValueError("Invalid network identifier")
    return value


def validate(rows):
    if not isinstance(rows, list):
        raise Unavailable("Invalid network register")
    seen = set()
    for row in rows:
        try:
            if not isinstance(row, dict):
                raise ValueError()
            ident = identifier(row.get("bssid"))
            if ident in seen:
                raise ValueError()
            seen.add(ident)
            if any(row.get(field) is not None and not isinstance(row[field], str)
                   for field in ("name", "key")):
                raise ValueError()
        except ValueError:
            raise Unavailable("Invalid network register") from None
        row["bssid"] = ident
    return rows


def read(path):
    try:
        return validate(power_store.read(path, [], list))
    except power_store.Unavailable:
        raise Unavailable("Network register unavailable") from None


def write(path, rows):
    # Even an explicit deletion must not silently replace an unreadable file.
    read(path)
    try:
        power_store.write(path, validate(rows))
    except power_store.Unavailable:
        raise Unavailable("Network register update not confirmed") from None
