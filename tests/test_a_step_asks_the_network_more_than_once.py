"""One failed request is not a red run: every step that goes to the network
asks more than once.

A curl carries ``--retry``, or sits in a loop that asks again; a git clone,
fetch or push sits in such a loop.
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))

CURL = re.compile(r"(?:^|\$\(|\|\s*)\s*curl\s")
GIT = re.compile(r"^\s*(?:if\s+(?:!\s+)?)?git\s+(?:clone|fetch|push|pull|ls-remote)\s")
GH = re.compile(r"(?:^\s*(?:if\s+(?:!\s+)?)?|\$\(|\|\|\s*)gh\s+release\s+(?:view|create|upload)\s")
LOOP_OPENS = re.compile(r"^\s*(?:for|while|until)\s.*;\s*do\s*$")
LOOP_CLOSES = re.compile(r"^\s*done\b")


def asked_once(text):
    """The lines that go to the network and give up at the first failure."""
    bad, depth = [], 0
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        if LOOP_OPENS.match(line):
            depth += 1
        elif LOOP_CLOSES.match(line):
            depth -= 1
        elif CURL.search(line) and not depth and "--retry" not in line:
            bad.append((number, line.strip()))
        elif (GIT.match(line) or GH.search(line)) and not depth:
            bad.append((number, line.strip()))
    return bad


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda path: path.name)
def test_no_step_asks_the_network_once(path):
    assert asked_once(path.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize("step", [
    "          CODE=$(curl -s -o /dev/null https://example.test/x)",
    "          if git push origin HEAD; then",
    "          if ! git push -f origin HEAD; then",
    '          if gh release view "$TAG" > /dev/null 2>&1; then',
    '          gh release create "$TAG" --title "$TAG"',
    '          HAVE="$(gh release view "$TAG" --json assets)"',
    '          gh release upload "$TAG" "$f"',
])
def test_a_step_that_asks_once_is_found(step):
    assert len(asked_once(step)) == 1
