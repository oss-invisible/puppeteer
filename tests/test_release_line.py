"""A release is cut and recorded by the workflows: what `scripts/release_line.py` decides and what it refuses."""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("release_line", ROOT / "scripts" / "release_line.py")
rl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rl)

ASKS = dict(sha="a" * 40, version="77.13.0", published={"77.12.0"}, dated=True, tag_commit=None, tag_is_ancestor=False,
            on_index=False, pin_on_index=True)


def test_a_new_number_with_its_dated_section_is_asked():
    assert rl.decide(**ASKS)[0] is True
    assert rl.decide(**{**ASKS, "tag_commit": "a" * 40})[0] is True


@pytest.mark.parametrize("changed", [
    {"published": {"77.13.0"}},
    {"dated": False},
    {"tag_commit": "b" * 40, "tag_is_ancestor": True},
])
def test_a_commit_that_asks_for_nothing_publishes_nothing(changed):
    assert rl.decide(**{**ASKS, **changed})[0] is False


@pytest.mark.parametrize("changed", [
    {"on_index": True},
    {"tag_commit": "b" * 40},
    {"pin_on_index": False},
])
def test_a_state_that_needs_a_person_is_refused(changed):
    with pytest.raises(rl.Refused):
        rl.decide(**{**ASKS, **changed})


def test_only_a_dated_section_asks():
    assert rl.has_dated_section("## [77.13.0] - 2026-12-23\n", "77.13.0")
    assert not rl.has_dated_section("## [77.13.0]\n## [77.12.0] - 2026-12-22\n", "77.13.0")


def _run(path, conclusion="success", status="completed", event="push", at="2026-12-23T10:00:00Z", number=1):
    return dict(path=path, conclusion=conclusion, status=status, event=event, created_at=at, id=number)


TESTS, E2E = rl.ROUNDS


def test_every_round_green_is_ready():
    assert rl.rounds_are_green([_run(TESTS), _run(E2E)])[0] is True
    again = _run(E2E, at="2026-12-23T11:00:00Z", number=2)
    assert rl.rounds_are_green([_run(TESTS), _run(E2E, "failure"), again])[0] is True


@pytest.mark.parametrize("last", [
    _run(E2E, "failure"),
    _run(E2E, "cancelled"),
    _run(E2E, None, status="in_progress"),
])
def test_a_round_that_is_not_green_publishes_nothing(last):
    assert rl.rounds_are_green([_run(TESTS), last])[0] is False


@pytest.mark.parametrize("runs", [[_run(TESTS)], [_run(TESTS), _run(E2E, event="pull_request")], []])
def test_a_round_that_did_not_run_is_refused(runs):
    with pytest.raises(rl.Refused):
        rl.rounds_are_green(runs)


def test_the_rounds_are_the_workflows_that_start_the_tag():
    head = (ROOT / ".github" / "workflows" / "release-line.yml").read_text(encoding="utf-8")
    names = [re.search(r"(?m)^name: (\S+)", (ROOT / path).read_text(encoding="utf-8")).group(1) for path in rl.ROUNDS]
    assert f"    workflows: [{', '.join(names)}]\n" in head.replace("\r\n", "\n")


@pytest.mark.parametrize("names", [[], ["CHANGELOG.md"], ["PUBLISHED.json", "pyproject.toml"]])
def test_a_record_commit_that_is_not_the_record_is_refused(names):
    with pytest.raises(rl.Refused):
        rl.only_the_record(names)


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout


def _ledger(*versions):
    return json.dumps({"released": [{"version": v} for v in versions]}, indent=1) + "\n"


@pytest.fixture
def published(tmp_path, monkeypatch):
    """A clone checked out at a tagged commit that `main` has passed, with the record written and not committed."""
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    for name in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(name, "t")
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    _git(tmp_path, "init", "--quiet", "--bare", "-b", "main", str(origin))
    _git(tmp_path, "clone", "--quiet", str(origin), str(work))
    _git(work, "config", "core.autocrlf", "false")
    (work / rl.CHANGELOG).write_bytes(b"## [77.13.0] - 2026-12-23\n")
    (work / rl.LEDGER).write_bytes(_ledger("77.12.0").encode())
    _git(work, "add", "-A")
    _git(work, "commit", "--quiet", "-m", "tagged")
    tagged = _git(work, "rev-parse", "HEAD").strip()
    (work / "later").write_text("l")
    _git(work, "add", "-A")
    _git(work, "commit", "--quiet", "-m", "later")
    _git(work, "push", "--quiet", "origin", "HEAD:main")
    _git(work, "checkout", "--quiet", "--detach", tagged)
    (work / rl.LEDGER).write_bytes(_ledger("77.12.0", "77.13.0").encode())
    (work / rl.CHANGELOG).write_bytes(b"## [77.13.0] - 2026-12-24\n")
    monkeypatch.chdir(work)
    return origin, work


