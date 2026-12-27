"""A release of a line is cut and recorded by the workflows: what `scripts/release_line.py` decides and what it refuses."""
from __future__ import annotations

import shutil
import os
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

ASKS = dict(branch="release/77.x", sha="a" * 40, version="77.66.0", published={"77.65.2"}, dated=True, pin_on_index=True,
            tag_commit=None, tag_is_ancestor=False, on_index=False)


def test_a_new_number_with_its_dated_section_is_cut():
    assert rl.decide(**ASKS)[0] is True
    assert rl.decide(**{**ASKS, "tag_commit": "a" * 40})[0] is True


@pytest.mark.parametrize("changed", [
    {"published": {"77.66.0"}},
    {"dated": False},
    {"tag_commit": "b" * 40, "tag_is_ancestor": True},
])
def test_a_commit_that_asks_for_nothing_cuts_nothing(changed):
    assert rl.decide(**{**ASKS, **changed})[0] is False


@pytest.mark.parametrize("changed", [
    {"branch": "release/78.x"},
    {"branch": "main"},
    {"tag_commit": "b" * 40},
    {"pin_on_index": False},
    {"on_index": True},
])
def test_a_state_that_needs_a_person_is_refused(changed):
    with pytest.raises(rl.Refused):
        rl.decide(**{**ASKS, **changed})


def test_only_a_dated_section_asks():
    assert rl.has_dated_section("## [77.66.0] - 2026-12-23\n", "77.66.0")
    assert not rl.has_dated_section("## [77.66.0]\n## [77.65.2] - 2026-12-22\n", "77.66.0")


def test_the_record_goes_to_the_line_the_tag_was_cut_from():
    pick = dict(version="77.66.0", default="main")
    assert rl.ledger_branch(**pick, on_default=False, on_line=True) == "release/77.x"
    assert rl.ledger_branch(**pick, on_default=True, on_line=True) == "main"
    assert rl.ledger_branch(**pick, on_default=False, on_line=False) == "main"


@pytest.mark.parametrize("names", [[], ["CHANGELOG.md"], ["PUBLISHED.json", "pyproject.toml"]])
def test_a_record_commit_that_is_not_the_record_is_refused(names):
    with pytest.raises(rl.Refused):
        rl.only_the_record(names)


def _git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t", *args], cwd=cwd,
                          capture_output=True, text=True, check=True).stdout


def test_the_record_commit_lands_on_the_head_of_a_line_that_moved(tmp_path, monkeypatch, capsys):
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    _git(tmp_path, "init", "--quiet", "--bare", "-b", "main", str(origin))
    _git(tmp_path, "clone", "--quiet", str(origin), str(work))
    _git(work, "config", "core.autocrlf", "false")
    work.mkdir(exist_ok=True)
    (work / rl.CHANGELOG).write_bytes(b"## [77.66.0] - 2026-12-23\n")
    (work / rl.LEDGER).write_text(json.dumps({"released": [{"version": "78.93.0"}]}, indent=1), encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "--quiet", "-m", "base")
    _git(work, "push", "--quiet", "origin", "HEAD:main")
    (work / "tagged").write_text("t")
    _git(work, "add", "-A")
    _git(work, "commit", "--quiet", "-m", "tagged")
    tagged = _git(work, "rev-parse", "HEAD").strip()
    (work / "later").write_text("l")
    _git(work, "add", "-A")
    _git(work, "commit", "--quiet", "-m", "later")
    _git(work, "push", "--quiet", "origin", "HEAD:release/77.x")
    _git(work, "checkout", "--quiet", "--detach", tagged)
    (work / rl.LEDGER).write_text(json.dumps({"released": [{"version": "77.66.0"}, {"version": "78.93.0"}]}, indent=1),
                                  encoding="utf-8")
    (work / rl.CHANGELOG).write_bytes(b"## [77.66.0] - 2026-12-24\n")
    monkeypatch.chdir(work)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    for name in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(name, "t")
    for name in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(name, "t")
    assert rl.main(["ledger", "--default", "main"]) == 0
    assert "branch=release/77.x" in capsys.readouterr().out
    assert _git(work, "diff", "--name-only", "HEAD~1").split() == [rl.CHANGELOG, rl.LEDGER]
    assert (work / "later").exists(), "the commit sits on the head of the line"
    assert (work / rl.CHANGELOG).read_bytes() == b"## [77.66.0] - 2026-12-24\n"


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


