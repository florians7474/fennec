"""Read-only service failure observations, separate from activity admission."""
import subprocess

def failed_units(units, runner=subprocess.run):
    """Report True (failed), False (observed healthy/inactive), or None."""
    result = dict.fromkeys(units)
    if not result:
        return result
    try:
        reply = runner(["systemctl", "show", "-p", "Id", "-p", "LoadState",
                        "-p", "ActiveState", "--", *result],
                       capture_output=True, text=True, timeout=3, check=False)
        if reply.returncode != 0:
            return result
        observed = set()
        for block in reply.stdout.strip().split("\n\n"):
            fields = {}
            for line in block.splitlines():
                key, sep, value = line.partition("=")
                if not sep or key in fields:
                    return dict.fromkeys(units)
                fields[key] = value
            name = fields.get("Id")
            if name not in result or name in observed:
                return dict.fromkeys(units)
            observed.add(name)
            state = fields.get("ActiveState")
            load = fields.get("LoadState")
            if load == "loaded" and state == "failed":
                result[name] = True
            elif (load == "loaded" and state in
                  {"active", "inactive", "activating", "deactivating", "reloading", "refreshing"}
                  or load == "not-found" and state == "inactive"):
                result[name] = False
        return result
    except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
        return dict.fromkeys(units)

class CrashJournal:
    """Keep unknown observations distinct from recovery. Retry failed journal writes."""
    def __init__(self):
        self.seen = set()

    def update(self, module_units, observed, report):
        crashed = set()
        for module, units in module_units.items():
            for unit in units:
                state = observed.get(unit)
                if state is True:
                    crashed.add(module)
                    if unit not in self.seen and report(module, unit):
                        self.seen.add(unit)
                elif state is False:
                    self.seen.discard(unit)
        return crashed
