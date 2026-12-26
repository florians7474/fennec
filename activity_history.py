"""Read-only, synthetic lifecycle summaries from the existing central journal.

Only fixed Scoutchi lifecycle messages are recognized. No operational records,
identifiers, locations, raw log messages, or new persistent store are included.
A recorded start/stop is not independent proof of a running/stopped process.
"""
import math

_START = "Scoutchi sweeping"
_STOP = "Scoutchi stopped"
_UNCERTAIN = {"Scoutchi stop unconfirmed", "Scoutchi state unconfirmed"}


def summarize_sessions(events):
    if not isinstance(events, list):
        return []
    ordered = []
    for event in events:
        if not isinstance(event, dict) or event.get("mod") != "scoutchi":
            continue
        stamp = event.get("t")
        message = event.get("msg")
        if type(stamp) not in (int, float) or not 0 <= stamp <= 253402300799 or not math.isfinite(stamp):
            continue
        if not isinstance(message, str) or message not in {_START, _STOP} | _UNCERTAIN:
            continue
        ordered.append((stamp, message))
    # read_events() is newest-first; the timestamps determine the order.
    ordered.sort(key=lambda item: item[0])
    rows = []
    start = None
    uncertain = False
    for stamp, message in ordered:
        if message == _START:
            if start is not None:
                rows.append(dict(start=start, end=None, duration=None, state="Incomplete"))
            start, uncertain = stamp, False
        elif message == _STOP:
            rows.append(dict(start=start, end=stamp,
                             duration=int(stamp - start) if start is not None else None,
                             state="Recorded stop" if start is not None else "Incomplete"))
            start, uncertain = None, False
        elif start is not None:
            uncertain = True
        else:
            rows.append(dict(start=None, end=None, duration=None, state="Unconfirmed"))
    if start is not None:
        rows.append(dict(start=start, end=None, duration=None,
                         state="Unconfirmed" if uncertain else "No recorded stop"))
    return list(reversed(rows))
