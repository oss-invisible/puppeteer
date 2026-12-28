"""The two steps of a release of a line that nobody takes by hand: cut the tag, write the ledger.

`tree_decision` answers, for core_follow.py advance, whether a commit of a release line asks for a release, before the
line moves to it and publish.yml is started. A commit asks for one when its version is not in PUBLISHED.json and
CHANGELOG.md has its dated section: the release pull request writes both. The invisible-core it pins must be on the
index, so that a release asked before its core is red and not silent. publish.yml judges its gates as always, and cuts
the tag after the upload.

`ledger` runs in publish.yml after the upload. It names the branch the ledger entry goes to (the line the version was
published from, or the default branch), makes the commit on the head of that branch and refuses a commit that touches anything
but PUBLISHED.json and the date `record` sets in CHANGELOG.md.

`ledger` writes `key=value` lines to $GITHUB_OUTPUT when it is set, and prints them.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

LEDGER = "PUBLISHED.json"
CHANGELOG = "CHANGELOG.md"


class Refused(Exception):
    """The state needs a person: the step is red."""


def decide(*, branch: str, sha: str, version: str, published: set, dated: bool, pin_on_index: bool, tag_commit: str | None,
           tag_is_ancestor: bool, on_index: bool) -> tuple[bool, str]:
    """(cut, why). Pure: every fact is an argument."""
    major = version.split(".")[0]
    if branch != f"release/{major}.x":
        raise Refused(f"the tree says {version} and the branch is {branch}: a line releases its own number only")
    if version in published:
        return False, f"{version} is in {LEDGER}: nothing to release"
    if not dated:
        return False, f"{CHANGELOG} has no dated section for {version}: no release is asked"
    if tag_commit not in (None, sha):
        if tag_is_ancestor:
            return False, f"the tag v{version} was cut at {tag_commit}, before this commit: its publish.yml run answers for it"
        raise Refused(f"the tag v{version} is on {tag_commit}, which is not in this line, and {version} is not in {LEDGER}")
    if on_index and tag_commit is None:
        raise Refused(f"{version} is already on the index and not in {LEDGER}: the record is missing, or the number was not raised")
    if not pin_on_index:
        raise Refused(f"{version} is asked and the invisible-core it pins is not on the index: publish the core first")
    return True, f"{version} is not published and its section is dated"


def ledger_branch(*, version: str, default: str, on_default: bool, on_line: bool) -> str:
    """The branch that takes the ledger entry of a version published from a commit."""
    line = f"release/{version.split('.')[0]}.x"
    return line if on_line and not on_default else default


def only_the_record(names: list) -> None:
    """Refuse a commit that is not the ledger entry, with or without the date in the changelog."""
    if LEDGER not in names or set(names) - {LEDGER, CHANGELOG}:
        raise Refused(f"the record commit may touch {LEDGER} and {CHANGELOG} only, and touches {names}")


def git(*args: str, check: bool = True) -> str:
    done = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    if check and done.returncode:
        raise Refused(f"git {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout.strip() if done.returncode == 0 else ""


def over_network(*args: str) -> str:
    """`git` for a command that reaches the remote: three attempts, since the upload is behind and nothing reruns it."""
    for attempt in (1, 2):
        try:
            return git(*args)
        except Refused:
            time.sleep(10 * attempt)
    return git(*args)


def is_ancestor(commit: str, of: str) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", commit, of], check=False).returncode == 0


def published_versions(text: str) -> set:
    return {e["version"] for e in json.loads(text)["released"]}


def has_dated_section(changelog: str, version: str) -> bool:
    return re.search(rf"^## \[{re.escape(version)}\] - \d{{4}}-\d{{2}}-\d{{2}}\s*$", changelog, re.M) is not None


def on_index(package: str, version: str) -> bool:
    try:
        with urllib.request.urlopen(f"https://pypi.org/pypi/{package}/{version}/json", timeout=60):
            return True
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise Refused(f"the index answered {exc.code} for {package} {version}") from exc
    except OSError as exc:
        raise Refused(f"the index was not read ({exc})") from exc


def answer(**values: str) -> None:
    text = "".join(f"{k}={v}\n" for k, v in values.items())
    print(text, end="")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(text)


def of_project(pyproject: str, pattern: str, what: str) -> str:
    found = re.search(pattern, pyproject, re.M)
    if found is None:
        raise Refused(f"pyproject.toml has no {what}")
    return found.group(1)


def tree_decision(branch: str, sha: str, read) -> tuple[str, str]:
    """(tag, why) of the commit `sha` on `branch`: the tag is "" when the commit asks for no release. `read(path)` is the
    text of a file of that commit."""
    pyproject = read("pyproject.toml")
    version = of_project(pyproject, r'^version = "([^"]+)"', "version")
    tag = f"v{version}"
    commit = git("rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}", check=False) or None
    published = published_versions(read(LEDGER))
    asked = version not in published and has_dated_section(read(CHANGELOG), version)
    cut, why = decide(
        branch=branch, sha=sha, version=version, published=published, dated=asked,
        pin_on_index=asked and on_index("invisible-core", of_project(
            pyproject, r"invisible[-_]core==([0-9]+\.[0-9]+\.[0-9]+)", "exact invisible-core== pin")),
        tag_commit=commit,
        on_index=asked and on_index(of_project(pyproject, r'^name = "([^"]+)"', "name"), version),
        tag_is_ancestor=bool(commit) and is_ancestor(commit, sha))
    return (tag if cut else ""), why


def cmd_ledger(args) -> None:
    # the entry the run added, not the last one: the ledger is sorted by number and a line is older than main
    added = sorted(published_versions(Path(LEDGER).read_text(encoding="utf-8")) - published_versions(git("show", f"HEAD:{LEDGER}")))
    if not added:
        print("no ledger change to commit")
        answer(branch="", version="")
        return
    if len(added) != 1:
        raise Refused(f"one publication records one version, and the ledger gained {added}")
    entry = added[0]
    touched = [p for p in (LEDGER, CHANGELOG) if git("status", "--porcelain", "--", p)]
    over_network("fetch", "--quiet", "origin", args.default)
    line = f"release/{entry.split('.')[0]}.x"
    has_line = bool(over_network("ls-remote", "--heads", "origin", line))
    if has_line:
        over_network("fetch", "--quiet", "origin", line)
    branch = ledger_branch(version=entry, default=args.default, on_default=is_ancestor("HEAD", f"origin/{args.default}"),
                           on_line=has_line and is_ancestor("HEAD", f"origin/{line}"))
    if branch != args.default:
        # the line may have moved since the tag: the entry goes on its head
        git("stash", "push", "--quiet", "--", *touched)
        git("checkout", "--quiet", "--detach", f"origin/{branch}")
        git("stash", "pop", "--quiet")
    git("add", "--", *touched)
    only_the_record(git("diff", "--cached", "--name-only").splitlines())
    git("commit", "--quiet", "-m", f"record {entry} as published")
    answer(branch=branch, version=entry)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    ledger = sub.add_parser("ledger")
    ledger.add_argument("--default", required=True)
    args = ap.parse_args(argv)
    try:
        cmd_ledger(args)
    except Refused as why:
        print(f"::error::{why}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
