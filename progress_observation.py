"""Presentation-only observation of a generic numeric progress report.

Does not control the underlying activity, infer readiness, or access results.
Only consecutive, fresh samples can establish an unchanged report.
"""
import threading
import time


class ProgressObservation:
    def __init__(self, *, notice_after=20.0, max_sample_gap=5.0, clock=time.monotonic):
        self._clock = clock
        self._notice_after = notice_after
        self._max_sample_gap = max_sample_gap
        self._lock = threading.Lock()
        self._marker = None
        self._changed_at = None
        self._sampled_at = None
        self._state = "not_applicable"

    def observe(self, *, active, finished, stop_pending, determinate, phase, count):
        """Return observational metadata and an optional fixed diagnostic event.

        An unchanged report is not evidence that a worker is stuck. No
        cancellation, retry, state mutation, or automatic action is performed.
        """
        with self._lock:
            now = self._clock()
            previous = self._state
            if (active is not True or finished is not False
                    or stop_pending is not False or determinate is not True):
                self._marker = self._changed_at = self._sampled_at = None
                self._state = "not_applicable"
                return {"state": self._state, "unchanged_seconds": None}, None
            if type(phase) is not int or phase < 1 or type(count) is not int or count < 0:
                self._marker = self._changed_at = self._sampled_at = None
                self._state = "unavailable"
                event = "report-unavailable" if previous != self._state else None
                return {"state": self._state, "unchanged_seconds": None}, event

            marker = (phase, count)
            gap = self._sampled_at is None or now - self._sampled_at > self._max_sample_gap
            changed = not gap and self._marker is not None and marker != self._marker
            if gap or marker != self._marker:
                self._marker = marker
                self._changed_at = now
            self._sampled_at = now
            age = max(0, now - self._changed_at)
            self._state = "unchanged" if age >= self._notice_after else "observing"
            event = None
            if self._state == "unchanged" and previous != self._state:
                event = "report-unchanged"
            elif changed and previous == "unchanged":
                event = "report-changed"
            return {"state": self._state, "unchanged_seconds": int(age)}, event