def _text(name):
    return (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8").replace("\r\n", "\n")


def test_publish_uploads_the_proved_files_and_builds_nothing():
    text, gate, upload = _text("publish.yml"), _job("publish.yml", "gate"), _job("publish.yml", "upload")
    trigger = text.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
    assert 'branches: ["release/**"]' in trigger and "tags:" not in trigger
    assert "python -m build" not in text
    for asked in ("actions/verify-verdict@", "workflow: .github/workflows/tests.yml", "refs: refs/heads/engine/firefox-*",
                  "open_defects.py", "does not serve the archive", "does not start with the number"):
        assert asked in gate, asked
    assert "    needs: [already-published, gate]\n" in upload
    assert "name: package-dist" in upload and "run-id: ${{ needs.gate.outputs.run }}" in upload
    # the tag is cut after the upload, in its own last job, on the commit that was published; a refused tag leaves
    # the upload done, and that job is redone alone
    assert "refs/tags" not in upload and "gh release" not in upload
    after = _job("publish.yml", "tag-and-release")
    assert "    needs: [already-published, on-index]\n" in after
    # the commit is the one whose tree built the very wheel the index serves; a tag already elsewhere is red
    assert after.index("digests.sha256") < after.index('rev-parse "$SHA^{tree}"') < after.index('-f "ref=refs/tags/$TAG"') < after.index("gh release create")
    assert '[ "$AT" = "$SHA" ] && exit 0' in after
    assert text.count('-f "ref=refs/tags/$TAG"') == 1 and "gh-action-pypi-publish" not in after


def test_the_tag_job_demands_a_green_gate_of_the_run_that_built_the_wheel():
    job = (ROOT / ".github/workflows/publish.yml").read_text(encoding="utf-8").split("\n  tag-and-release:\n", 1)[1]
    assert job.index('select(.name == "gate")') < job.index('[ "$GATE" = success ]') < job.index('-f "ref=refs/tags/$TAG"')


def test_a_push_to_an_engine_line_runs_the_round_and_signs_it():
    trigger = _text("tests.yml").split("\n  push:\n", 1)[1].split("\n  pull_request:", 1)[0]
    assert '"engine/firefox-*"' in trigger
    gate = _job("tests.yml", "gate")
    assert "actions/attest-verdict@" in gate and "name: package-dist" in gate
    assert gate.index("actions/verdict@") < gate.index("actions/attest-verdict@")


def test_a_pull_request_to_a_release_line_runs_both_rounds_before_the_merge():
    trigger = _text("tests.yml").split("\n  pull_request:\n", 1)[1].split("\n  workflow_dispatch:", 1)[0]
    assert re.search(r'(?m)^    branches: \[main, "release/\*\*"\]$', trigger)
    assert "uses: ./.github/workflows/e2e.yml" in _job("tests.yml", "e2e")


def test_the_line_takes_built_files_on_their_build_signature_and_publish_compares_the_index():
    start = (ROOT / ".github/workflows/core-on-index.yml").read_text(encoding="utf-8")
    assert "--signer-workflow oss-invisible/core/.github/workflows/ci.yml" in start and '--source-digest "$SHA"' in start
    assert "verify-verdict@" not in start.split("\n  gate:\n")[0]
    gate = (ROOT / ".github/workflows/publish.yml").read_text(encoding="utf-8")
    assert gate.index("what the line ran on is what the index serves") < gate.index("\n  upload:\n")
    assert "for PAIR in core_run:core:invisible-core; do" in gate


def test_the_defect_list_is_read_from_the_code_repository_with_the_read_key_and_never_printed():
    """The list lives in the private repository of the engine's code; the log of this workflow is public."""
    gate = _job("publish.yml", "gate")
    step = gate[gate.index("- name: no known defect is open"):gate.index("- name: the number is the engine's")]
    assert gate.index("- id: engine-read\n") < gate.index("- name: no known defect is open")
    for asked in ("client-id: ${{ vars.ENGINE_READ_CLIENT_ID }}", "private-key: ${{ secrets.ENGINE_READ_APP_KEY }}",
                  "repositories: engine\n", "permission-contents: read\n"):
        assert asked in gate, asked
    assert "GH_TOKEN: ${{ steps.engine-read.outputs.token }}" in step
    assert '"repos/oss-invisible/engine/contents/$f?ref=main"' in step
    assert "firefox_antidetect_patch" not in step
    judge = [line for line in step.splitlines() if 'python "$S/tools/open_defects.py"' in line]
    assert len(judge) == 1 and judge[0].strip().startswith("if ! ") and judge[0].endswith('> "$S/verdict.log" 2>&1; then')
    assert "cat " not in step


def test_the_open_defects_step_takes_every_file_the_series_tool_reads():
    step = _job("publish.yml", "gate")
    for f in ("tools/open-defects.json", "tools/regressions.json", "tools/open_defects.py", "tools/failure.py",
              "docs/decisions/ci-14-the-regression-registry-and-the-known-defects.md"):
        assert f in step
    assert 'python "$S/tools/open_defects.py"' in step
    call = step[step.index("- name: no known defect is open"):step.index("- name: the number is the engine's")]
    assert "VERSION: ${{ needs.already-published.outputs.version }}" in call
    assert '--kind release --release "${VERSION%%.*}"' in call


def test_the_tag_finds_the_released_commit_under_the_commits_of_the_register(tmp_path):
    """A hand run after the upload starts on a branch that moved: the walk of the workflow itself, on such a branch."""
    job = _job("publish.yml", "tag-and-release")
    walk = job[job.index("for SHA in $(git rev-list --first-parent"):]
    walk = walk[:walk.index("exit 1", walk.index("no commit of this branch")) + len("exit 1")]

    def run(*args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.autocrlf=false", *args],
                              cwd=tmp_path, check=True, capture_output=True, text=True).stdout.strip()

    def commit(name, subject):
        (tmp_path / name).write_text(subject, encoding="utf-8")
        run("add", name)
        run("commit", "-q", "-m", subject)
        return run("rev-parse", "HEAD")

    run("init", "-q")
    released = commit("package.txt", "the release")
    tree = run("rev-parse", "HEAD^{tree}")
    commit("ledger.json", "record 79.14.0 as published")
    commit("set.json", "ci: the published set after 79.14.0")

    git = Path(shutil.which("git")).resolve()
    # on Windows the `bash` of PATH can be WSL's: take the one that comes with git
    bash = next((str(p / "bin" / "bash.exe") for p in git.parents if (p / "bin" / "bash.exe").is_file()), "bash")
    out = tmp_path / "out.txt"
    env = dict(os.environ, TREE=tree, GITHUB_OUTPUT=out.as_posix(), VERSION="79.14.0")
    subprocess.run([bash, "-c", "set -euo pipefail\n" + walk], cwd=tmp_path, env=env, check=True)
    assert out.read_text(encoding="utf-8").strip() == "sha=" + released
