"""release/N.x and engine/firefox-N take a pull request and nothing else. No workflow, script or hook of the repository
pushes to them or moves them through the API: the pushes it makes are the ones named here, each onto a branch of its own,
and no job of Actions opens a pull request (one opened with its token starts no workflow)."""
from __future__ import annotations

import re
import subprocess
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]

CODE = (".yml", ".yaml", ".py", ".sh", ".ps1", ".js", ".mjs", ".toml", ".json")

#: The ways a branch moves without a pull request: git in a shell, git as a list of arguments, and the API.
#: One word to a shell, its quoted parts with their spaces; a quote nothing closes is a character like another. No two
#: of these read the same character, so a line that is no push is left at once, whatever the number of its options.
WORD = r"""(?:"[^"]*"|'[^']*'|[^\s"']|"(?![^"]*")|'(?![^']*'))+"""
#: A substitution is one word too, whatever it holds: each line is also read with them folded.
SUBSTITUTION = re.compile(r"\$\{\{[^{}]*\}\}|\$\([^()]*\)|`[^`]*`")
MOVES = [re.compile(p) for p in (
    rf"\bgit(?:\s+(?:-[Cc]\s+{WORD}|--[\w-]+(?:={WORD})?))*\s+push\b",
    r"""(?<!"stash", )(?<!: )["']push["']\s*,""",
    r"git/refs/heads|ref=refs/heads|/merges\b",
)]

PUSHES = {
    (".github/workflows/publish.yml", 'git push -f origin "HEAD:refs/heads/$LEDGER_BRANCH" && break'),
    ("scripts/core_follow.py",
     'git("push", "--quiet", "--atomic", "origin", branch, f"{branch}:refs/heads/engine-{branch}")'),
}


def folded(line: str) -> str:
    found = 1
    while found:
        line, found = SUBSTITUTION.subn("X", line)
    return line


def moves(text: str) -> list:
    lines = (line.strip() for line in text.splitlines())
    return [line for line in lines
            if not line.startswith("#") and any(p.search(form) for p in MOVES for form in (line, folded(line)))]


def read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8", errors="replace")


def sources() -> list:
    names = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], check=True, capture_output=True,
                           encoding="utf-8").stdout.split("\0")
    return [n for n in names if n and not n.startswith(("tests/", "docs/"))
            and (n.endswith(CODE) or n.startswith(".githooks/")) and (ROOT / n).is_file()]


def test_the_only_pushes_are_onto_branches_of_their_own():
    assert {(name, line) for name in sources() for line in moves(read(name))} == PUSHES


def test_the_names_those_pushes_write_are_of_no_release_line():
    publish = read(".github/workflows/publish.yml")
    assert re.findall(r"LEDGER_BRANCH=\S+", publish) == ['LEDGER_BRANCH="ledger/$VERSION"']
    follow = read("scripts/core_follow.py")
    assert [line.strip() for line in follow.splitlines() if re.match(r"\s*branch = ", line)] == [
        'branch = f"follow/core-{core}-{head[:8]}"']


def test_no_job_of_actions_may_open_a_pull_request():
    asks = [n for n in sources() if n.startswith(".github/") and re.search(r"(?m)^[^#\n]*pull-requests:\s*write", read(n))]
    assert asks == []


@pytest.mark.parametrize("line", [
    'git push "$@" && return 0',
    'git push origin "HEAD:refs/heads/$BRANCH"',
    'run: git -c user.name=x push origin HEAD:release/80.x',
    'return f"git fetch origin {branch} && git push origin {sha}:refs/heads/engine/firefox-{major}"',
    'git("push", "--quiet", "origin", f"{head}:refs/heads/{line}")',
    "spawnSync('git', ['push', 'origin', line])",
    'gh api -X PATCH "repos/$R/git/refs/heads/release/80.x" -f "sha=$SHA"',
    'gh api "repos/$R/git/refs" -f "ref=refs/heads/$LINE"',
    'gh api "repos/$R/merges" -f base=release/80.x',
    'git -C $(pwd) push origin HEAD:release/80.x',
    'git -C $(git rev-parse --show-toplevel) push origin HEAD:release/80.x',
    'git -C $(dirname $(pwd)) push origin HEAD:release/80.x',
    'git -C ${{ github.workspace }} push origin HEAD:release/80.x',
    'git -C `pwd -P` push origin HEAD:release/80.x',
    'git -C "a directory" push origin HEAD:release/80.x',
    'git -c user.name="a name" push origin HEAD:release/80.x',
    'git --no-pager --git-dir=.git push origin HEAD:release/80.x',
    "git -C it's push origin HEAD:release/80.x",
])
def test_the_reading_sees_each_way_of_moving_a_line(line):
    assert moves("  " + line) == [line]


@pytest.mark.parametrize("line", [
    "# git push origin HEAD:release/80.x",
    'git("stash", "push", "--quiet", "--", *touched)',
    'gh api "repos/$GITHUB_REPOSITORY/git/refs" -f "ref=refs/tags/$TAG" -f "sha=$SHA"',
    "out.push(value)",
    'wanted = {"event": "push", "status": "completed"}',
])
def test_the_reading_leaves_what_moves_no_branch(line):
    assert moves(line) == []


def test_the_reading_takes_no_longer_for_more_options():
    # two ways of reading each of 26 options would be 2 ** 26 ways to fail, about twenty seconds
    line = "git" + " -C x" * 26 + " status"
    started = time.process_time()
    assert moves(line) == []
    assert time.process_time() - started < 1
