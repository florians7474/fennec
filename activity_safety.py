"""Restrictive admission checks for Fennec's managed local activities.

This module only observes local state and refuses uncertain/conflicting work.
It never starts, stops, retries, or contacts a remote activity.
"""
from collections import defaultdict
import subprocess
import threading

IDLE = 'idle'
BUSY = 'busy'
UNKNOWN = 'unknown'

# Installed service units, grouped by the application that owns them.
# An absent optional unit is idle only when systemd explicitly reports it so.
OWNER_UNITS = {
    'bjorn': ('bjorn.service', 'bjorn-console.service'),
    'mirage': ('fennec-mirage.service', 'fennec-mirage-deauth.service'),
    'scoutchi': ('fennec-scoutchi.service',),
    'mole': ('fennec-mole.service', 'fennec-mole-relay.service'),
    'cracking': ('fennec-wps.service',),
    'vigie': (),
}
FLAG_OWNERS = ('cracking', 'vigie', 'mole')
UNIT_OWNER = {unit: owner for owner, units in OWNER_UNITS.items() for unit in units}


def owner_for_unit(service):
    if not isinstance(service, str):
        return None
    if not service.endswith('.service'):
        service += '.service'
    return UNIT_OWNER.get(service)


def read_unit_states(units, runner=subprocess.run):
    """One read-only local systemd query. Missing/invalid evidence stays unknown."""
    units = tuple(units)
    observed = dict.fromkeys(units, UNKNOWN)
    if not units:
        return observed
    try:
        result = runner(['systemctl', 'show', '-p', 'Id', '-p', 'LoadState', '-p',
                         'ActiveState', '--', *units],
                        capture_output=True, text=True, timeout=3, check=False)
        if result.returncode != 0:
            return observed
        sections = result.stdout.strip().split('\n\n')
        seen = set()
        for section in sections:
            values = {}
            for line in section.splitlines():
                key, sep, value = line.partition('=')
                if not sep or key in values:
                    return dict.fromkeys(units, UNKNOWN)
                values[key] = value
            unit = values.get('Id')
            if unit not in observed or unit in seen:
                return dict.fromkeys(units, UNKNOWN)
            seen.add(unit)
            load = values.get('LoadState')
            state = values.get('ActiveState')
            if state == 'inactive' and load in ('loaded', 'not-found'):
                observed[unit] = IDLE
            elif state in ('active', 'activating', 'deactivating', 'reloading', 'refreshing'):
                observed[unit] = BUSY
        return observed
    except (OSError, subprocess.SubprocessError, AttributeError, TypeError, ValueError):
        return observed


def local_states(flags, *, reader=read_unit_states):
    units = reader(tuple(UNIT_OWNER))
    grouped = defaultdict(list)
    for unit, owner in UNIT_OWNER.items():
        grouped[owner].append(units.get(unit, UNKNOWN))
    for owner in FLAG_OWNERS:
        flag = flags.get(owner)
        grouped[owner].append(BUSY if flag is True else IDLE if flag is False else UNKNOWN)
    result = {}
    for owner in OWNER_UNITS:
        evidence = grouped[owner]
        if BUSY in evidence:
            result[owner] = BUSY
        elif evidence and all(state == IDLE for state in evidence):
            result[owner] = IDLE
        else:
            result[owner] = UNKNOWN
    return result


def refusal(owner, states, selected=None):
    """Return a status/description for a refusal, or None for a known-safe admission.

    This is only an additional restriction. It cannot authorize or launch work.
    Remote activity is deliberately excluded from the local activity boundary.
    """
    if owner == 'hugin':
        return 409, 'Remote activity cannot be verified by the local safety guard. Request blocked.'
    if owner not in OWNER_UNITS:
        return 503, 'Activity ownership is unknown. Request blocked.'
    if selected is not None and selected not in OWNER_UNITS:
        return 503, 'Previous activity is unrecognized. Request blocked.'
    if any(states.get(peer, UNKNOWN) == BUSY for peer in OWNER_UNITS if peer != owner):
        return 409, 'Another local activity is still active. Request blocked.'
    if any(states.get(peer, UNKNOWN) != IDLE for peer in OWNER_UNITS if peer != owner):
        return 503, 'Previous activity is not confirmed idle. Request blocked.'
    if states.get(owner, UNKNOWN) not in (IDLE, BUSY):
        return 503, 'Requested activity state is unknown. Request blocked.'
    return None


# This process-local lock covers mutation requests, not passive display reads.
class TransitionLock:
    def __init__(self):
        self._condition = threading.Condition()
        self._held = False
        self._stop_queue = []
        self._pending = set()

    def acquire(self):
        """Ordinary mutations fail fast and never overtake a waiting Stop."""
        with self._condition:
            if self._held or self._stop_queue:
                return False
            self._held = True
            return True

    def acquire_stop(self, timeout=10.0):
        """Wait in FIFO order for an existing mutation to finish. No I/O here.

        A timeout is a refusal, not an acknowledgement or a deferred action.
        The same exclusive lock still covers the actual stop handler.
        """
        ticket = object()
        with self._condition:
            self._stop_queue.append(ticket)
            try:
                if not self._condition.wait_for(
                        lambda: not self._held and self._stop_queue[0] is ticket,
                        timeout=timeout):
                    return False
                self._held = True
                return True
            finally:
                self._stop_queue.remove(ticket)
                self._condition.notify_all()

    @property
    def stop_waiting(self):
        with self._condition:
            return bool(self._stop_queue)

    def release(self):
        with self._condition:
            if not self._held:
                raise RuntimeError('Activity transition lock not held')
            self._held = False
            self._condition.notify_all()

    @property
    def has_pending(self):
        return bool(self._pending)

    def pending_owners(self):
        """Snapshot for a stop-only recovery request holding the lock."""
        return tuple(sorted(self._pending))

    def is_pending(self, owner):
        """Read a reservation while the caller holds the transition lock."""
        return owner in self._pending

    def observe(self, states):
        # A start request may return before its background activity is observable.
        # A bare idle reading does not clear an unobserved start reservation.
        self._pending.difference_update(
            [owner for owner in self._pending if states.get(owner) == BUSY])

    def check(self, owner, states, selected=None, *, reserve=True):
        if self.stop_waiting:
            return 409, 'An explicit stop is waiting. New activity blocked.'
        self.observe(states)
        if any(peer != owner for peer in self._pending):
            return 503, 'Previous activity has not been observed or confirmed stopped. Request blocked.'
        decision = refusal(owner, states, selected)
        if decision is None and reserve and states.get(owner) != BUSY:
            self._pending.add(owner)
        return decision

    def confirm_stop(self, owner, states):
        # Called only after an existing stop command reports success. Idle
        # evidence must cover the entire owner; never clear on failure or timeout.
        if states.get(owner) == IDLE:
            self._pending.discard(owner)
