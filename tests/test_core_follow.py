"""A release line follows invisible-core on the one road of every release: what `scripts/core_follow.py` writes, what it
refuses, and that the line is offered a pull request only with the proof of a line of the engine. Both lines take a pull
request merged by squash and nothing else: the same files arrive under another sha."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("core_follow", ROOT / "scripts" / "core_follow.py")
cf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cf)

PYPROJECT = ('[project]\nname = "invisible-puppeteer"\nversion = "77.12.0"\ndependencies = [\n'
             '    "invisible_core==77.91.0",\n]\n')
CHANGELOG = "# Changelog\n\n## [Unreleased]\n\n### Added\n- a thing\n\n## [77.12.0] - 2026-12-22\n"
BYTES = b"the wheel of 77.92.0"
DIGEST = hashlib.sha256(BYTES).hexdigest()
WHEEL = [{"filename": "x.whl", "yanked": False, "digests": {"sha256": DIGEST}}]
RELEASES = {"77.90.0": WHEEL, "77.92.0": WHEEL, "78.1.0": WHEEL}
OLD_COMMIT, NEW_COMMIT = "a" * 40, "b" * 40
POINTER = {"line": "engine/firefox-77", "run_id": 5, "seal_tag": "firefox-77", "core_run": 7, "core_commit": OLD_COMMIT}
RUN = {"repository": {"full_name": "oss-invisible/core"}, "head_repository": {"full_name": "oss-invisible/core"},
       "path": ".github/workflows/ci.yml", "event": "push", "status": "completed", "conclusion": "success",
       "head_branch": "engine/firefox-77", "head_sha": NEW_COMMIT}
NAMES = ["CHANGELOG.md", "ci/engine-candidate.json", "ci/py-lock/core.txt", "pyproject.toml"]
LINE_NAME = "release/77.x"


def text_of(pointer: dict) -> str:
    return json.dumps(pointer, indent=2) + "\n"


FOLLOWED = dict(POINTER, core_run=8, core_commit=NEW_COMMIT)


class Outside:
    """GitHub and the index, as the scripts ask them. Every answer can be changed by a test."""

    def __init__(self, monkeypatch):
        self.run = dict(RUN)
        self.built = "invisible_core-77.92.0-py3-none-any.whl"
        self.bytes = BYTES
        self.attested = True
        self.proved_tree = None
        self.releases = RELEASES
        monkeypatch.setattr(cf, "index_releases", lambda: self.releases)
        monkeypatch.setattr(cf.release_lock, "index_release", lambda version: {"urls": self.releases[version]})
        monkeypatch.setattr(cf.release_lock, "gh", self.gh)
        monkeypatch.setattr(cf, "gh_api", self.api)
        monkeypatch.setattr(cf.release_line, "on_index", lambda package, version: package == "invisible-core")
        monkeypatch.setenv("GITHUB_REPOSITORY", "oss-invisible/puppeteer")

    def gh(self, *args):
        if args[:2] == ("run", "download"):
            directory = Path(args[args.index("-D") + 1])
            (directory / self.built).write_bytes(self.bytes)
        elif args[:2] == ("attestation", "verify"):
            if not self.attested or args[args.index("--source-digest") + 1] != self.run["head_sha"]:
                raise subprocess.CalledProcessError(1, "gh")
        else:
            raise AssertionError(args)

    def api(self, path):
        if path.startswith("repos/oss-invisible/core/actions/workflows/ci.yml/runs?"):
            assert "branch=engine/firefox-77&" in path
            return {"workflow_runs": [dict(self.run, id=8)]}
        if path.startswith("repos/oss-invisible/core/actions/runs/"):
            return dict(self.run, id=int(path.rsplit("/", 1)[1]))
        assert path.startswith("repos/oss-invisible/puppeteer/actions/workflows/tests.yml/runs?"), path
        runs = [] if self.proved_tree is None else [
            {"id": 9, "head_branch": "engine/firefox-77", "head_commit": {"tree_id": self.proved_tree}}]
        return {"workflow_runs": runs}


@pytest.fixture
def outside(monkeypatch):
    return Outside(monkeypatch)


def git(where: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(where), *args], check=True, capture_output=True, text=True,
                          encoding="utf-8").stdout.strip()


def put(where: Path, files: dict) -> None:
    for name, text in files.items():
        path = where / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")


@pytest.fixture
def repo(monkeypatch, tmp_path):
    """A clone checked out on release/77.x, whose origin has the line and engine/firefox-77 on the same commit."""
    for name, value in (("AUTHOR_NAME", "t"), ("AUTHOR_EMAIL", "t@t"), ("COMMITTER_NAME", "t"), ("COMMITTER_EMAIL", "t@t")):
        monkeypatch.setenv("GIT_" + name, value)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    subprocess.run(["git", "init", "--quiet", "--bare", str(origin)], check=True)
    subprocess.run(["git", "init", "--quiet", str(work)], check=True)
    git(work, "remote", "add", "origin", str(origin))
    git(work, "config", "core.autocrlf", "false")
    git(work, "checkout", "--quiet", "-b", "line")
    put(work, {"pyproject.toml": PYPROJECT, "CHANGELOG.md": CHANGELOG,
               "PUBLISHED.json": json.dumps({"released": [{"version": "77.12.0"}]}),
               "ci/py-lock/core.txt": "invisible-core==77.91.0\n", "ci/engine-candidate.json": text_of(POINTER)})
    git(work, "add", "-A")
    git(work, "commit", "--quiet", "-m", "line")
    git(work, "push", "--quiet", "origin", "HEAD:refs/heads/release/77.x", "HEAD:refs/heads/engine/firefox-77")
    git(work, "fetch", "--quiet", "origin")
    monkeypatch.chdir(work)
    return work


def head_of(repo: Path, branch: str) -> str:
    return git(repo, "ls-remote", "origin", "refs/heads/" + branch).split()[0]


def follows(repo: Path) -> set:
    return set(re.findall(r"refs/heads/(follow/\S+)", git(repo, "ls-remote", "--heads", "origin")))


def proposed(repo: Path) -> str:
    """Run propose and give the name of the branch it pushed."""
    before = follows(repo)
    assert cf.main(["propose"]) == 0
    found = sorted(follows(repo) - before)
    assert len(found) == 1, found
    return found[0]


def opens(base: str, head: str, title: str) -> str:
    return 'gh pr create -R oss-invisible/puppeteer --base %s --head %s --title "%s" --body ""' % (base, head, title)


def into_the_engine(branch: str) -> str:
    return opens("engine/firefox-77", "engine-" + branch, "follow invisible-core " + branch.split("-")[1])


def squash(repo: Path, branch: str, into: str) -> str:
    """The merge button where only a squash is allowed: the files of the pull request on the line, under a commit of its
    own. A conflict is red here."""
    git(repo, "fetch", "--quiet", "origin")
    tree = git(repo, "merge-tree", "--write-tree", "origin/" + into, "origin/" + branch).split()[0]
    commit = git(repo, "commit-tree", tree, "-p", "origin/" + into, "-m", "squash of %s into %s" % (branch, into))
    git(repo, "push", "--quiet", "origin", "%s:refs/heads/%s" % (commit, into))
    return commit


def merged_in_the_engine(repo: Path, said: str) -> str:
    """The maintainer runs the command that was printed, and the repository deletes the head of a merged pull request.
    Gives the commit of the squash."""
    base, head = re.search(r"gh pr create -R \S+ --base (engine/\S+) --head (\S+) ", said).groups()
    commit = squash(repo, head, base)
    git(repo, "push", "--quiet", "origin", "--delete", head)
    return commit


def proved(repo: Path, outside, branch: str) -> str:
    """The proof of a line for the tree of `branch`; gives the commit of the branch."""
    git(repo, "fetch", "--quiet", "origin")
    outside.proved_tree = git(repo, "rev-parse", "origin/%s^{tree}" % branch)
    return head_of(repo, branch)


def test_the_follow_writes_the_pin_the_next_number_and_a_dated_entry():
    pyproject, changelog, number = cf.follow(PYPROJECT, CHANGELOG, "77.92.0", "2026-12-24")
    assert number == "77.13.0"
    assert pyproject == PYPROJECT.replace("77.12.0", "77.13.0").replace("77.91.0", "77.92.0")
    assert changelog == CHANGELOG.replace(
        "## [Unreleased]\n", "## [Unreleased]\n\n## [77.13.0] - 2026-12-24\n\nRequires invisible-core 77.92.0.\n")


def test_the_newest_core_is_of_the_same_engine_and_installable():
    releases = {"77.9.0": WHEEL, "77.92.0": WHEEL, "77.93.0": [{"filename": "x.whl", "yanked": True}],
                "77.94.0": [{"filename": "x.tar.gz"}], "78.1.0": WHEEL, "77.95.0rc1": WHEEL, "77.96.0": []}
    assert cf.newest(releases, "77") == "77.92.0"
    assert cf.newest(releases, "79") is None


def test_propose_commits_the_pin_the_lock_and_the_run_of_the_new_core(repo, outside):
    line = head_of(repo, LINE_NAME)
    branch = proposed(repo)
    assert branch == "follow/core-77.92.0-" + line[:8]
    git(repo, "fetch", "--quiet", "origin")
    assert git(repo, "diff", "--name-only", line, "origin/" + branch).split() == NAMES
    assert git(repo, "show", "origin/%s:ci/engine-candidate.json" % branch) + "\n" == text_of(FOLLOWED)
    assert head_of(repo, LINE_NAME) == line == head_of(repo, "engine/firefox-77"), "propose moves no line"
    assert head_of(repo, "engine-" + branch) == head_of(repo, branch), "the head of the pull request into the engine"


def test_advance_still_reads_its_branch_after_the_merge_into_the_engine_deleted_the_head(repo, outside, capsys):
    branch = proposed(repo)
    merged_in_the_engine(repo, capsys.readouterr().out)
    proved(repo, outside, branch)
    capsys.readouterr()
    assert cf.main(["advance", "--branch", branch]) == 0
    assert opens(LINE_NAME, branch, "release 77.13.0: requires invisible-core 77.92.0") in capsys.readouterr().out


def test_a_second_propose_names_the_branch_that_is_there(repo, outside, capsys):
    branch = proposed(repo)
    sha = head_of(repo, branch)
    git(repo, "checkout", "--quiet", "--detach", "origin/release/77.x")
    capsys.readouterr()
    assert cf.main(["propose"]) == 0
    said = capsys.readouterr().out
    assert into_the_engine(branch) in said and head_of(repo, branch) == sha


def test_advance_prints_the_pull_request_of_the_line_once_a_line_of_the_engine_proved_it(repo, outside, capsys,
                                                                                         monkeypatch, tmp_path):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    branch = proposed(repo)
    sha = proved(repo, outside, branch)
    line = head_of(repo, LINE_NAME)
    capsys.readouterr()
    assert cf.main(["advance", "--branch", branch]) == 0
    said = capsys.readouterr().out
    command = opens(LINE_NAME, branch, "release 77.13.0: requires invisible-core 77.92.0")
    assert command in said and command in summary.read_text(encoding="utf-8")
    assert sha in said, "it says which commit it read"
    assert head_of(repo, LINE_NAME) == line, "the line moves by its pull request"
    assert git(repo, "ls-remote", "--tags", "origin") == "", "publish.yml cuts the tag, after the upload"
    # run again after the merge: the line holds the files, under the sha of the squash
    merged = squash(repo, branch, LINE_NAME)
    assert merged != sha
    capsys.readouterr()
    assert cf.main(["advance", "--branch", branch]) == 0
    assert "gh pr create" not in capsys.readouterr().out and head_of(repo, LINE_NAME) == merged


def followed_through_both_lines(repo: Path, outside) -> None:
    """One whole follow: proposed, into the line of the engine, proved there, into the release line."""
    branch = proposed(repo)
    merged_in_the_engine(repo, into_the_engine(branch))
    proved(repo, outside, branch)
    assert cf.main(["advance", "--branch", branch]) == 0
    squash(repo, branch, LINE_NAME)
    git(repo, "fetch", "--quiet", "origin")
    git(repo, "checkout", "--quiet", "--detach", "origin/release/77.x")


def a_newer_core(outside) -> None:
    """A core newer than the one just followed, built by another run."""
    outside.releases = dict(RELEASES, **{"77.93.0": WHEEL})
    outside.built = "invisible_core-77.93.0-py3-none-any.whl"
    outside.run["head_sha"] = "e" * 40


def test_the_next_follow_is_proposed_after_two_squashes_and_merges_without_a_conflict(repo, outside):
    followed_through_both_lines(repo, outside)
    engine = head_of(repo, "engine/firefox-77")
    held = subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", engine, "origin/release/77.x"])
    assert held.returncode == 1, "the two lines hold the same files under two histories"
    a_newer_core(outside)
    branch = proposed(repo)
    git(repo, "fetch", "--quiet", "origin")
    assert engine in git(repo, "rev-parse", "origin/%s^@" % branch).split()
    tree = git(repo, "rev-parse", "origin/%s^{tree}" % branch)
    assert git(repo, "rev-parse", merged_in_the_engine(repo, into_the_engine(branch)) + "^{tree}") == tree
    proved(repo, outside, branch)
    assert cf.main(["advance", "--branch", branch]) == 0
    assert git(repo, "rev-parse", squash(repo, branch, LINE_NAME) + "^{tree}") == tree


def engine_takes(repo: Path, *commands) -> None:
    git(repo, "fetch", "--quiet", "origin")
    git(repo, "checkout", "--quiet", "--detach", "origin/engine/firefox-77")
    put(repo, {"other.txt": "x\n"})
    git(repo, "add", "other.txt")
    git(repo, "commit", "--quiet", "-m", "work on the engine line")
    for command in commands:
        git(repo, *command)
    git(repo, "push", "--quiet", "origin", "HEAD:refs/heads/engine/firefox-77")
    git(repo, "checkout", "--quiet", "--detach", "origin/release/77.x")


def test_work_of_the_engine_line_still_stops_the_proposal_after_a_squash(repo, outside, capsys):
    followed_through_both_lines(repo, outside)
    engine_takes(repo)
    a_newer_core(outside)
    before = follows(repo)
    capsys.readouterr()
    assert cf.main(["propose"]) == 1
    assert "engine/firefox-77" in capsys.readouterr().out and follows(repo) == before


def test_work_taken_back_on_the_engine_line_leaves_the_files_of_the_release(repo, outside):
    followed_through_both_lines(repo, outside)
    engine_takes(repo, ("revert", "--no-edit", "HEAD"))
    a_newer_core(outside)
    branch = proposed(repo)
    tree = git(repo, "rev-parse", "origin/%s^{tree}" % branch)
    assert git(repo, "rev-parse", squash(repo, branch, "engine/firefox-77") + "^{tree}") == tree


def test_advance_refuses_a_second_parent_that_holds_work_of_its_own(repo, outside, capsys):
    branch = proposed(repo)
    sha = proved(repo, outside, branch)
    line = head_of(repo, LINE_NAME)
    git(repo, "checkout", "--quiet", "--detach", sha)
    put(repo, {"other.txt": "x\n"})
    git(repo, "add", "other.txt")
    git(repo, "commit", "--quiet", "-m", "work the line does not have")
    forged = git(repo, "commit-tree", sha + "^{tree}", "-p", line, "-p", git(repo, "rev-parse", "HEAD"), "-m", "forged")
    git(repo, "push", "--quiet", "--force", "origin", "%s:refs/heads/%s" % (forged, branch))
    capsys.readouterr()
    assert cf.main(["advance", "--branch", branch]) == 1
    assert "second parent" in capsys.readouterr().out


@pytest.mark.parametrize("proof", [None, "c" * 40])  # no run of a line; a run that proved another tree
def test_advance_without_the_proof_of_that_tree_is_red_and_says_how_to_get_it(repo, outside, capsys, proof):
    branch = proposed(repo)
    line = head_of(repo, LINE_NAME)
    outside.proved_tree = proof
    capsys.readouterr()
    assert cf.main(["advance", "--branch", branch]) == 1
    said = capsys.readouterr().out
    assert head_of(repo, LINE_NAME) == line
    assert into_the_engine(branch) in said and "gh pr create -R oss-invisible/puppeteer --base release/" not in said


@pytest.mark.parametrize("branch", [
    "release/77.x", "follow/core-77.92.0", "follow/core-77.92.0-12345678x", "follow/core-77.92.0-1234567",
    "follow/core-77.92.0-12345678/../../release/77.x", "refs/heads/follow/core-77.92.0-12345678", "follow/core-77-12345678",
])
def test_advance_reads_only_a_branch_that_propose_writes(repo, outside, capsys, branch):
    assert cf.main(["advance", "--branch", branch]) == 1
    assert "follow/core-X.Y.Z-" in capsys.readouterr().out


def test_a_branch_whose_name_does_not_tell_its_commit_is_refused(repo, outside, capsys):
    branch = proposed(repo)
    sha = proved(repo, outside, branch)
    line = head_of(repo, LINE_NAME)
    # 77.93.0 is above the pin of the line (77.91.0), so the branch is read and its commit pins another core
    for wrong in ("follow/core-77.93.0-" + line[:8], "follow/core-77.92.0-" + "0" * 8):
        git(repo, "push", "--quiet", "origin", "%s:refs/heads/%s" % (sha, wrong))
        assert cf.main(["advance", "--branch", wrong]) == 1
        assert head_of(repo, LINE_NAME) == line
    # a version the line already has is answered before the branch is read, and nothing is moved or proposed
    capsys.readouterr()
    assert cf.main(["advance", "--branch", "follow/core-77.90.0-" + line[:8]]) == 0
    said = capsys.readouterr().out
    assert "nothing left to bring" in said and "pull request" not in said
    assert head_of(repo, LINE_NAME) == line


def test_a_line_that_moved_since_the_proposal_is_not_advanced(repo, outside):
    branch = proposed(repo)
    proved(repo, outside, branch)
    git(repo, "checkout", "--quiet", "--detach", "origin/release/77.x")
    put(repo, {"other.txt": "x\n"})
    git(repo, "add", "other.txt")
    git(repo, "commit", "--quiet", "-m", "other")
    git(repo, "push", "--quiet", "origin", "HEAD:refs/heads/release/77.x")
    moved = head_of(repo, LINE_NAME)
    assert cf.main(["advance", "--branch", branch]) == 1
    assert head_of(repo, LINE_NAME) == moved


def test_a_line_of_the_engine_that_the_release_line_does_not_hold_stops_the_proposal(repo, outside, capsys):
    put(repo, {"other.txt": "x\n"})
    git(repo, "add", "other.txt")
    git(repo, "commit", "--quiet", "-m", "work on the engine line")
    git(repo, "push", "--quiet", "origin", "HEAD:refs/heads/engine/firefox-77")
    git(repo, "checkout", "--quiet", "--detach", "origin/release/77.x")
    assert cf.main(["propose"]) == 1
    assert "engine/firefox-77" in capsys.readouterr().out
    assert "follow/" not in git(repo, "ls-remote", "--heads", "origin")


def test_a_line_without_the_lock_of_the_core_follows_without_it(repo, outside, capsys):
    git(repo, "rm", "--quiet", "ci/py-lock/core.txt")
    git(repo, "commit", "--quiet", "-m", "a line cut before the lock")
    git(repo, "push", "--quiet", "origin", "HEAD:refs/heads/release/77.x", "HEAD:refs/heads/engine/firefox-77")
    git(repo, "fetch", "--quiet", "origin")
    branch = proposed(repo)
    sha = proved(repo, outside, branch)
    git(repo, "fetch", "--quiet", "origin")
    assert git(repo, "diff", "--name-only", "origin/release/77.x", sha).split() == [
        n for n in NAMES if n != "ci/py-lock/core.txt"]
    capsys.readouterr()
    assert cf.main(["advance", "--branch", branch]) == 0
    assert opens(LINE_NAME, branch, "release 77.13.0: requires invisible-core 77.92.0") in capsys.readouterr().out


def breaks(name, value):
    def apply(outside):
        if name in ("built", "bytes", "attested"):
            setattr(outside, name, value)
        else:
            outside.run[name] = value
    return apply


@pytest.mark.parametrize("broken, said", [
    (breaks("head_branch", "engine/firefox-78"), "head_branch"),
    (breaks("head_branch", "main"), "head_branch"),
    (breaks("conclusion", "failure"), "conclusion"),
    (breaks("event", "pull_request"), "event"),
    (breaks("path", ".github/workflows/other.yml"), "path"),
    (breaks("head_repository", {"full_name": "someone/core"}), "head_repository"),
    (breaks("built", "invisible_core-77.93.0-py3-none-any.whl"), "built 77.93.0"),
    (breaks("bytes", b"built again"), "the index does not serve"),
    (breaks("attested", False), "attestation"),
])
def test_a_run_of_the_core_that_is_not_the_published_one_stops_the_proposal(repo, outside, capsys, broken, said):
    broken(outside)
    assert cf.main(["propose"]) == 1
    assert said in capsys.readouterr().out
    assert "follow/" not in git(repo, "ls-remote", "--heads", "origin")


@pytest.mark.parametrize("broken", [breaks("head_branch", "engine/firefox-78"), breaks("bytes", b"built again"),
                                    breaks("attested", False), breaks("head_sha", "d" * 40)])
def test_advance_asks_the_run_of_the_core_again(repo, outside, broken):
    branch = proposed(repo)
    proved(repo, outside, branch)
    line = head_of(repo, LINE_NAME)
    broken(outside)
    assert cf.main(["advance", "--branch", branch]) == 1
    assert head_of(repo, LINE_NAME) == line


def takes(outside, version: str, commit: str) -> None:
    """The index serves one core more, built by another run of its line."""
    outside.releases = dict(outside.releases, **{version: WHEEL})
    outside.built = f"invisible_core-{version}-py3-none-any.whl"
    outside.run["head_sha"] = commit


def commit_on(repo: Path, line: str, files: dict) -> str:
    """One more commit on a line of origin; the clone is left checked out on the release line."""
    git(repo, "fetch", "--quiet", "origin")
    git(repo, "checkout", "--quiet", "--detach", "origin/" + line)
    put(repo, files)
    git(repo, "add", *files)
    git(repo, "commit", "--quiet", "-m", "one more commit on " + line)
    git(repo, "push", "--quiet", "origin", "HEAD:refs/heads/" + line)
    git(repo, "fetch", "--quiet", "origin")
    git(repo, "checkout", "--quiet", "--detach", "origin/" + LINE_NAME)
    return head_of(repo, line)


def tree_of(repo: Path, commit: str) -> str:
    return git(repo, "rev-parse", commit + "^{tree}")


@pytest.mark.parametrize("newer", [False, True], ids=["the same core", "a newer core"])
@pytest.mark.parametrize("before", [False, True], ids=["a fresh line", "after a follow through both lines"])
def test_propose_replaces_a_follow_the_engine_line_took_and_the_release_line_did_not(repo, outside, capsys, before, newer):
    core = "77.92.0"
    if before:
        followed_through_both_lines(repo, outside)
        core = "77.93.0"
        takes(outside, core, "e" * 40)
    merged_in_the_engine(repo, into_the_engine(proposed(repo)))
    moved = commit_on(repo, LINE_NAME, {"record.txt": "a publication records itself\n"})
    if newer:
        core = "77.95.0"
        takes(outside, core, "f" * 40)
    engine = head_of(repo, "engine/firefox-77")
    capsys.readouterr()
    assert cf.main(["propose"]) == 0, capsys.readouterr().out
    name = f"follow/core-{core}-{moved[:8]}"
    git(repo, "fetch", "--quiet", "origin")
    head = head_of(repo, name)
    assert head_of(repo, "engine-" + name) == head
    assert git(repo, "rev-parse", head + "^@").split() == [moved, engine]
    assert (head_of(repo, "engine/firefox-77"), head_of(repo, LINE_NAME)) == (engine, moved), "propose moves no line"
    assert git(repo, "diff", "--name-only", moved, head).split() == NAMES
    assert tree_of(repo, merged_in_the_engine(repo, into_the_engine(name))) == tree_of(repo, head)
    proved(repo, outside, name)
    capsys.readouterr()
    assert cf.main(["advance", "--branch", name]) == 0, capsys.readouterr().out
    assert f"--base {LINE_NAME} --head {name} " in capsys.readouterr().out


@pytest.mark.parametrize("more", ["a file of the product", "a line more in a file of the follow",
                                  "a newer core than the index offers"])
def test_propose_does_not_replace_what_is_more_than_an_earlier_follow(repo, outside, capsys, more):
    if more == "a newer core than the index offers":
        takes(outside, "77.93.0", "e" * 40)
    merged_in_the_engine(repo, into_the_engine(proposed(repo)))
    commit_on(repo, LINE_NAME, {"record.txt": "a publication records itself\n"})
    if more == "a file of the product":
        commit_on(repo, "engine/firefox-77", {"other.txt": "x\n"})
    elif more == "a line more in a file of the follow":
        git(repo, "fetch", "--quiet", "origin")
        held = git(repo, "show", "origin/engine/firefox-77:CHANGELOG.md")
        commit_on(repo, "engine/firefox-77", {"CHANGELOG.md": held + "\n- written on the engine line\n"})
    else:
        outside.releases = RELEASES
        outside.built = "invisible_core-77.92.0-py3-none-any.whl"
        outside.run["head_sha"] = NEW_COMMIT
    git(repo, "checkout", "--quiet", "--detach", "origin/" + LINE_NAME)
    before = follows(repo)
    capsys.readouterr()
    assert cf.main(["propose"]) == 1
    assert "engine/firefox-77 holds work" in capsys.readouterr().out and follows(repo) == before


def test_the_refusal_says_how_far_back_an_earlier_follow_is_looked_for(repo, outside, capsys, monkeypatch):
    merged_in_the_engine(repo, into_the_engine(proposed(repo)))
    moved = commit_on(repo, LINE_NAME, {"record.txt": "a publication records itself\n"})
    said = "looked for in the last 1 states of release/77.x"
    with monkeypatch.context() as short:
        short.setattr(cf, "LOOK_BACK", 1)
        before = follows(repo)
        capsys.readouterr()
        assert cf.main(["propose"]) == 1
        assert said in capsys.readouterr().out and follows(repo) == before
    assert cf.main(["propose"]) == 0, capsys.readouterr().out
    name = f"follow/core-77.92.0-{moved[:8]}"
    proved(repo, outside, name)
    monkeypatch.setattr(cf, "LOOK_BACK", 1)
    capsys.readouterr()
    assert cf.main(["advance", "--branch", name]) == 1
    assert said in capsys.readouterr().out


@pytest.mark.parametrize("pinned_now", ["77.92.0", "77.93.0"], ids=["the same core", "a newer core"])
def test_advance_says_green_once_the_release_line_pins_the_core(repo, outside, capsys, pinned_now):
    branch = proposed(repo)
    merged_in_the_engine(repo, into_the_engine(branch))
    proved(repo, outside, branch)
    assert cf.main(["advance", "--branch", branch]) == 0
    squash(repo, branch, LINE_NAME)
    git(repo, "push", "--quiet", "origin", "--delete", branch)
    git(repo, "fetch", "--quiet", "--prune", "origin")
    if pinned_now != "77.92.0":
        held = git(repo, "show", f"origin/{LINE_NAME}:pyproject.toml")
        commit_on(repo, LINE_NAME, {"pyproject.toml": held.replace("77.92.0", pinned_now) + "\n"})
    before = head_of(repo, LINE_NAME)
    capsys.readouterr()
    assert cf.main(["advance", "--branch", branch]) == 0, capsys.readouterr().out
    said = capsys.readouterr().out
    assert f"{LINE_NAME} pins invisible-core {pinned_now}" in said and "gh pr create" not in said
    assert head_of(repo, LINE_NAME) == before


def test_advance_is_red_on_a_branch_that_is_not_there_and_whose_core_the_line_lacks(repo, outside, capsys):
    name = f"follow/core-77.92.0-{head_of(repo, LINE_NAME)[:8]}"
    capsys.readouterr()
    assert cf.main(["advance", "--branch", name]) == 1
    assert f"there is no branch {name}" in capsys.readouterr().out


def test_advance_does_not_call_merged_a_follow_the_release_line_took_back(repo, outside, capsys):
    branch = proposed(repo)
    proved(repo, outside, branch)
    merged = squash(repo, branch, LINE_NAME)
    git(repo, "fetch", "--quiet", "origin")
    git(repo, "checkout", "--quiet", "--detach", merged)
    git(repo, "revert", "--no-edit", "HEAD")
    git(repo, "push", "--quiet", "origin", "HEAD:refs/heads/" + LINE_NAME)
    capsys.readouterr()
    assert cf.main(["advance", "--branch", branch]) == 1
    assert "the line moved" in capsys.readouterr().out


def the_follow(**changes):
    pyproject, changelog, _ = cf.follow(PYPROJECT, CHANGELOG, "77.92.0", "2026-12-24")
    head = {"pyproject.toml": pyproject, "CHANGELOG.md": changelog,
            "ci/py-lock/core.txt": cf.release_lock.core_lock("77.92.0", WHEEL), "ci/engine-candidate.json": text_of(FOLLOWED)}
    head.update(changes)
    return head


LINE_FILES = {"pyproject.toml": PYPROJECT, "CHANGELOG.md": CHANGELOG, "ci/py-lock/core.txt": "invisible-core==77.91.0\n",
              "ci/engine-candidate.json": text_of(POINTER)}


def test_the_commit_that_is_the_follow_passes(outside):
    cf.only_the_follow(NAMES, LINE_FILES, the_follow(), RELEASES)


HEAD = the_follow()


@pytest.mark.parametrize("names, changes", [
    (NAMES + ["src/x.py"], {}),
    (NAMES, {"pyproject.toml": HEAD["pyproject.toml"] + "# one more line\n"}),
    (NAMES, {"CHANGELOG.md": HEAD["CHANGELOG.md"] + "- one more line\n"}),
    (NAMES, {"pyproject.toml": HEAD["pyproject.toml"].replace("77.13.0", "77.20.0")}),
    (NAMES, {"pyproject.toml": HEAD["pyproject.toml"].replace("77.92.0", "78.1.0")}),
    (NAMES, {"pyproject.toml": HEAD["pyproject.toml"].replace("77.92.0", "77.90.0")}),
    # the lock of the core: left out, of another version, with a hash the index does not give, with a line more
    ([n for n in NAMES if n != "ci/py-lock/core.txt"], {}),
    (NAMES, {"ci/py-lock/core.txt": HEAD["ci/py-lock/core.txt"].replace("77.92.0", "77.90.0")}),
    (NAMES, {"ci/py-lock/core.txt": HEAD["ci/py-lock/core.txt"].replace(DIGEST, "e" * 64)}),
    (NAMES, {"ci/py-lock/core.txt": HEAD["ci/py-lock/core.txt"] + "six==1.17.0\n"}),
    # the pointer: a third field, a field gone, a field more, another layout, left out
    (NAMES, {"ci/engine-candidate.json": text_of(dict(FOLLOWED, run_id=6))}),
    (NAMES, {"ci/engine-candidate.json": text_of({k: v for k, v in FOLLOWED.items() if k != "seal_tag"})}),
    (NAMES, {"ci/engine-candidate.json": text_of(dict(FOLLOWED, wrapper_run=1))}),
    (NAMES, {"ci/engine-candidate.json": json.dumps(FOLLOWED) + "\n"}),
    ([n for n in NAMES if n != "ci/engine-candidate.json"], {}),
])
def test_any_other_line_stops_it(outside, names, changes):
    with pytest.raises(cf.Refused):
        cf.only_the_follow(names, LINE_FILES, the_follow(**changes), RELEASES)


def test_a_core_the_index_has_no_wheel_for_stops_it(outside):
    with pytest.raises(cf.Refused):
        cf.only_the_follow(NAMES, LINE_FILES, the_follow(), {})


def workflow() -> str:
    return (ROOT / ".github" / "workflows" / "core-follow.yml").read_text(encoding="utf-8").replace("\r\n", "\n")


def test_the_follow_has_one_road_and_it_is_the_one_of_every_release():
    text = workflow()
    on, jobs = text.split("\njobs:\n", 1)
    assert "\n      expect:\n" in on and "\n      branch:\n" in on
    assert re.findall(r"(?m)^  ([a-z]+):$", jobs) == ["propose", "advance"]
    # no round of its own, no tag, and nothing started: publish.yml starts from the push the merge of the pull request makes
    assert "uses: ./" not in jobs and "refs/tags" not in jobs and "release_line.py" not in jobs
    assert "gh workflow run" not in jobs and "gh pr create" not in jobs
    for job in jobs.split("\n  advance:\n"):
        assert "github.ref_name == github.event.repository.default_branch && inputs.branch " in job
        assert "GH_TOKEN: ${{ github.token }}" in job and "attestations: read" in job
    advance = jobs.split("\n  advance:\n", 1)[1]
    assert "core_follow.py advance --branch" in advance
    assert "contents: write" not in advance and "actions: write" not in advance, "advance writes nothing"
    assert "if: " not in advance.split("\n    steps:\n", 1)[1], "a refused advance stops the job"


def test_it_waits_for_the_core_it_was_told_to_expect():
    propose = workflow().split("\n  propose:\n", 1)[1].split("\n  advance:\n", 1)[0]
    assert propose.index('ci_index_wait.py "invisible-core==$EXPECT"') < propose.index("core_follow.py\" propose")
    # the scripts are those of the default branch; the line is a tree they work on
    assert 'python "$GITHUB_WORKSPACE/scripts/core_follow.py" propose' in propose
