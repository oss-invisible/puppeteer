"""A release line follows invisible-core by itself: what `scripts/core_follow.py` writes and what it refuses."""
from __future__ import annotations

import hashlib
import importlib.util
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("core_follow", ROOT / "scripts" / "core_follow.py")
cf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cf)

PYPROJECT = '[project]\nversion = "77.12.0"\ndependencies = [\n    "invisible_core==77.91.0",\n]\n'
CHANGELOG = "# Changelog\n\n## [Unreleased]\n\n### Added\n- a thing\n\n## [77.12.0] - 2026-12-22\n"
LINE = (PYPROJECT, CHANGELOG)
WHEEL = [{"filename": "x.whl", "yanked": False, "digests": {"sha256": "a" * 64}}]
RELEASES = {"77.90.0": WHEEL, "77.92.0": WHEEL, "78.1.0": WHEEL}
LOCK = cf.release_lock.core_lock("77.92.0", WHEEL)
HEAD = (*cf.follow(PYPROJECT, CHANGELOG, "77.92.0", "2026-12-24")[:2], LOCK)
NAMES = ["CHANGELOG.md", "ci/py-lock/core.txt", "pyproject.toml"]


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


def test_the_commit_that_is_the_follow_passes():
    cf.only_the_follow(NAMES, LINE, HEAD, RELEASES)


def test_what_propose_commits_is_what_advance_takes(monkeypatch, tmp_path):
    (tmp_path / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")
    (tmp_path / "CHANGELOG.md").write_text(CHANGELOG, encoding="utf-8")
    (tmp_path / "ci" / "py-lock").mkdir(parents=True)
    (tmp_path / "ci" / "py-lock" / "core.txt").write_text("invisible-core==77.91.0\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.setattr(cf, "index_releases", lambda: RELEASES)
    calls = []

    def git(*args):
        calls.append(args)
        return "abcd1234\n" if args[0] == "rev-parse" else ""

    monkeypatch.setattr(cf, "git", git)
    cf.cmd_propose(None)
    commit = next(c for c in calls if c[0] == "commit")
    head = tuple(cf.read(path) for path in ("pyproject.toml", "CHANGELOG.md", "ci/py-lock/core.txt"))
    cf.only_the_follow(list(commit[commit.index("--") + 1:]), LINE, head, RELEASES)


@pytest.mark.parametrize("names, head", [
    (NAMES + ["src/x.py"], HEAD),
    (NAMES, (HEAD[0] + "# one more line\n", HEAD[1], LOCK)),
    (NAMES, (HEAD[0], HEAD[1] + "- one more line\n", LOCK)),
    (NAMES, (HEAD[0].replace("77.13.0", "77.20.0"), HEAD[1], LOCK)),
    (NAMES, (HEAD[0].replace("77.92.0", "78.1.0"), HEAD[1], LOCK)),
    (NAMES, (HEAD[0].replace("77.92.0", "77.90.0"), HEAD[1], LOCK)),
    # the lock of the core: left out, of another version, with a hash the index does not give, with a line more
    (["CHANGELOG.md", "pyproject.toml"], HEAD),
    (NAMES, (HEAD[0], HEAD[1], LOCK.replace("77.92.0", "77.90.0"))),
    (NAMES, (HEAD[0], HEAD[1], LOCK.replace("a" * 64, hashlib.sha256(b"other").hexdigest()))),
    (NAMES, (HEAD[0], HEAD[1], LOCK + "six==1.17.0\n")),
])
def test_any_other_line_stops_it(names, head):
    with pytest.raises(cf.Refused):
        cf.only_the_follow(names, LINE, head, RELEASES)


def test_a_core_the_index_has_no_wheel_for_stops_it():
    with pytest.raises(cf.Refused):
        cf.only_the_follow(NAMES, LINE, HEAD, {})


def test_a_proposed_branch_is_left_to_its_round_and_a_red_round_is_refused():
    run = {"status": "completed", "conclusion": "success", "url": "u"}
    assert cf.proposed_again("b", None) == "b"
    assert cf.proposed_again("b", run) == ""
    assert cf.proposed_again("b", dict(run, status="in_progress", conclusion="")) == ""
    for ended in ("failure", "cancelled", "timed_out"):
        with pytest.raises(cf.Refused):
            cf.proposed_again("b", dict(run, conclusion=ended))


def test_the_line_moves_only_after_both_rounds_and_the_tag_after_the_line():
    text = (ROOT / ".github" / "workflows" / "core-follow.yml").read_text(encoding="utf-8").replace("\r\n", "\n")
    head, steps = text.split("\n  advance:\n", 1)[1].split("\n    steps:\n", 1)
    assert "needs: [tests]" in head and not re.search(r"(?m)^    if:", head)
    order = [steps.index(s) for s in ("core_follow.py advance", "release_line.py decide", "gh workflow run publish.yml")]
    assert order == sorted(order)
    job = text.split("\n  tests:\n", 1)[1].split("\n\n", 1)[0]
    assert "startsWith(github.ref_name, 'follow/')" in job
    # The e2e of the round is the one tests.yml calls.
    tests = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert "uses: ./.github/workflows/e2e.yml" in tests


def test_the_release_is_started_only_with_the_proof_of_a_line():
    text = (ROOT / ".github" / "workflows" / "core-follow.yml").read_text(encoding="utf-8").replace("\r\n", "\n")
    steps = text.split("\n  advance:\n", 1)[1]
    order = [steps.index(s) for s in ("release_line.py decide", "line_proof.py", "gh workflow run publish.yml")]
    assert order == sorted(order)
    cut = steps.split("- name: cut the tag and start publish.yml on it\n", 1)[1]
    assert cut.lstrip().startswith("if: steps.decide.outputs.tag != '' && steps.proof.outputs.run != ''\n")


def test_it_waits_for_the_core_it_was_told_to_expect():
    text = (ROOT / ".github" / "workflows" / "core-follow.yml").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert "\n      expect:\n" in text.split("\njobs:\n", 1)[0]
    propose = text.split("\n  propose:\n", 1)[1].split("\n  tests:\n", 1)[0]
    assert propose.index('ci_index_wait.py "invisible-core==$EXPECT"') < propose.index("core_follow.py propose")
