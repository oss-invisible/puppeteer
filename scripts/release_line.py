"""The two steps of a release that nobody takes by hand: cut the tag, write the ledger.

`decide` runs in release-line.yml when a round of a commit of main has finished green. A commit asks for a release when
its version is not in PUBLISHED.json and CHANGELOG.md has its dated section: the pull request that raises the number
writes both. The tag is cut only when every round of that commit is green; the workflow then creates it and starts
publish.yml on it, which judges its own gates as for any tag.

`ledger` runs in publish.yml after the upload. It makes the commit on the head of the default branch, refuses one that
touches anything but PUBLISHED.json and the date `record` sets in CHANGELOG.md, and lands it: the default branch
requires the `gate` check, so the commit goes to `ledger/<version>` first, tests.yml is started there, and the same
commit is pushed to the default branch once that round is green.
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
#: The workflows whose run on the commit must be green before its tag is cut.
ROUNDS = (".github/workflows/tests.yml", ".github/workflows/e2e.yml")
#: What to do when a version already has its tag and did not reach the index.
RAISE = "If its publish.yml run was red, raise the number: a tagged version is never reused."


class Refused(Exception):
    """The state needs a person: the step is red."""


def decide(*, sha: str, version: str, published: set, dated: bool, tag_commit: str | None, tag_is_ancestor: bool,
           on_index: bool, pin_on_index: bool) -> tuple[bool, str]:
    """(asked, why): does this commit ask for a release. Pure: every fact is an argument."""
    if version in published:
        return False, f"{version} is in {LEDGER}: nothing to release"
    if not dated:
        return False, f"{CHANGELOG} has no dated section for {version}: no release is asked"
    if tag_commit not in (None, sha):
        if tag_is_ancestor:
            return False, f"the tag v{version} was cut at {tag_commit}, before this commit: its publish.yml run answers for it. {RAISE}"
        raise Refused(f"the tag v{version} is on {tag_commit}, which is not in this line, and {version} is not in {LEDGER}. {RAISE}")
    if on_index and tag_commit is None:
        raise Refused(f"{version} is already on the index and not in {LEDGER}: the record is missing, or the number was not raised")
    if not pin_on_index:
        raise Refused(f"{version} is asked and the invisible-core it pins is not on the index: publish the core first")
    return True, f"{version} is not published and its section is dated"


def rounds_are_green(runs: list, required: tuple = ROUNDS) -> tuple[bool, str]:
    """(ready, why) from the workflow runs of one commit. A round that did not run is refused, not passed."""
    waiting, red = [], []
    for path in required:
        ours = [r for r in runs if r.get("path", "").split("@")[0] == path and r.get("event") != "pull_request"]
        if not ours:
            raise Refused(f"a release is asked and {path} has not run on this commit: start it on the default branch")
        last = max(ours, key=lambda r: (r["created_at"], r["id"]))
        if last["status"] != "completed":
            waiting.append(path)
        elif last["conclusion"] != "success":
            red.append(f"{path}: {last['conclusion']}")
    if red:
        return False, f"not published, a round of this commit is not green ({', '.join(red)})"
    if waiting:
        return False, f"not yet: {', '.join(waiting)} is still running, its end asks again"
    return True, "every round of this commit is green"


def only_the_record(names: list) -> None:
    """Refuse a commit that is not the ledger entry, with or without the date in the changelog."""
    if LEDGER not in names or set(names) - {LEDGER, CHANGELOG}:
        raise Refused(f"the record commit may touch {LEDGER} and {CHANGELOG} only, and touches {names}")


def git(*args: str, check: bool = True) -> str:
    done = subprocess.run(["git", *args], capture_output=True, text=True, check=False)
    if check and done.returncode:
        raise Refused(f"git {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout.strip() if done.returncode == 0 else ""


def gh(*args: str) -> str:
    done = subprocess.run(["gh", *args], capture_output=True, text=True, check=False)
    if done.returncode:
        raise Refused(f"gh {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout.strip()


def is_ancestor(commit: str, of: str) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", commit, of], check=False).returncode == 0


def published_versions(text: str) -> set:
    return {e["version"] for e in json.loads(text)["released"]}


def pyproject_field(pattern: str, what: str) -> str:
    found = re.search(pattern, Path("pyproject.toml").read_text(encoding="utf-8"), re.M)
    if found is None:
        raise Refused(f"pyproject.toml has no {what}")
    return found.group(1)


def has_dated_section(changelog: str, version: str) -> bool:
    return re.search(rf"^## \[{re.escape(version)}\] - \d{{4}}-\d{{2}}-\d{{2}}\s*$", changelog, re.M) is not None


def is_on_index(package: str, version: str) -> bool:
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


def cmd_decide(args) -> None:
    package = pyproject_field(r'^name = "([^"]+)"', "name")
    version = pyproject_field(r'^version = "([^"]+)"', "version")
    tag = f"v{version}"
    commit = git("rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}", check=False) or None
    published = published_versions(Path(LEDGER).read_text(encoding="utf-8"))
    dated = has_dated_section(Path(CHANGELOG).read_text(encoding="utf-8"), version)
    candidate = version not in published and dated
    pin = pyproject_field(r"invisible[-_]core==([0-9]+\.[0-9]+\.[0-9]+)", "exact invisible-core== pin") if candidate else ""
    asked, why = decide(sha=args.sha, version=version, published=published, dated=dated, tag_commit=commit,
                        tag_is_ancestor=bool(commit) and is_ancestor(commit, args.sha),
                        on_index=candidate and is_on_index(package, version),
                        pin_on_index=candidate and is_on_index("invisible-core", pin))
    print(why)
    if asked:
        found = gh("api", f"repos/{os.environ['GITHUB_REPOSITORY']}/actions/runs?head_sha={args.sha}&per_page=100")
        asked, why = rounds_are_green(json.loads(found)["workflow_runs"])
        print(why)
    answer(tag=tag if asked else "")


def prove_with_tests(branch: str, sha: str) -> None:
    """Start tests.yml on the branch and wait for its run of this commit: its `gate` is what the default branch asks."""
    gh("workflow", "run", "tests.yml", "--ref", branch)
    for _ in range(60):
        found = json.loads(gh("run", "list", "--workflow", "tests.yml", "--branch", branch, "--event", "workflow_dispatch",
                              "--json", "databaseId,headSha"))
        ours = [r["databaseId"] for r in found if r["headSha"] == sha]
        if ours:
            break
        time.sleep(5)
    else:
        raise Refused(f"tests.yml was started on {branch} and no run of {sha} appeared")
    gh("run", "watch", str(max(ours)), "--exit-status", "--interval", "30")


def land(*, version: str, default: str, prove) -> None:
    """Put the record commit at HEAD on the default branch, through a round of its own."""
    side = f"ledger/{version}"
    for _ in range(3):
        git("push", "--quiet", "--force", "origin", f"HEAD:refs/heads/{side}")
        prove(side, git("rev-parse", "HEAD"))
        done = subprocess.run(["git", "push", "origin", f"HEAD:refs/heads/{default}"], capture_output=True, text=True, check=False)
        if not done.returncode:
            git("push", "--quiet", "origin", "--delete", side, check=False)
            print(f"the record of {version} is on {default}")
            return
        git("fetch", "--quiet", "origin", default)
        if is_ancestor(f"origin/{default}", "HEAD"):
            raise Refused(f"{default} declined the record of {version}, which is on {side}: {done.stderr.strip()}")
        git("rebase", "--quiet", f"origin/{default}")
    raise Refused(f"{default} moved three times: the record of {version} is on {side}")


def cmd_ledger(args, prove=prove_with_tests) -> None:
    # the entry the run added, not the last one: the ledger is sorted by number
    added = sorted(published_versions(Path(LEDGER).read_text(encoding="utf-8")) - published_versions(git("show", f"HEAD:{LEDGER}")))
    if not added:
        print("no ledger change to commit")
        answer(version="")
        return
    if len(added) != 1:
        raise Refused(f"one publication records one version, and the ledger gained {added}")
    entry = added[0]
    touched = [p for p in (LEDGER, CHANGELOG) if git("status", "--porcelain", "--", p)]
    git("fetch", "--quiet", "origin", args.default)
    # the branch may have moved since the tag: the entry goes on its head
    git("stash", "push", "--quiet", "--", *touched)
    git("checkout", "--quiet", "--detach", f"origin/{args.default}")
    git("stash", "pop", "--quiet")
    git("add", "--", *touched)
    only_the_record(git("diff", "--cached", "--name-only").splitlines())
    git("commit", "--quiet", "-m", f"record {entry} as published")
    land(version=entry, default=args.default, prove=prove)
    answer(version=entry)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("decide")
    d.add_argument("--sha", required=True)
    ledger = sub.add_parser("ledger")
    ledger.add_argument("--default", required=True)
    args = ap.parse_args(argv)
    try:
        {"decide": cmd_decide, "ledger": cmd_ledger}[args.cmd](args)
    except Refused as why:
        print(f"::error::{why}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
