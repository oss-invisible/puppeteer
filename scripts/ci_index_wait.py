"""Wait until the SIMPLE index, the one pip and uv read, lists a version.

PyPI's JSON API answers for a new version minutes before the simple index does, so a job that waits on the JSON and then installs
gets the previous version or nothing. This asks `/simple/<name>/` and fails, with the name of what is missing, after a bound.

    python scripts/ci_index_wait.py name==version [name==version ...]
    python scripts/ci_index_wait.py --pins            # every exact invisible-* pin of pyproject.toml
    python scripts/ci_index_wait.py --self --pins     # and this package at its own version

INDEX_URL replaces https://pypi.org/simple (the tests serve a fake one).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.request
from pathlib import Path
from time import monotonic, sleep

MAX_SECONDS = 900
PIN = re.compile(r"^(invisible[-_][a-z0-9_-]+?)\s*==\s*([0-9][0-9.]*)")


def listed(index: str, name: str) -> list:
    url = "%s/%s/" % (index.rstrip("/"), re.sub(r"[-_.]+", "-", name).lower())
    request = urllib.request.Request(url, headers={"Accept": "application/vnd.pypi.simple.v1+json"})
    with urllib.request.urlopen(request, timeout=30) as answer:
        return json.load(answer).get("versions", [])


def wanted(root: Path, own: bool, pins: bool) -> list:
    import tomllib
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    out = [(project["name"], project["version"])] if own else []
    if pins:
        found = [m.groups() for m in map(PIN.match, project["dependencies"]) if m]
        if not found:
            sys.exit("pyproject.toml holds no exact invisible-* pin to wait for")
        out += found
    return out


def wait(index: str, targets: list, seconds: float, pause: float) -> int:
    deadline = monotonic() + min(seconds, MAX_SECONDS)
    missing = list(targets)
    last = ""
    while True:
        still = []
        for name, version in missing:
            try:
                if version in listed(index, name):
                    print("::notice::%s %s is on the simple index" % (name, version))
                    continue
                last = "not listed yet"
            except (OSError, ValueError) as error:  # 404 for a first release, a cut connection, half an answer
                last = str(error)
            still.append((name, version))
        missing = still
        if not missing:
            return 0
        if monotonic() >= deadline:
            print("the simple index does not list %s after %d s (%s): was it published?"
                  % (", ".join("%s %s" % m for m in missing), min(seconds, MAX_SECONDS), last), file=sys.stderr)
            return 1
        sleep(pause)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("targets", nargs="*", metavar="name==version")
    parser.add_argument("--self", dest="own", action="store_true")
    parser.add_argument("--pins", action="store_true")
    parser.add_argument("--seconds", type=float, default=MAX_SECONDS)
    parser.add_argument("--pause", type=float, default=15)
    options = parser.parse_args(argv)
    targets = [tuple(t.split("==", 1)) for t in options.targets]
    if options.own or options.pins:
        targets += wanted(Path.cwd(), options.own, options.pins)
    if not targets:
        parser.error("nothing to wait for")
    return wait(os.environ.get("INDEX_URL", "https://pypi.org/simple"), targets, options.seconds, options.pause)


if __name__ == "__main__":
    sys.exit(main())
