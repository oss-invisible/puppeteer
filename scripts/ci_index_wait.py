"""Wait until pip resolves a version from the index, several rounds in a row.

PyPI's pages for a new version fill in one node at a time: one answer that lists it says nothing about the next request. On
2026-12-25 this script asked the simple index once, was answered yes, and the `pip install` six seconds later found no such version
(publish run 51858673452 of the MCP server). So the question is the installer's own, `pip download name==version` with no cache, and
the wait ends after ROUNDS rounds in a row in which every version resolved; a no restarts the count. The rule is the one of the wait
in the wrapper's user-install workflow. It fails, with the name of what is missing, after a bound.

    python scripts/ci_index_wait.py name==version [name==version ...]
    python scripts/ci_index_wait.py --pins            # every exact invisible-* pin of pyproject.toml
    python scripts/ci_index_wait.py --self --pins     # and this package at its own version

INDEX_URL replaces https://pypi.org/simple (the tests serve a fake one).
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from time import monotonic, sleep

MAX_SECONDS = 900
ROUNDS = 3
CALL_SECONDS = 120
PIN = re.compile(r"^(invisible[-_][a-z0-9_-]+?)\s*==\s*([0-9][0-9.]*)")


def refused(index: str, name: str, version: str) -> str:
    """Nothing when pip resolves name==version from the index, else what pip said."""
    with tempfile.TemporaryDirectory() as into:
        command = [sys.executable, "-m", "pip", "download", "--no-deps", "--no-cache-dir", "--disable-pip-version-check", "--quiet",
                   "--index-url", index, "--dest", into, "%s==%s" % (name, version)]
        try:
            answer = subprocess.run(command, capture_output=True, text=True, timeout=CALL_SECONDS)
        except subprocess.TimeoutExpired:
            return "pip did not answer within %d s" % CALL_SECONDS
    if answer.returncode == 0:
        return ""
    return (answer.stderr.strip().splitlines() or ["pip exited %d" % answer.returncode])[-1]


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


def wait(index: str, targets: list, seconds: float, pause: float, rounds: int) -> int:
    deadline = monotonic() + min(seconds, MAX_SECONDS)
    names = ", ".join("%s %s" % target for target in targets)
    streak = 0
    while True:
        said = ""
        for name, version in targets:
            answer = refused(index, name, version)
            if answer:
                said = "%s %s: %s" % (name, version, answer)
                break
        streak = 0 if said else streak + 1
        if streak >= rounds:
            print("::notice::pip resolves %s from the index, %d rounds in a row" % (names, rounds))
            return 0
        if monotonic() >= deadline:
            print("the index does not list %s to pip after %d s, %d of %d rounds in a row (%s): was it published?"
                  % (names, min(seconds, MAX_SECONDS), streak, rounds, said or "the last round resolved"), file=sys.stderr)
            return 1
        sleep(pause)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("targets", nargs="*", metavar="name==version")
    parser.add_argument("--self", dest="own", action="store_true")
    parser.add_argument("--pins", action="store_true")
    parser.add_argument("--seconds", type=float, default=MAX_SECONDS)
    parser.add_argument("--pause", type=float, default=15)
    parser.add_argument("--rounds", type=int, default=ROUNDS)
    options = parser.parse_args(argv)
    targets = [tuple(t.split("==", 1)) for t in options.targets]
    if options.own or options.pins:
        targets += wanted(Path.cwd(), options.own, options.pins)
    if not targets:
        parser.error("nothing to wait for")
    return wait(os.environ.get("INDEX_URL", "https://pypi.org/simple"), targets, options.seconds, options.pause, options.rounds)


if __name__ == "__main__":
    sys.exit(main())
