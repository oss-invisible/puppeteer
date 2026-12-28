"""The engine's repository is private. Its key is read only by code that somebody with write permission put in this repository.

A push, a run by hand, a round of a merge queue and a pull request from a branch of this repository are such code. No scheduled round of this
repository reads the engine. A pull request from a fork is not trusted code, and neither is anything started by ``pull_request_target`` or
``workflow_run``. The condition is in ``.github/actions/engine-token``. publish.yml makes its own token, and it is also walked by the dry run of a
pull request: its steps that take the key carry the same condition, and the dry run hands it the key by name, and only for trusted code.
This repository has no merge queue that would run a skipped check later, so a pull request from a fork is red where it needs the engine.
The core's engine-candidate action is called from one place, at one commit: ``.github/actions/engine-candidate``.

The workflows are read as text: this package does not depend on a YAML library.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
GITHUB = ROOT / ".github"
WORKFLOWS = GITHUB / "workflows"
ACTIONS = GITHUB / "actions"
SCRIPT = ROOT / "scripts" / "pin_engine_candidate.py"
PLACE = ACTIONS / "engine-candidate" / "action.yml"
SECRET = "secrets.ENGINE_READ_APP_KEY"
KEY = "private-key: ${{ secrets.ENGINE_READ_APP_KEY }}"
CLIENT = "client-id: ${{ vars.ENGINE_READ_CLIENT_ID }}"
TAKERS = ("./.github/actions/engine-candidate", "./.github/actions/engine-token")
MAKER = "actions/create-github-app-token@"
ALLOWED = {"push", "workflow_dispatch", "merge_group", "pull_request", "workflow_call"}
ONLY_A_FOLLOW_BRANCH = "startsWith(github.ref_name,'follow/')"
REFUSED = ("github.event_name != 'push' && github.event_name != 'workflow_dispatch' && github.event_name != 'merge_group' && "
           "!(github.event_name == 'pull_request' && "
           "github.event.pull_request.head.repo.full_name == github.repository)")
SENTENCE = "a pull request from a fork cannot read it. A maintainer pushes your commit to a branch of this repository, where the check runs."
TRUSTED = ("github.event_name == 'push' || github.event_name == 'workflow_dispatch' || github.event_name == 'merge_group' || "
           "(github.event_name == 'pull_request' && github.event.pull_request.head.repo.full_name == github.repository)")
#: What the dry run of a publication hands to publish.yml: the one secret, by name, and empty for code that is not trusted.
BY_NAME = 'ENGINE_READ_APP_KEY: "${{ (%s) && secrets.ENGINE_READ_APP_KEY || \'\' }}"' % TRUSTED
#: The lines that name the key and are not a step that takes it, each allowed once: the declaration of the call, and the hand-over of the dry run.
DECLARED = {"publish.yml": ["ENGINE_READ_APP_KEY:"], "publish-dry-run.yml": [BY_NAME]}
CORE_ACTION = re.compile(r"oss-invisible/core/\.github/actions/engine-candidate@(\S+)")


def _text(path: Path) -> str:
    """A file without its comment lines."""
    return "".join(line for line in path.read_text(encoding="utf-8").replace("\r\n", "\n").splitlines(True) if not line.lstrip().startswith("#"))


FILES = {path.name: _text(path) for path in sorted(WORKFLOWS.glob("*.yml"))}


def _jobs(name: str) -> dict:
    body = re.split(r"(?m)^jobs:\s*$", FILES[name], maxsplit=1)[1]
    marks = list(re.finditer(r"(?m)^  ([A-Za-z0-9_-]+):\s*$", body))
    return {mark.group(1): body[mark.end():(marks[i + 1].start() if i + 1 < len(marks) else len(body))] for i, mark in enumerate(marks)}


def _steps(job: str) -> list:
    return re.split(r"(?m)^      - ", job)[1:]


def _uses(step: str) -> str:
    found = re.search(r"(?m)(?:\A|^ {8})uses:\s*(\S+)", step)
    return found.group(1) if found else ""


def _callee(job: str) -> str:
    found = re.search(r"(?m)^    uses:\s*\./\.github/workflows/(\S+)", job)
    return found.group(1) if found else ""


def _events(name: str) -> set:
    head = re.search(r"(?m)^on:(.*)$", FILES[name])
    if head.group(1).strip():
        return set(re.findall(r"[a-z_]+", head.group(1)))
    block = re.split(r"(?m)^(?=\S)", FILES[name][head.end() + 1:])[0]
    return set(re.findall(r"(?m)^  (?:- )?([a-z_]+)\b", block))


READERS = sorted(name for name in FILES if any("ENGINE_READ" in step or _uses(step) in TAKERS
                                               for job in _jobs(name).values() for step in _steps(job)))


def _reads(name: str, seen: tuple = ()) -> bool:
    return name in READERS or any(_callee(job) and _callee(job) not in seen and _reads(_callee(job), (*seen, name))
                                  for job in _jobs(name).values())


def _started_by(name: str, seen: tuple = ()) -> set:
    """The events that can start the jobs of a workflow: its own, and those of every workflow that calls it."""
    events = _events(name) - {"workflow_call"}
    for other in FILES:
        for job in _jobs(other).values():
            if other in seen or _callee(job) != name:
                continue
            of_the_caller = _started_by(other, (*seen, name))
            guard = re.search(r"(?m)^    if:\s*(.*)$", job)
            if guard and re.sub(r"\s+", "", guard.group(1)) == ONLY_A_FOLLOW_BRANCH:  # a schedule runs on the default branch, not one
                of_the_caller -= {"schedule"}
            events |= of_the_caller
    return events


def test_the_key_is_read_where_it_is_known_to_be():
    assert READERS == ["core-on-index.yml", "e2e.yml", "official-suite.yml", "publish.yml", "short.yml", "tests.yml"], READERS


@pytest.mark.parametrize("name", READERS)
def test_only_an_event_of_trusted_code_starts_a_workflow_that_reads_the_key(name):
    events = _started_by(name)
    assert events and events <= ALLOWED, "%s reads the key of the engine and can be started by %s" % (name, sorted(events - ALLOWED))


@pytest.mark.parametrize("name", sorted(FILES))
def test_the_key_goes_only_to_the_actions_that_guard_it(name):
    taken = 0
    for job_name, job in _jobs(name).items():
        for step in _steps(job):
            if "ENGINE_READ" not in step:
                continue
            where = "%s/%s: %s" % (name, job_name, step.splitlines()[0])
            assert _uses(step) in TAKERS or (name == "publish.yml" and _uses(step).startswith(MAKER)), "%s reads the key itself" % where
            lines = [line.strip() for line in step.splitlines() if "ENGINE_READ" in line]
            assert sorted(lines) == sorted([CLIENT, KEY]), "%s hands the key somewhere else: %s" % (where, lines)
            taken += len(lines)
    named = [line.strip() for line in FILES[name].splitlines() if "ENGINE_READ" in line]
    for line in DECLARED.get(name, []):
        assert line in named, "%s: the line is not there: %s" % (name, line)
        named.remove(line)
    assert len(named) == taken, "%s names the key outside a step that takes it (an environment, a job or the whole workflow)" % name


def test_every_call_that_can_need_the_engine_hands_over_the_key():
    calls = 0
    for name in FILES:
        for job_name, job in _jobs(name).items():
            for step in _steps(job):
                if _uses(step) in TAKERS:
                    calls += 1
                    lines = [line.strip() for line in step.splitlines()]
                    assert CLIENT in lines and KEY in lines, "%s/%s calls %s without the key of the engine" % (name, job_name, _uses(step))
    assert calls == 7, calls


def _hands_the_key(name: str, job_name: str, job: str) -> str:
    """What is wrong with the way a call of a workflow that reads the engine hands over the key; empty when nothing is."""
    if (name, job_name) == ("publish-dry-run.yml", "dry-run"):
        block = re.search(r"(?m)^    secrets:[^\n]*\n((?:      [^\n]*\n)*)", job)
        lines = [line.strip() for line in block.group(1).splitlines()] if block else []
        if lines != [BY_NAME] or "inherit" in job:
            return "%s/%s hands the dry run something else than the one key, by name, for trusted code: %s" % (name, job_name, lines)
    elif not re.search(r"(?m)^    secrets:\s*inherit\s*$", job):
        return "%s/%s calls %s without the key it reads" % (name, job_name, _callee(job))
    return ""


def test_a_call_of_a_workflow_that_reads_the_engine_hands_it_the_secrets():
    for name in FILES:
        for job_name, job in _jobs(name).items():
            if _callee(job) and _reads(_callee(job)):
                assert not _hands_the_key(name, job_name, job), _hands_the_key(name, job_name, job)


@pytest.mark.parametrize("old, new", [
    ("    secrets:\n      %s\n" % BY_NAME, "    secrets: inherit\n"),
    (BY_NAME, "ENGINE_READ_APP_KEY: ${{ secrets.ENGINE_READ_APP_KEY }}"),
    (BY_NAME, BY_NAME + "\n      OTHER: ${{ secrets.OTHER }}"),
    ("    secrets:\n      %s\n" % BY_NAME, ""),
])
def test_a_dry_run_that_hands_more_or_hands_it_to_anyone_is_red(old, new):
    job = _jobs("publish-dry-run.yml")["dry-run"]
    assert old in job, old
    assert _hands_the_key("publish-dry-run.yml", "dry-run", job.replace(old, new))


def _unguarded(publish: str) -> list:
    """The steps of publish.yml that take the key or its token and do not say that the code must be trusted."""
    return [step.splitlines()[0] for job in [publish] for step in _steps(job)
            if ("secrets.ENGINE_READ" in step or "steps.engine-read." in step) and "\n        if: %s\n" % TRUSTED not in step]


def test_the_key_and_its_token_are_used_in_publish_yml_only_by_trusted_code():
    gate = _jobs("publish.yml")["gate"]
    assert "steps.engine-read." in gate and not _unguarded(gate), _unguarded(gate)
    assert _unguarded(gate.replace("        if: %s\n" % TRUSTED, "", 1)), "a step without the condition is seen"


def test_only_the_guarded_action_and_the_publication_make_a_token():
    makers = [p.relative_to(GITHUB).as_posix() for p in sorted(GITHUB.rglob("*.yml")) if "create-github-app-token" in _text(p)]
    assert makers == ["actions/engine-token/action.yml", "workflows/publish.yml"], makers
    assert _events("publish.yml") <= {"push", "workflow_dispatch", "workflow_call"}, _events("publish.yml")
    maker = _text(ACTIONS / "engine-token" / "action.yml")
    for line in ("repositories: engine", "permission-contents: read", "permission-actions: read"):
        assert re.search(r"(?m)^ +%s$" % line, maker), line
    passed = {"private-key: ${{ inputs.private-key }}", "HAS_KEY: ${{ inputs.private-key != '' }}",
              "if: inputs.client-id == '' || inputs.private-key == ''"}
    for path in sorted(ACTIONS.glob("*/action.yml")):
        used = {line.strip() for line in _text(path).splitlines() if "inputs.private-key" in line}
        assert used <= passed, "%s puts the key somewhere else: %s" % (path.parent.name, sorted(used - passed))


def _bash() -> str:
    for candidate in (shutil.which("bash"), r"C:\Program Files\Git\bin\bash.exe"):
        if candidate and Path(candidate).exists() and "system32" not in candidate.lower():
            return candidate
    raise RuntimeError("no bash")


def test_the_one_action_refuses_a_pull_request_from_a_fork_before_it_reads_anything():
    action = _text(ACTIONS / "engine-token" / "action.yml")
    first = re.search(r"\n  steps:\n    - name: [^\n]*\n      if: >-\n(.*?)\n      shell: bash\n      run: \|\n(.*?)\n    - ", action, re.S)
    assert first, "the refusal is the first step of the action"
    assert re.sub(r"\s+", "", first.group(1)) == re.sub(r"\s+", "", REFUSED), first.group(1)
    script = textwrap.dedent(first.group(2))
    done = subprocess.run([_bash(), "-c", script], capture_output=True, text=True, timeout=60)
    assert done.returncode == 1 and SENTENCE in done.stdout, done.stdout + done.stderr
    assert "always()" not in action and "failure()" not in action, "a step runs after the refusal"


def test_the_core_s_engine_action_is_called_from_one_place_at_one_commit():
    found = [(path.relative_to(ROOT).as_posix(), ref) for path in sorted(GITHUB.rglob("*.yml")) for ref in CORE_ACTION.findall(_text(path))]
    assert [where for where, _ in found] == [PLACE.relative_to(ROOT).as_posix()], found
    assert re.fullmatch(r"[0-9a-f]{40}", found[0][1]), found


def test_the_core_s_action_is_handed_a_token_only_when_a_candidate_is_named(tmp_path):
    action = _text(PLACE)
    pointer = re.search(r"- id: pointer\n      shell: bash\n      run: (.*)\n", action)
    assert pointer, "the step that says whether a candidate is named"
    for named, answer in ((False, "present=no"), (True, "present=yes")):
        tree = tmp_path / answer
        (tree / "ci").mkdir(parents=True)
        if named:
            (tree / "ci" / "engine-candidate.json").write_text("{}", encoding="utf-8")
        out = tree / "out"
        out.write_text("", encoding="utf-8")
        done = subprocess.run([_bash(), "-c", pointer.group(1)], cwd=tree, env={**os.environ, "GITHUB_OUTPUT": out.as_posix()},
                              capture_output=True, text=True, timeout=60)
        assert done.returncode == 0 and out.read_text(encoding="utf-8").strip() == answer, done.stdout + done.stderr
    assert "- id: series\n      if: steps.pointer.outputs.present == 'yes'\n      uses: ./.github/actions/engine-token\n" in action
    assert re.search(r"(?m)^        token: \$\{\{ steps\.series\.outputs\.token \}\}$", action), "the core's action reads with that token"


def test_the_script_writes_the_commit_in_that_place_and_nothing_else(tmp_path):
    script = tmp_path / "scripts" / SCRIPT.name
    place = tmp_path / PLACE.relative_to(ROOT)
    script.parent.mkdir(parents=True)
    place.parent.mkdir(parents=True)
    shutil.copy(SCRIPT, script)
    shutil.copy(PLACE, place)
    before = place.read_bytes()
    old = CORE_ACTION.findall(before.decode("utf-8"))[0]
    for wrong in ((), ("main",), ("b" * 39,), ("b" * 40, "c" * 40)):
        done = subprocess.run([sys.executable, str(script), *wrong], capture_output=True, text=True, timeout=60)
        assert done.returncode != 0 and place.read_bytes() == before, (wrong, done.stdout)
    done = subprocess.run([sys.executable, str(script), "b" * 40], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert place.read_bytes() == before.replace(old.encode("utf-8"), b"b" * 40)
