"""A release line follows invisible-core by itself: the pin, its hashes, the number and a changelog entry, nothing else.

`propose` runs in core-follow.yml when it is started, on the checked out line. It reads the index and nothing else: when the
newest invisible-core of the line's engine is the one already pinned it does nothing. When it is newer it commits the
changes on a branch of its own, `follow/core-<version>-<head of the line>`, and names it in $GITHUB_OUTPUT.

`advance` runs on that branch after tests.yml and e2e.yml are green on its commit. It refuses a commit that is not one
step ahead of the line, or that differs from what `follow` writes by any line, and then fast-forwards the line to it.
The tag is cut afterwards by `release_line.py decide`, on that same commit.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_lock  # noqa: E402

PYPROJECT = "pyproject.toml"
CHANGELOG = "CHANGELOG.md"
LOCK = "ci/py-lock/core.txt"
PIN = re.compile(r'("invisible[-_]core==)([0-9]+\.[0-9]+\.[0-9]+)(")')
VERSION = re.compile(r'(?m)^(version = ")([0-9]+\.[0-9]+\.[0-9]+)(")')
UNRELEASED = "## [Unreleased]\n"


class Refused(Exception):
    """The state needs a person: the step is red."""


def key(version: str) -> tuple:
    return tuple(int(p) for p in version.split("."))


def newest(releases: dict, major: str) -> str | None:
    """The highest X.Y.Z of this engine that has a wheel that is not yanked."""
    found = [v for v, files in releases.items()
             if re.fullmatch(rf"{major}\.[0-9]+\.[0-9]+", v)
             and any(f["filename"].endswith(".whl") and not f.get("yanked") for f in files)]
    return max(found, key=key) if found else None


def pinned(pyproject: str) -> str:
    pins = PIN.findall(pyproject)
    if len(pins) != 1:
        raise Refused(f"{PYPROJECT} has {len(pins)} exact invisible-core pins, one is followed")
    return pins[0][1]


def follow(pyproject: str, changelog: str, core: str, date: str) -> tuple[str, str, str]:
    """(pyproject, changelog, number) after following `core`. Pure."""
    major, part, _ = key(VERSION.search(pyproject).group(2))
    number = f"{major}.{part + 1}.0"
    if UNRELEASED not in changelog:
        raise Refused(f"{CHANGELOG} has no Unreleased section")
    section = f"{UNRELEASED}\n## [{number}] - {date}\n\nRequires invisible-core {core}.\n"
    return (PIN.sub(rf"\g<1>{core}\g<3>", VERSION.sub(rf"\g<1>{number}\g<3>", pyproject, count=1)),
            changelog.replace(UNRELEASED, section, 1), number)


def core_lock(core: str, releases: dict) -> str:
    """What LOCK holds for `core`, from the files of the index."""
    try:
        return release_lock.core_lock(core, releases.get(core, []))
    except ValueError as exc:
        raise Refused(str(exc)) from exc


def only_the_follow(names: list, line: tuple, head: tuple, releases: dict) -> None:
    """Refuse a commit that is not exactly what `follow` and `core_lock` write. `line` is (pyproject, changelog), `head` is
    (pyproject, changelog, lock) and `releases` is what the index lists."""
    if sorted(names) != sorted([CHANGELOG, LOCK, PYPROJECT]):
        raise Refused(f"the follow commit touches {PYPROJECT}, {CHANGELOG} and {LOCK} only, and touches {names}")
    old, core = pinned(line[0]), pinned(head[0])
    if key(core) <= key(old) or core.split(".")[0] != old.split(".")[0]:
        raise Refused(f"the pin goes from {old} to {core}: only a newer core of the same engine is followed")
    dated = re.search(rf"{re.escape(UNRELEASED)}\n## \[[0-9.]+\] - (\d{{4}}-\d{{2}}-\d{{2}})\n", head[1])
    if dated is None or follow(line[0], line[1], core, dated.group(1))[:2] != tuple(head[:2]):
        raise Refused("the follow commit differs from the pin, the number and the changelog entry")
    if head[2] != core_lock(core, releases):
        raise Refused(f"{LOCK} does not hold the hashes the index gives for invisible-core {core}")


def git(*args: str) -> str:
    done = subprocess.run(["git", *args], capture_output=True, text=True, encoding="utf-8", check=False)
    if done.returncode:
        raise Refused(f"git {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout


def read(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")


def answer(branch: str) -> None:
    print(f"branch={branch}")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"branch={branch}\n")


def last_round(branch: str) -> dict | None:
    """The newest core-follow run of the branch, or None when none was started."""
    done = subprocess.run(["gh", "run", "list", "--workflow", "core-follow.yml", "--branch", branch, "--limit", "1",
                           "--json", "status,conclusion,url"], capture_output=True, text=True, encoding="utf-8", check=False)
    if done.returncode:
        raise Refused(f"the round of {branch} was not read: {done.stderr.strip()}")
    runs = json.loads(done.stdout)
    return runs[0] if runs else None


def proposed_again(branch: str, run: dict | None) -> str:
    """The branch to start a round on when it is already proposed: "" while its round answers for it. A round that
    ended without moving the line is refused, so every later run is red until someone looks at it."""
    if run is None:
        print(f"{branch} is proposed and no round was started")
        return branch
    if run["status"] == "completed" and run["conclusion"] != "success":
        raise Refused(f"the round of {branch} ended {run['conclusion']} and the line does not move: {run['url']}")
    print(f"{branch} is already proposed: its round answers for it")
    return ""


def index_releases() -> dict:
    try:
        with urllib.request.urlopen("https://pypi.org/pypi/invisible-core/json", timeout=60) as reply:
            return json.load(reply)["releases"]
    except (OSError, ValueError) as exc:
        raise Refused(f"the index was not read ({exc})") from exc


def cmd_propose(args) -> None:
    pyproject, changelog = read(PYPROJECT), read(CHANGELOG)
    pin = pinned(pyproject)
    releases = index_releases()
    core = newest(releases, pin.split(".")[0])
    if core is None or key(core) <= key(pin):
        print(f"invisible-core {pin} is pinned and the index has nothing newer of its engine")
        return answer("")
    branch = f"follow/core-{core}-{git('rev-parse', '--short=8', 'HEAD').strip()}"
    if git("ls-remote", "--heads", "origin", branch).strip():
        return answer(proposed_again(branch, last_round(branch)))
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    new_pyproject, new_changelog, number = follow(pyproject, changelog, core, today)
    Path(PYPROJECT).write_text(new_pyproject, encoding="utf-8", newline="\n")
    Path(CHANGELOG).write_text(new_changelog, encoding="utf-8", newline="\n")
    Path(LOCK).write_text(core_lock(core, releases), encoding="utf-8", newline="\n")
    git("checkout", "--quiet", "-b", branch)
    git("commit", "--quiet", "-m", f"release {number}: requires invisible-core {core}", "--", PYPROJECT, CHANGELOG, LOCK)
    git("push", "--quiet", "origin", branch)
    answer(branch)


def cmd_advance(args) -> None:
    git("fetch", "--quiet", "origin", args.line)
    base = f"origin/{args.line}"
    if git("rev-parse", "HEAD^@").split() != [git("rev-parse", base).strip()]:
        raise Refused(f"the commit is not one step ahead of {args.line}: the line moved, the next run of core-follow proposes again")
    only_the_follow(git("diff", "--name-only", base, "HEAD").split(),
                    (git("show", f"{base}:{PYPROJECT}"), git("show", f"{base}:{CHANGELOG}")),
                    (git("show", f"HEAD:{PYPROJECT}"), git("show", f"HEAD:{CHANGELOG}"), git("show", f"HEAD:{LOCK}")),
                    index_releases())
    git("push", "--quiet", "origin", f"HEAD:refs/heads/{args.line}")
    print(f"{args.line} advanced")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("propose")
    advance = sub.add_parser("advance")
    advance.add_argument("--line", required=True)
    args = ap.parse_args(argv)
    try:
        (cmd_propose if args.cmd == "propose" else cmd_advance)(args)
    except Refused as why:
        print(f"::error::{why}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
