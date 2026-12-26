#!/usr/bin/env python3
"""Compare repository-managed launcher scripts with installed copies, read-only."""
import argparse
from pathlib import Path
import stat
import sys
import re

# The normal installer has literal copy entries. Never execute it to check drift.
COPY = re.compile(r'^sudo cp "\$SYS/([\w.-]+)" /usr/local/bin/([\w.-]+)$', re.M)

def compare(repo, installed, home):
    copies = COPY.findall((repo / "install.sh").read_text(encoding="utf-8"))
    if not copies or len(set(dst for _, dst in copies)) != len(copies):
        raise ValueError("Installer mapping missing or ambiguous")
    checks = [(src, dst, None) for src, dst in copies]
    checks.append(("fennec-bjorn-console", "fennec-bjorn-console", home))
    result = []
    for src, dst, replacement in checks:
        try:
            expected = (repo / "system" / src).read_bytes()
            if replacement is not None:
                expected = expected.replace(b"__HOME__", str(replacement).encode())
            target = installed / dst
            if target.is_symlink() or not target.is_file():
                status = "MISSING OR NOT REGULAR"
            elif target.read_bytes() != expected:
                status = "DIFFERENT"
            elif not target.stat().st_mode & stat.S_IXUSR:
                status = "NOT EXECUTABLE"
            else:
                status = "OK"
        except OSError:
            status = "UNREADABLE"
        result.append((dst, status))
    return result

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, default=Path.home(),
                        help="installation account home (default: current user)")
    args = parser.parse_args()
    try:
        rows = compare(Path(__file__).resolve().parents[1], Path("/usr/local/bin"), args.home)
    except (OSError, ValueError) as error:
        print("Installation check unavailable:", type(error).__name__, file=sys.stderr)
        return 2
    for name, status in rows:
        print(name, status, sep=": ")
    return int(any(status != "OK" for _, status in rows))

if __name__ == "__main__":
    sys.exit(main())
