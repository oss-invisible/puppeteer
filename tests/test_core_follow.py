"""A release line follows invisible-core on the one road of every release: what `scripts/core_follow.py` writes, what it
refuses, and that the line moves only with the proof of a line of the engine."""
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
        monkeypatch.setattr(cf, "index_releases", lambda: RELEASES)
        monkeypatch.setattr(cf.release_lock, "index_release", lambda version: {"urls": RELEASES[version]})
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


def proposed(repo: Path) -> str:
    """Run propose and give the name of the branch it pushed."""
    assert cf.main(["propose"]) == 0
    found = re.findall(r"refs/heads/(follow/\S+)", git(repo, "ls-remote", "--heads", "origin"))
    assert len(found) == 1, found
    return found[0]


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


def test_a_second_propose_names_the_branch_that_is_there(repo, outside, capsys):
    branch = proposed(repo)
    sha = head_of(repo, branch)
    git(repo, "checkout", "--quiet", "--detach", "origin/release/77.x")
    capsys.readouterr()
    assert cf.main(["propose"]) == 0
    said = capsys.readouterr().out
    assert "git push origin %s:refs/heads/engine/firefox-77" % sha in said and head_of(repo, branch) == sha


def test_advance_takes_what_propose_committed_once_a_line_proved_it(repo, outside, capsys):
    branch = proposed(repo)
    sha = proved(repo, outside, branch)
    capsys.readouterr()
    assert cf.main(["advance", "--branch", branch]) == 0
    said = capsys.readouterr().out
    assert head_of(repo, LINE_NAME) == sha
    assert "line=release/77.x" in said and sha in said, "it says which commit it read"
    assert git(repo, "ls-remote", "--tags", "origin") == "", "publish.yml cuts the tag, after the upload"
    # run again, after publish.yml did not start: the line is already there
    assert cf.main(["advance", "--branch", branch]) == 0
    assert head_of(repo, LINE_NAME) == sha


@pytest.mark.parametrize("proof", [None, "c" * 40])  # no run of a line; a run that proved another tree
def test_advance_without_the_proof_of_that_tree_is_red_and_says_how_to_get_it(repo, outside, capsys, proof):
    branch = proposed(repo)
    line, sha = head_of(repo, LINE_NAME), head_of(repo, branch)
    outside.proved_tree = proof
    capsys.readouterr()
    assert cf.main(["advance", "--branch", branch]) == 1
    said = capsys.readouterr().out
    assert head_of(repo, LINE_NAME) == line
    assert "git fetch origin %s && git push origin %s:refs/heads/engine/firefox-77" % (branch, sha) in said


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
    for wrong in ("follow/core-77.90.0-" + line[:8], "follow/core-77.92.0-" + "0" * 8):
        git(repo, "push", "--quiet", "origin", "%s:refs/heads/%s" % (sha, wrong))
        assert cf.main(["advance", "--branch", wrong]) == 1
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


def test_a_line_without_the_lock_of_the_core_follows_without_it(repo, outside):
    git(repo, "rm", "--quiet", "ci/py-lock/core.txt")
    git(repo, "commit", "--quiet", "-m", "a line cut before the lock")
    git(repo, "push", "--quiet", "origin", "HEAD:refs/heads/release/77.x", "HEAD:refs/heads/engine/firefox-77")
    git(repo, "fetch", "--quiet", "origin")
    branch = proposed(repo)
    sha = proved(repo, outside, branch)
    git(repo, "fetch", "--quiet", "origin")
    assert git(repo, "diff", "--name-only", "origin/release/77.x", sha).split() == [
        n for n in NAMES if n != "ci/py-lock/core.txt"]
    assert cf.main(["advance", "--branch", branch]) == 0
    assert head_of(repo, LINE_NAME) == sha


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
    # no round of its own, no tag, and publish.yml started on the release line, which is all its environment admits
    assert "uses: ./" not in jobs and "refs/tags" not in jobs and "release_line.py" not in jobs
    assert re.findall(r"gh workflow run .*", jobs) == ['gh workflow run publish.yml --ref "$LINE"']
    for job in jobs.split("\n  advance:\n"):
        assert "github.ref_name == github.event.repository.default_branch && inputs.branch " in job
        assert "GH_TOKEN: ${{ github.token }}" in job and "attestations: read" in job
    advance = jobs.split("\n  advance:\n", 1)[1]
    assert advance.index("core_follow.py advance --branch") < advance.index("gh workflow run publish.yml")
    assert "if: " not in advance.split("\n    steps:\n", 1)[1], "a refused advance stops the job"


def test_it_waits_for_the_core_it_was_told_to_expect():
    propose = workflow().split("\n  propose:\n", 1)[1].split("\n  advance:\n", 1)[0]
    assert propose.index('ci_index_wait.py "invisible-core==$EXPECT"') < propose.index("core_follow.py\" propose")
    # the scripts are those of the default branch; the line is a tree they work on
    assert 'python "$GITHUB_WORKSPACE/scripts/core_follow.py" propose' in propose
