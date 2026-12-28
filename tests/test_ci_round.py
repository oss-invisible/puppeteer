"""scripts/ci_round.py: a round is reused only on the proof of a green run of a pull request or of the queue with the same key."""
from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ci_round", ROOT / "scripts" / "ci_round.py")
ci_round = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci_round)

REPO = "oss-invisible/puppeteer"
IMAGES = {"linux": "ubuntu-1", "windows": "windows-1"}
RUN = {"id": 7, "path": ".github/workflows/tests.yml", "event": "pull_request", "conclusion": "success",
       "head_repository": {"full_name": REPO}}


def api_of(run=RUN, **artifact):
    listed = {"artifacts": [dict({"expired": False, "workflow_run": {"id": 7, "repository_id": 1, "head_repository_id": 1}}, **artifact)]}
    return lambda path: listed if "/artifacts?" in path else run


def test_a_key_needs_every_part():
    full = ci_round.key_of("tree", "judge", IMAGES, ["pytest==9.0.0"])
    assert len(full) == 64
    assert ci_round.key_of("", "judge", IMAGES, ["pytest==9.0.0"]) == ""
    assert ci_round.key_of("tree", "", IMAGES, ["pytest==9.0.0"]) == ""
    assert ci_round.key_of("tree", "judge", dict(IMAGES, windows=""), ["pytest==9.0.0"]) == ""
    assert ci_round.key_of("tree", "judge", IMAGES, []) == ""


@pytest.mark.parametrize("changed", [
    ("other", "judge", IMAGES, ["pytest==9.0.0"]),
    ("tree", "other", IMAGES, ["pytest==9.0.0"]),
    ("tree", "judge", dict(IMAGES, linux="ubuntu-2"), ["pytest==9.0.0"]),
    ("tree", "judge", IMAGES, ["pytest==9.0.1"]),
])
def test_every_part_changes_the_key(changed):
    assert ci_round.key_of(*changed) != ci_round.key_of("tree", "judge", IMAGES, ["pytest==9.0.0"])


def test_what_the_jobs_install_is_in_the_key():
    wanted = ci_round.requirements((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert any(r.startswith("invisible_core==") for r in wanted)
    for name in ("pytest", "hatchling", "ruff", "build", "twine"):
        assert any(r.startswith(name) for r in wanted), name


def test_what_the_jobs_download_is_in_the_key():
    assert ci_round.downloaded_versions(lambda path: {"tag_name": "2026.12.01"}) == ["geoip==2026.12.01"]
    with pytest.raises(ValueError):
        ci_round.downloaded_versions(lambda path: {"tag_name": ""})


def test_a_green_run_of_a_pull_request_of_this_repository_proves():
    assert ci_round.prove(REPO, "k", api_of()) == 7
    assert ci_round.prove(REPO, "k", api_of(dict(RUN, event="merge_group"))) == 7


@pytest.mark.parametrize("api", [
    api_of(dict(RUN, conclusion="failure")),
    api_of(dict(RUN, conclusion=None)),
    api_of(dict(RUN, event="push")),
    api_of(dict(RUN, event="workflow_dispatch")),
    api_of(dict(RUN, path=".github/workflows/other.yml")),
    api_of(dict(RUN, head_repository={"full_name": "someone/puppeteer"})),
    api_of(expired=True),
    api_of(workflow_run={"id": 7, "repository_id": 1, "head_repository_id": 2}),
])
def test_nothing_else_proves(api):
    assert ci_round.prove(REPO, "k", api) is None


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    (tmp_path / "a.txt").write_text("a\n", encoding="utf-8")
    git(tmp_path, "add", "a.txt")
    git(tmp_path, "-c", "user.name=t", "-c", "user.email=t@users.noreply.github.com", "commit", "-q", "-m", "one")
    return tmp_path


def env_of(event, ref, base="HEAD"):
    return {"EVENT": event, "REF": ref, "REPO": REPO, "BASE": base, "IMAGE_LINUX": "ubuntu-1", "IMAGE_WINDOWS": "windows-1"}


def routed(repo, event, ref, api=api_of(), **env):
    return ci_round.route(dict(env_of(event, ref), **env), repo, api, lambda root: ["pytest==9.0.0"])


def test_main_and_the_queue_reuse_a_proved_key(repo):
    for event, ref in (("push", "refs/heads/main"), ("merge_group", "refs/heads/gh-readonly-queue/main/x")):
        found = routed(repo, event, ref)
        assert (found["mode"], found["run"]) == ("reuse", "7")
        assert found["key"]


def test_a_pull_request_runs_and_leaves_its_key(repo):
    found = routed(repo, "pull_request", "refs/pull/1/merge")
    assert (found["mode"], found["run"]) == ("full", "")
    assert found["key"] == routed(repo, "push", "refs/heads/main")["key"]


def test_a_round_by_hand_and_a_line_never_reuse(repo):
    for event, ref in (("workflow_dispatch", "refs/heads/main"), ("push", "refs/heads/engine/firefox-79")):
        assert routed(repo, event, ref) == {"mode": "full", "key": "", "run": ""}


def test_a_doubt_runs_the_round(repo):
    def broken(path):
        raise OSError("no network")

    assert routed(repo, "push", "refs/heads/main", broken)["mode"] == "full"
    assert routed(repo, "push", "refs/heads/main", BASE="0" * 40) == {"mode": "full", "key": "", "run": ""}
    assert routed(repo, "push", "refs/heads/main", IMAGE_WINDOWS="")["mode"] == "full"