def test_the_record_is_proved_on_its_own_branch_and_then_lands_on_main(published, capsys):
    origin, work = published
    proved = []

    def prove(branch, sha):
        assert _git(origin, "rev-parse", branch).strip() == sha, "the round runs on the commit that will land"
        assert _git(origin, "rev-parse", "main").strip() != sha, "main has not moved yet"
        proved.append(sha)

    rl.cmd_ledger(argparse.Namespace(default="main"), prove=prove)
    assert "version=77.13.0" in capsys.readouterr().out
    assert _git(origin, "rev-parse", "main").strip() == proved[0]
    assert _git(origin, "diff", "--name-only", "main~1", "main").split() == [rl.CHANGELOG, rl.LEDGER]
    assert "ledger/" not in _git(origin, "branch", "--list")


def test_a_red_round_of_the_record_leaves_main_where_it_was(published):
    origin, work = published
    before = _git(origin, "rev-parse", "main")

    def prove(branch, sha):
        raise rl.Refused("red")

    with pytest.raises(rl.Refused):
        rl.cmd_ledger(argparse.Namespace(default="main"), prove=prove)
    assert _git(origin, "rev-parse", "main") == before
    assert "ledger/77.13.0" in _git(origin, "branch", "--list")


def test_a_record_run_that_also_touched_another_file_is_refused(published):
    origin, work = published
    _git(work, "add", "-A")
    (work / "pyproject.toml").write_text("x")
    _git(work, "add", "pyproject.toml")
    _git(work, "reset", "--quiet", "--", rl.LEDGER, rl.CHANGELOG)
    before = _git(origin, "rev-parse", "main")
    with pytest.raises(rl.Refused, match="may touch"):
        rl.cmd_ledger(argparse.Namespace(default="main"), prove=lambda *a: None)
    assert _git(origin, "rev-parse", "main") == before


def _job(name, job):
    """The lines of one job of a workflow, without comments (PyYAML is not a dependency of this package)."""
    text = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8").replace("\r\n", "\n")
    block = text.split(f"\n  {job}:\n", 1)[1]
    lines = []
    for line in block.split("\n"):
        if re.match(r"  \S", line):
            break
        if not line.lstrip().startswith("#"):
            lines.append(line)
    return "\n".join(lines) + "\n"


def _steps(body):
    """{name: its lines} of the steps of a job that have a name."""
    steps = body.split("\n    steps:\n", 1)[1]
    out = {}
    for step in re.split(r"(?m)^      - ", steps):
        if step.startswith("name: "):
            out[step.split("\n", 1)[0][len("name: "):]] = step
    return out


def test_the_tag_job_runs_only_for_a_green_run_of_this_repository_and_starts_publish():
    job = _job("release-line.yml", "tag")
    head = job.split("\n    steps:\n", 1)[0]
    assert "github.event.workflow_run.conclusion == 'success'" in head
    assert "github.event.workflow_run.event != 'pull_request'" in head
    assert "github.event.workflow_run.head_repository.full_name == github.repository" in head
    assert "release_line.py decide" in job and 'gh workflow run publish.yml --ref "$TAG"' in job


def test_publish_judges_a_tag_started_by_hand_and_records_with_the_script():
    gate = _steps(_job("publish.yml", "gate"))
    # A dispatch on a tag must be judged like a pushed tag: the condition is on the ref.
    for name in ("the tag names the version being built", "the e2e is GREEN on the commit being tagged"):
        assert "\n        if: startsWith(github.ref, 'refs/tags/')\n" in gate[name], name
    assert not re.search(r"(?m)^\s+if:.*event_name == 'push'", _job("publish.yml", "gate"))
    record = _steps(_job("publish.yml", "upload"))["record what was published, and commit it back"]
    assert "release_line.py ledger" in record and "git push" not in record
