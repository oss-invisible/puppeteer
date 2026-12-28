"""A release line follows invisible-core on the one road of every release: the pin, its hashes, the run of the core that
built it, the number and a changelog entry, nothing else.

core-follow.yml runs it with the scripts of the default branch; the tree of the line is data.

Both lines, `release/N.x` and `engine/firefox-N`, take a pull request and nothing else, merged by squash. Nothing here
writes to them and nothing opens the pull request: one opened with the token of Actions would start no workflow, so its
command is printed for a maintainer to run. After a squash the same files are on a line under another sha, so what a line
holds is read from trees.

`propose` runs in a checkout of the release line. It reads the index: when the newest invisible-core of the line's engine is
the one already pinned it does nothing. When it is newer it commits the changes on a branch of its own,
`follow/core-<version>-<head of the line>`, names it in $GITHUB_OUTPUT and prints the pull request into
`engine/firefox-N`, where tests.yml runs whole on the merged tree and signs it, as for every line. That pull request has a
head of its own, `engine-follow/...` on the same commit: the repository deletes the head of a merged pull request, and the
follow branch is still needed for `advance` and for the pull request into the release line.

A line that moved after the engine line took a follow is proposed again. The engine line then has one thing the release line
lacks, that follow, and the new commit takes its place; anything more there still stops the proposal.

`advance` takes that branch. Once the release line pins that core, or a newer one, it says so and is green, whether the
branch is still there or not. Until then it refuses a commit that is not one step ahead of the line, that differs from what the follow
writes by any line, that names a run of the core other than the one whose wheel the index serves, or whose tree no line of
the engine proved. Then it prints the pull request into the release line; publish.yml starts from the push its merge
makes, and cuts the tag after the upload.

In ci/engine-candidate.json only core_run and core_commit move: the run of oss-invisible/core of the same engine that built
the wheel the index serves, and its commit.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import line_proof  # noqa: E402
import release_line  # noqa: E402
import release_lock  # noqa: E402

PYPROJECT = "pyproject.toml"
CHANGELOG = "CHANGELOG.md"
LOCK = "ci/py-lock/core.txt"
POINTER = "ci/engine-candidate.json"
#: The only branch `advance` reads: the version followed and the head of the line it was proposed on.
FOLLOW = re.compile(r"follow/core-([0-9]+\.[0-9]+\.[0-9]+)-([0-9a-f]{8})")
PIN = re.compile(r'("invisible[-_]core==)([0-9]+\.[0-9]+\.[0-9]+)(")')
VERSION = re.compile(r'(?m)^(version = ")([0-9]+\.[0-9]+\.[0-9]+)(")')
UNRELEASED = "## [Unreleased]\n"
#: How far back on the release line the state an earlier follow was made on is looked for. A state is one merged
#: pull request, and a follow waits on the engine line only until the next core of its engine is proposed: a hundred
#: merges in between is far beyond that. Past it the follow is not recognised and the refusal says so.
LOOK_BACK = 100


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


def moved_pointer(old: str, run: int, commit: str) -> str:
    """The pointer of the line with the run of the core and its commit moved, laid out as its writer lays it out."""
    pointer = json.loads(old)
    if "core_run" not in pointer or "core_commit" not in pointer:
        raise Refused(f"{POINTER} of the line names no core_run and core_commit to move")
    return json.dumps(dict(pointer, core_run=run, core_commit=commit), indent=2) + "\n"


def core_run_holds(run_id: int, commit: str, version: str, releases: dict) -> None:
    """Refuse a run of the core that the pointer of a line may not name for invisible-core `version`."""
    major, core = version.split(".")[0], release_lock.CORE_REPO
    run = gh_api(f"repos/{core}/actions/runs/{int(run_id)}")
    wanted = {"repository": core, "head_repository": core, "path": ".github/workflows/ci.yml", "event": "push",
              "status": "completed", "conclusion": "success", "head_branch": f"engine/firefox-{major}", "head_sha": commit}
    found = dict(run, repository=(run.get("repository") or {}).get("full_name"),
                 head_repository=(run.get("head_repository") or {}).get("full_name"))
    differs = [f"{k} is {found.get(k)}, not {v}" for k, v in wanted.items() if found.get(k) != v]
    if differs:
        raise Refused(f"run {run_id} of {core}: {', '.join(differs)}")
    with tempfile.TemporaryDirectory() as directory:
        try:
            digest = release_lock.wheel_of_the_run(str(run_id), commit, version, Path(directory))
        except SystemExit as why:
            raise Refused(str(why)) from why
        except (subprocess.CalledProcessError, urllib.error.URLError) as why:
            raise Refused(f"run {run_id} of {core}: the wheel, its attestation or the index was not verified ({why})") from why
    if digest not in {f["digests"]["sha256"] for f in releases.get(version, []) if not f.get("yanked")}:
        raise Refused(f"the index does not serve the wheel of run {run_id} of {core}")


def core_run_of(version: str, releases: dict) -> tuple[int, str]:
    """(run, commit) of the newest run of the core of this engine whose wheel is the one the index serves."""
    listed = gh_api(f"repos/{release_lock.CORE_REPO}/actions/workflows/ci.yml/runs?branch=engine/firefox-"
                    f"{version.split('.')[0]}&event=push&status=success&per_page=30")["workflow_runs"]
    refused = []
    for run in listed:
        try:
            core_run_holds(run["id"], run["head_sha"], version, releases)
        except Refused as why:
            refused.append(str(why))
            continue
        return run["id"], run["head_sha"]
    raise Refused(f"no run of the core built the invisible-core {version} the index serves: "
                  + ("; ".join(refused[:3]) or "there is no green run on its engine line"))


def follow_files(lock: bool) -> list:
    """The files a follow writes; LOCK only on a line that has it."""
    return sorted([CHANGELOG, POINTER, PYPROJECT] + ([LOCK] if lock else []))


def written_by_the_follow(names: list, line: dict, head: dict, releases: dict) -> tuple[str, int, str]:
    """(core, run, commit) of a commit whose text is exactly what the follow writes, or refused. `line` and `head` hold the
    texts of the files of the line and of the commit (LOCK only where the line has it) and `releases` is what the index
    lists. Whether the run of the core it names is the right one is for `only_the_follow`."""
    files = follow_files(LOCK in line)
    if sorted(names) != files:
        raise Refused(f"the follow commit touches {', '.join(files)} only, and touches {names}")
    old, core = pinned(line[PYPROJECT]), pinned(head[PYPROJECT])
    if key(core) <= key(old) or core.split(".")[0] != old.split(".")[0]:
        raise Refused(f"the pin goes from {old} to {core}: only a newer core of the same engine is followed")
    dated = re.search(rf"{re.escape(UNRELEASED)}\n## \[[0-9.]+\] - (\d{{4}}-\d{{2}}-\d{{2}})\n", head[CHANGELOG])
    if dated is None or follow(line[PYPROJECT], line[CHANGELOG], core, dated.group(1))[:2] != (head[PYPROJECT],
                                                                                              head[CHANGELOG]):
        raise Refused("the follow commit differs from the pin, the number and the changelog entry")
    if LOCK in line and head[LOCK] != core_lock(core, releases):
        raise Refused(f"{LOCK} does not hold the hashes the index gives for invisible-core {core}")
    try:
        new = json.loads(head[POINTER])
        run, commit = new["core_run"], new["core_commit"]
    except (ValueError, KeyError, TypeError) as exc:
        raise Refused(f"{POINTER} of the commit was not read ({exc})") from exc
    if type(run) is not int or head[POINTER] != moved_pointer(line[POINTER], run, commit):
        raise Refused(f"in {POINTER} only core_run and core_commit move")
    return core, run, commit


def only_the_follow(names: list, line: dict, head: dict, releases: dict) -> None:
    """Refuse a commit that is not exactly what the follow writes, naming the run of the core that built the wheel."""
    core, run, commit = written_by_the_follow(names, line, head, releases)
    core_run_holds(run, commit, core, releases)


def git(*args: str) -> str:
    done = subprocess.run(["git", *args], capture_output=True, text=True, encoding="utf-8", check=False)
    if done.returncode:
        raise Refused(f"git {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout


def read(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")


def answer(name: str, value: str) -> None:
    print(f"{name}={value}")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"{name}={value}\n")


def gh_api(path: str) -> dict:
    try:
        return line_proof.gh_api(path)
    except (subprocess.SubprocessError, ValueError) as exc:
        raise Refused(f"GitHub did not answer {path} ({exc})") from exc


def held(commit: str, by: str) -> bool:
    """`by` holds all of `commit`: it is in its history, or a squash put its tree there (another sha, the same files)."""
    if subprocess.run(["git", "merge-base", "--is-ancestor", commit, by], check=False).returncode == 0:
        return True
    return git("rev-parse", f"{commit}^{{tree}}").strip() in git("log", "--format=%T", f"{commit}..{by}").split()


def only_an_earlier_follow(tip: str, head: str, version: str, releases: dict) -> bool:
    """Whether the commit `tip` of the engine line holds nothing of its own: its files are those of a state of the release
    line, at `head` or shortly before, plus what the follow of a core no newer than `version` writes. That follow never
    reached the release line and the one of `version` takes its place, so the run of the core it named is not asked about."""
    for state in git("rev-list", "--first-parent", f"--max-count={LOOK_BACK}", head).split():
        names = git("diff", "--name-only", state, tip).split()
        if sorted(names) != follow_files(bool(git("ls-tree", state, "--", LOCK).strip())):
            continue
        try:
            texts = [{name: git("show", f"{rev}:{name}") for name in names} for rev in (state, tip)]
            core = written_by_the_follow(names, *texts, releases)[0]
        except Refused:
            continue
        return key(core) <= key(version)
    return False


def searched(line: str) -> str:
    """What a refusal of `only_an_earlier_follow` adds: the rule reads a bounded part of the release line."""
    return f"(an earlier follow is looked for in the last {LOOK_BACK} states of {line})"


def pull_request(base: str, head: str, title: str) -> str:
    """The command a maintainer runs. A pull request opened with the token of Actions would start no workflow."""
    return (f'gh pr create -R {os.environ["GITHUB_REPOSITORY"]} --base {base} --head {head} --title "{title}" '
            f'--body ""')


def to_be_proved(branch: str) -> str:
    """The pull request that puts the proposed commit on the line of its engine, where the round runs and signs it."""
    version = FOLLOW.fullmatch(branch).group(1)
    return pull_request(f"engine/firefox-{version.split('.')[0]}", f"engine-{branch}", f"follow invisible-core {version}")


def say(text: str) -> None:
    """To the log and to the summary of the run."""
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(text + "\n\n")


def index_releases() -> dict:
    try:
        with urllib.request.urlopen("https://pypi.org/pypi/invisible-core/json", timeout=60) as reply:
            return json.load(reply)["releases"]
    except (OSError, ValueError) as exc:
        raise Refused(f"the index was not read ({exc})") from exc


def cmd_propose(args) -> None:
    pyproject, changelog = read(PYPROJECT), read(CHANGELOG)
    pin = pinned(pyproject)
    major = pin.split(".")[0]
    releases = index_releases()
    core = newest(releases, major)
    if core is None or key(core) <= key(pin):
        print(f"invisible-core {pin} is pinned and the index has nothing newer of its engine")
        return answer("branch", "")
    head = git("rev-parse", "HEAD").strip()
    engine = f"engine/firefox-{major}"
    git("fetch", "--quiet", "origin", engine)
    if not held(f"origin/{engine}", head) and not only_an_earlier_follow(f"origin/{engine}", head, core, releases):
        raise Refused(f"{engine} holds work that release/{major}.x does not have: bring it to the release line first, "
                      f"or the follow would carry it into the release {searched(f'release/{major}.x')}")
    branch = f"follow/core-{core}-{head[:8]}"
    proposed = git("ls-remote", "--heads", "origin", branch).split()
    if proposed:
        say(f"{branch} is already proposed. Prove it: {to_be_proved(branch)}")
        return answer("branch", branch)
    if not Path(POINTER).exists():
        raise Refused(f"the line has no {POINTER}: it names no run of the core to move")
    run, commit = core_run_of(core, releases)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    new_pyproject, new_changelog, number = follow(pyproject, changelog, core, today)
    written = {PYPROJECT: new_pyproject, CHANGELOG: new_changelog, POINTER: moved_pointer(read(POINTER), run, commit)}
    if Path(LOCK).exists():
        written[LOCK] = core_lock(core, releases)
    for name, text in written.items():
        Path(name).write_text(text, encoding="utf-8", newline="\n")
    git("checkout", "--quiet", "-b", branch)
    subject = f"release {number}: requires invisible-core {core}"
    git("commit", "--quiet", "-m", subject, "--", *written)
    if subprocess.run(["git", "merge-base", "--is-ancestor", f"origin/{engine}", "HEAD"], check=False).returncode:
        # The engine line holds these files under a history of its own, a squash made it: as a second parent of the
        # commit it merges without a conflict.
        tree = git("rev-parse", "HEAD^{tree}").strip()
        commit = git("commit-tree", tree, "-p", head, "-p", f"origin/{engine}", "-m", subject).strip()
        git("reset", "--quiet", "--soft", commit)
    # Both at once: the merge button deletes `engine-...`, and `advance` reads `branch` after that.
    git("push", "--quiet", "--atomic", "origin", branch, f"{branch}:refs/heads/engine-{branch}")
    say(f"proposed {branch}. Prove it: {to_be_proved(branch)}")
    answer("branch", branch)


def cmd_advance(args) -> None:
    named = FOLLOW.fullmatch(args.branch)
    if named is None:
        raise Refused(f"{args.branch!r} is not a branch that propose writes (follow/core-X.Y.Z-<8 hex>)")
    version, short = named.groups()
    major = version.split(".")[0]
    line = f"release/{major}.x"
    git("fetch", "--quiet", "--tags", "origin", line)
    pin = pinned(git("show", f"origin/{line}:{PYPROJECT}"))
    if pin.split(".")[0] == major and key(pin) >= key(version):
        say(f"{line} pins invisible-core {pin}: {args.branch} has nothing left to bring to it")
        return
    if not git("ls-remote", "--heads", "origin", f"refs/heads/{args.branch}").strip():
        raise Refused(f"there is no branch {args.branch} and {line} pins invisible-core {pin}: propose again")
    git("fetch", "--quiet", "origin", args.branch)
    head = git("rev-parse", f"origin/{args.branch}").strip()
    print(f"reading {head} of {args.branch}")
    parents = git("rev-parse", f"{head}^@").split()
    if len(parents) not in (1, 2) or parents[0][:8] != short:
        raise Refused(f"the commit is not one step ahead of the {short} its branch names")
    base = parents[0]
    releases = index_releases()
    if len(parents) == 2 and not held(parents[1], base) and not only_an_earlier_follow(parents[1], base, version, releases):
        raise Refused(f"the second parent of the commit holds work that the line at {short} does not have "
                      f"{searched(line)}")
    if git("rev-parse", f"origin/{line}").strip() != base:
        raise Refused(f"the commit is not one step ahead of {line}: the line moved, propose again")

    def of(rev: str, path: str) -> str:
        return git("show", f"{rev}:{path}")

    files = [PYPROJECT, CHANGELOG, POINTER]
    if git("ls-tree", base, "--", LOCK).strip():
        files.append(LOCK)
    only_the_follow(git("diff", "--name-only", base, head).split(), {p: of(base, p) for p in files},
                    {p: of(head, p) for p in files}, releases)
    if pinned(of(head, PYPROJECT)) != version:
        raise Refused(f"{args.branch} names invisible-core {version} and its commit pins another")
    tag, why = release_line.tree_decision(line, head, lambda path: of(head, path))
    print(why)
    if not tag:
        raise Refused("the commit asks for no release")
    tree = git("rev-parse", f"{head}^{{tree}}").strip()
    run = line_proof.proving_run(os.environ["GITHUB_REPOSITORY"], tree, api=gh_api)
    if run is None:
        raise Refused(f"no green run of tests.yml on a line of the engine has the tree {tree}. Prove it, wait for the "
                      f"round, then advance again: {to_be_proved(args.branch)}")
    print(f"run {run} of tests.yml proved tree {tree} on a line of the engine")
    title = git("log", "-1", "--format=%s", head).strip()
    say(f"Open and merge the pull request of the release: {pull_request(line, args.branch, title)}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("propose")
    advance = sub.add_parser("advance")
    advance.add_argument("--branch", required=True)
    args = ap.parse_args(argv)
    try:
        (cmd_propose if args.cmd == "propose" else cmd_advance)(args)
    except (Refused, release_line.Refused) as why:
        print(f"::error::{why}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
