"""One failed request is not a red run: every step that goes to the network
asks more than once.

A curl carries ``--retry``, or sits in a loop that asks again; a git clone,
fetch or push sits in such a loop. The request the e2e verdict makes from
Python is asked again too.
"""
import importlib.util
import io
import json
import re
import urllib.error
import urllib.parse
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


def _verdict():
    spec = importlib.util.spec_from_file_location("e2e_is_green", ROOT / "scripts" / "e2e_is_green.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _asks(monkeypatch, *answers):
    """Run ``fetch`` against a network that gives ``answers`` in turn."""
    module, seen = _verdict(), []
    pending = list(answers)

    def urlopen(req, timeout):
        seen.append(req.full_url)
        answer = pending.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(answer)

    monkeypatch.setattr(module.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    return module, seen


def _status(code):
    return urllib.error.HTTPError("u", code, "x", None, None)


def test_a_failed_request_is_asked_again(monkeypatch):
    module, seen = _asks(monkeypatch, OSError("reset"), _status(502), b'{"total_count": 1, "check_runs": [1]}')
    assert module.fetch("o/r", "sha", "token") == [1]
    assert len(seen) == 3


def test_a_refusal_is_not_asked_again(monkeypatch):
    module, seen = _asks(monkeypatch, _status(403))
    with pytest.raises(urllib.error.HTTPError):
        module.fetch("o/r", "sha", "token")
    assert len(seen) == 1


def test_a_network_that_stays_down_is_an_error(monkeypatch):
    module, seen = _asks(monkeypatch, *[OSError("down")] * 4)
    with pytest.raises(OSError):
        module.fetch("o/r", "sha", "token")
    assert len(seen) == 4


def _checks_api(monkeypatch, module, runs, total):
    """The checks API itself: at most 100 check-runs a page, and the count of them all."""
    def urlopen(req, timeout):
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(req.full_url).query))
        first = (int(query.get("page", 1)) - 1) * int(query["per_page"])
        return io.BytesIO(json.dumps({"total_count": total, "check_runs": runs[first:first + int(query["per_page"])]}).encode())

    monkeypatch.setattr(module.urllib.request, "urlopen", urlopen)
    monkeypatch.setenv("GITHUB_TOKEN", "token-of-the-run")


def _many(red=None):
    return [{"name": "e2e (linux, part %d)" % i, "status": "completed", "conclusion": "failure" if i == red else "success"} for i in range(147)]


def test_a_red_e2e_past_the_first_hundred_check_runs_refuses(monkeypatch):
    module = _verdict()
    _checks_api(monkeypatch, module, _many(red=120), 147)
    assert module.main(["--repo", "o/r", "--sha", "a" * 40]) == module.REFUSED_RED


def test_fewer_check_runs_than_the_api_announces_is_not_a_reading(monkeypatch):
    module = _verdict()
    _checks_api(monkeypatch, module, _many()[:100], 147)
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    argv = ["--repo", "o/r", "--sha", "a" * 40]
    assert module.main(argv) == module.REFUSED_ABSENT
