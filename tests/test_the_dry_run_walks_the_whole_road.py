"""The dry run of publish.yml walks the whole road of a publication, or a release can still fail on the day for a check nothing had run.

publish.yml is also called by publish-dry-run.yml with ``dry_run: true``: the same jobs and the same checks, without the upload, the record of the
publication, the tag and the release. This file holds the two roads together. What is only in the real road is a closed list, each entry under one of
the things of ``publish_rehearsal.NOT_REHEARSED``; what the real road does differently in the dry run is a second closed list, with its reason. A check
added to the publication alone is red here. A step that asks for a version already out is proven by the same step under ``if: inputs.replay``: the dry
run walks the last release on every change of the road that does not ask a release.

The workflows are read by the small block reader below, which keeps every value as the text GitHub is given."""
from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

_REPO = pathlib.Path(__file__).resolve().parents[1]
_WORKFLOWS = _REPO / ".github" / "workflows"
_PUBLISH = _WORKFLOWS / "publish.yml"
_CALL = "./.github/workflows/publish.yml"

sys.path.insert(0, str(_REPO / "scripts"))

_COMMIT_STEP = "the commit that is released (a replay walks the last release again)"
_TREE_STEP = "the tree of the commit the road named"
_OVERLAY_STEP = "in a replay, the scripts of this change over the released tree"
_DEFECTS_STEP = "no known defect is open (the series' file, on its main)"
_POINTER_STEP = "what the line ran on is what the index serves"
_NUMBER_STEP = "the number is the engine's"
_NOT_READ_STEP = "the defect list of the series is not read (a pull request from a fork)"
_KEY_STEP = "actions/create-github-app-token"
TRUSTED = ("github.event_name == 'push' || github.event_name == 'workflow_dispatch' || github.event_name == 'merge_group' || "
           "(github.event_name == 'pull_request' && github.event.pull_request.head.repo.full_name == github.repository)")
REFUSED = ("github.event_name != 'push' && github.event_name != 'workflow_dispatch' && github.event_name != 'merge_group' && "
           "!(github.event_name == 'pull_request' && github.event.pull_request.head.repo.full_name == github.repository)")
#: The one secret a job of the dry run holds, in the one step that makes the token of the engine's repository, for trusted code.
_THE_SECRET = "secrets.ENGINE_READ_APP_KEY"
# The steps that run for trusted code only, or only for the rest: a pull request from a fork has no key and is told the engine was not read.
ONLY_FOR = {
    ("gate", _KEY_STEP): TRUSTED,
    ("gate", _DEFECTS_STEP): TRUSTED,
    ("gate", _NOT_READ_STEP): REFUSED,
}

# Steps of the jobs that exist only in the real road, each under what it does.
ONLY_IN_THE_REAL_ROAD = {
    ("upload", "pypa/gh-action-pypi-publish"): ("upload",),
    ("upload", "record what was published, and commit it back"): ("record",),
    ("upload", "push the ledger entry"): ("record",),
    ("upload", "start user-install on the recorded version"): ("record",),
    ("on-index", "actions/checkout"): ("upload",),
    ("tag-and-release", "the tag, on the commit that was published"): ("tag",),
    ("tag-and-release", "the release page, with the files the index serves"): ("release",),
}

# Where a job of both roads reads which road it is on. Nothing else may.
DIFFERENT_IN_THE_DRY_RUN = {
    ("already-published", _COMMIT_STEP): "the dry run can replay the last release",
    ("gate", _OVERLAY_STEP): "a replay proves the scripts and the locks of the change, and the released tree holds those of its day",
    ("gate", _DEFECTS_STEP): "a replay reports an open defect and goes on: the list judges a new publication",
    ("gate", _NUMBER_STEP): "the record of the released tree does not have its own version yet, so a replay does not ask the index about it",
}


# ----------------------------------------------------------------------------------------------- reading a workflow


def _uncomment(line: str) -> str:
    """The line without a trailing comment, when the `#` is outside quotes."""
    quote = ""
    for i, ch in enumerate(line):
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "\"'" and (i == 0 or line[i - 1] in " :[{,"):
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] == " "):
            return line[:i].rstrip()
    return line.rstrip()


def read_workflow(text: str) -> dict:
    """The workflow as nested dicts, lists and strings. Block scalars are kept whole; flow lists and `{}` stay as their text."""
    lines = text.replace("\r\n", "\n").split("\n")
    pos = 0

    def indent_of(line: str) -> int:
        return len(line) - len(line.lstrip(" "))

    def peek() -> tuple[int, str] | None:
        nonlocal pos
        while pos < len(lines):
            if lines[pos].strip() and not lines[pos].lstrip().startswith("#"):
                return indent_of(lines[pos]), _uncomment(lines[pos]).strip()
            pos += 1
        return None

    def scalar(rest: str, indent: int) -> str:
        nonlocal pos
        if rest[:1] in "|>":
            block = []
            while pos < len(lines) and (not lines[pos].strip() or indent_of(lines[pos]) > indent):
                block.append(lines[pos])
                pos += 1
            inner = min((indent_of(b) for b in block if b.strip()), default=0)
            body = [b[inner:] for b in block]
            return ("\n" if rest[0] == "|" else " ").join(body).strip()
        if len(rest) >= 2 and rest[0] == rest[-1] and rest[0] in "\"'":
            return rest[1:-1]
        return rest

    def node(indent: int):
        nonlocal pos
        item = peek()
        if item is None:
            return ""
        is_list = item[1] == "-" or item[1].startswith("- ")
        result: list | dict = [] if is_list else {}
        while True:
            item = peek()
            if item is None or item[0] < indent:
                return result
            own, content = item
            if is_list:
                if own != indent or not (content == "-" or content.startswith("- ")):
                    return result
                value = content[1:].strip()
                if re.match(r"^[\w.-]+:(\s|$)", value):
                    lines[pos] = " " * (indent + 2) + lines[pos].lstrip()[2:]
                    result.append(node(indent + 2))
                else:
                    pos += 1
                    result.append(scalar(value, own))
                continue
            key, _, rest = content.partition(":")
            key, rest = key.strip().strip("\"'"), rest.strip()
            pos += 1
            if rest:
                result[key] = scalar(rest, own)
                continue
            child = peek()
            if child and (child[0] > own or (child[0] == own and child[1].startswith("- "))):
                result[key] = node(child[0])
            else:
                result[key] = ""

    return node(0)


def label(step: dict) -> str:
    """How a step is named in the two lists above: its name, else its action without the version, else the first line of its script."""
    if step.get("name"):
        return step["name"]
    if step.get("uses"):
        return step["uses"].split("@")[0]
    return step.get("run", "").split("\n")[0]


# ----------------------------------------------------------------------------------------------- which road a job is on

_TOKEN = re.compile(r"\s*(&&|\|\||!(?!=)|cancelled\(\)|always\(\)|\(|\)|(?:!=|[^&|()!])+)")


def evaluate(condition: str, dry_run: bool):
    """True, False or None (it depends on the state of the world) for a job `if` on the green path: nothing cancelled, every needed job successful."""
    text = condition.strip()
    if text.startswith("${{"):
        text = text[3:-2].strip()
    if not text:
        return True
    tokens = [t.strip() for t in _TOKEN.findall(text) if t.strip()]
    pos = 0

    def atom():
        nonlocal pos
        token = tokens[pos]
        pos += 1
        if token == "!":
            value = atom()
            return None if value is None else not value
        if token == "(":
            value = either()
            pos += 1
            return value
        if token == "inputs.dry_run":
            return dry_run
        if token == "cancelled()":
            return False
        if token == "always()" or re.fullmatch(r"needs\.[\w-]+\.result == 'success'", token):
            return True
        return None

    def both():
        nonlocal pos
        values = [atom()]
        while pos < len(tokens) and tokens[pos] == "&&":
            pos += 1
            values.append(atom())
        return False if False in values else (None if None in values else True)

    def either():
        nonlocal pos
        values = [both()]
        while pos < len(tokens) and tokens[pos] == "||":
            pos += 1
            values.append(both())
        return True if True in values else (None if None in values else False)

    return either()


# The road a step reads: the inputs of the call, or the event that started the run.
_READS_THE_ROAD = re.compile(r"\binputs\.|github\.event_name|GITHUB_EVENT_NAME|github\.ref\b|GITHUB_REF\b")
_WRITES = re.compile(r"\bsecrets\.")


def _the_key_of_the_engine(job: str, step: dict) -> bool:
    """The step that makes the read token of the engine's repository, with that one secret and only for trusted code."""
    return ((job, label(step)) == ("gate", _KEY_STEP) and step.get("if") == TRUSTED and step.get("id") == "engine-read"
            and set(re.findall(r"\bsecrets\.\w+", str(step))) == {_THE_SECRET})


def dry_run_problems(text: str) -> list[str]:
    """Why the dry run of this publish.yml does not walk the road of the publication; empty when it does."""
    workflow = read_workflow(text)
    call = (workflow.get("on") or {}).get("workflow_call")
    if not isinstance(call, dict) or (call.get("inputs") or {}).get("dry_run", {}).get("default") != "true":
        return ["publish.yml is not callable as a dry run: `on.workflow_call.inputs.dry_run` with `default: true` is missing"]
    out = []
    jobs = workflow["jobs"]
    both, real = {}, {}
    for name, job in jobs.items():
        in_dry, in_real = evaluate(job.get("if", ""), True), evaluate(job.get("if", ""), False)
        if in_dry is None:
            out.append(f"job {name!r}: whether it runs in the dry run depends on the index or on an earlier answer; say `inputs.dry_run` in its `if`")
        elif in_dry is False:
            real[name] = job
        elif in_real is not False:
            both[name] = job
        permissions = job.get("permissions") or {}
        may_write = (not isinstance(permissions, dict) or "write" in permissions.values() or "environment" in job or "secrets" in job
                     or any(_WRITES.search(str(s)) for s in job.get("steps", []) if not _the_key_of_the_engine(name, s)))
        if may_write and in_dry is not False:
            out.append(f"job {name!r} can write or holds a secret, and it runs in the dry run")
    if "write" in str(workflow.get("permissions", "")) or _READS_THE_ROAD.search(str(workflow.get("env", ""))):
        out.append("the workflow-wide `permissions` or `env` differ between the two roads or can write")

    shared_steps = [s for job in both.values() for s in job.get("steps", [])]
    # A step of the dry run proves a step of the real road only when it is the same action or script with the same inputs and no condition of its own.
    proven = [(s.get("uses"), s.get("with"), s.get("run")) for job in jobs.values() if evaluate(job.get("if", ""), True) is True
              for s in job.get("steps", []) if s.get("if", "") in ("", "inputs.replay")]

    seen_real = set()
    for name, job in real.items():
        if "uses" in job:
            out.append(f"job {name!r} calls a workflow and runs only in the real road")
        for step in job.get("steps", []):
            key = (name, label(step))
            if key in ONLY_IN_THE_REAL_ROAD:
                seen_real.add(key)
            elif (step.get("uses"), step.get("with"), step.get("run")) not in proven:
                out.append(f"step {key[1]!r} of job {name!r} runs only on the day of the publication: run it in the dry run too")
    out += [f"ONLY_IN_THE_REAL_ROAD names {key!r}, which is not a step of a real-only job" for key in ONLY_IN_THE_REAL_ROAD if key not in seen_real]

    seen_different, seen_only_for = set(), set()
    for name, job in both.items():
        rest = {k: v for k, v in job.items() if k not in ("if", "steps", "needs")}
        if _READS_THE_ROAD.search(str(rest)):
            out.append(f"job {name!r} reads which road it is on outside its `if` and its steps")
        if "continue-on-error" in job:
            out.append(f"job {name!r} has continue-on-error")
        for step in job.get("steps", []):
            key = (name, label(step))
            if key in ONLY_FOR:
                seen_only_for.add(key)
                if step.get("if") != ONLY_FOR[key] or "continue-on-error" in step:
                    out.append(f"step {key[1]!r} of job {name!r} must run for exactly the code the closed list says")
                step = {k: v for k, v in step.items() if k != "if"}
            elif "if" in step or "continue-on-error" in step:
                out.append(f"step {key[1]!r} of job {name!r} can be skipped or can fail unnoticed")
            if _READS_THE_ROAD.search(str(step)):
                if key in DIFFERENT_IN_THE_DRY_RUN:
                    seen_different.add(key)
                else:
                    out.append(f"step {key[1]!r} of job {name!r} reads which road it is on: a check that differs in the dry run proves nothing")
    assert shared_steps, "no job is on both roads: the reader did not read the file"
    out += [f"ONLY_FOR names {key!r}, which is not a step of both roads" for key in ONLY_FOR if key not in seen_only_for]
    out += [f"DIFFERENT_IN_THE_DRY_RUN names {key!r}, which does not read the road" for key in DIFFERENT_IN_THE_DRY_RUN if key not in seen_different]
    return out


def caller_problems(publish: str, callers: dict[str, str]) -> list[str]:
    """Why the workflows that call publish.yml are not a dry run that starts on a pull request."""
    wanted: dict[str, str] = {}
    for job in read_workflow(publish)["jobs"].values():
        for scope, level in (job.get("permissions") or {}).items():
            wanted[scope] = "write" if "write" in (level, wanted.get(scope)) else level
    out, on_pull_request = [], []
    for file, text in callers.items():
        workflow = read_workflow(text)
        for name, job in workflow["jobs"].items():
            if job.get("uses") != _CALL:
                continue
            if (job.get("with") or {}).get("dry_run") != "true":
                out.append(f"{file}: job {name!r} calls publish.yml without `dry_run: true`")
            if "secrets" in job and job["secrets"] != {"ENGINE_READ_APP_KEY": "${{ (%s) && secrets.ENGINE_READ_APP_KEY || '' }}" % TRUSTED}:
                out.append(f"{file}: job {name!r} passes secrets to publish.yml other than the key of the engine, by name, for trusted code")
            # GitHub checks the permissions of EVERY job of the called file before it starts, the skipped ones too: one short and the run never starts.
            granted = job.get("permissions") or {}
            short = sorted(s for s, level in wanted.items() if granted.get(s) != "write" and granted.get(s) != level)
            if short:
                out.append(f"{file}: job {name!r} does not grant {short}, so the run would not start (startup_failure)")
            if "pull_request" in workflow["on"]:
                on_pull_request.append(file)
    if not on_pull_request:
        out.append("no workflow that starts on a pull request calls publish.yml as a dry run")
    return out


def _callers() -> dict[str, str]:
    found = {}
    for path in sorted(_WORKFLOWS.glob("*.yml")):
        text = path.read_text(encoding="utf-8")
        if _CALL in text:
            found[path.name] = text
    return found


# ----------------------------------------------------------------------------------------------- the repository


def _publish() -> str:
    return _PUBLISH.read_text(encoding="utf-8").replace("\r\n", "\n")


def test_every_step_of_the_publication_is_in_the_dry_run_or_in_the_closed_list():
    assert dry_run_problems(_publish()) == []


def test_the_dry_run_is_started_by_a_pull_request_and_granted_what_the_called_file_declares():
    assert caller_problems(_publish(), _callers()) == []


def test_what_is_not_rehearsed_is_four_things_each_with_its_reason():
    from publish_rehearsal import NOT_REHEARSED

    assert set(NOT_REHEARSED) == {"upload", "record", "tag", "release"}
    assert all(reason.strip() and usual.strip() for reason, usual in NOT_REHEARSED.values())
    assert {k for keys in ONLY_IN_THE_REAL_ROAD.values() for k in keys} <= set(NOT_REHEARSED)


def test_the_whole_road_is_green_only_when_the_engine_was_read():
    jobs = read_workflow((_WORKFLOWS / "publish-dry-run.yml").read_text(encoding="utf-8"))["jobs"]
    assert jobs["whole-road"]["if"] == TRUSTED
    assert "dry-run" in jobs["whole-road"]["needs"]


@pytest.mark.parametrize("old, new, problem", [
    ("        env:\n          VERSION: ${{ needs.already-published.outputs.version }}\n          PREDICATE:",
     "        env:\n          OTHER: ${{ secrets.OTHER }}\n          VERSION: ${{ needs.already-published.outputs.version }}\n          PREDICATE:",
     "holds a secret"),
    ("      - id: engine-read\n        if: %s\n" % TRUSTED, "      - id: engine-read\n", "holds a secret"),
    ("          private-key: ${{ secrets.ENGINE_READ_APP_KEY }}\n",
     "          private-key: ${{ secrets.ENGINE_READ_APP_KEY }}\n          app-id: ${{ secrets.OTHER }}\n", "holds a secret"),
    ("      - name: %s\n        if: %s\n" % (_DEFECTS_STEP, TRUSTED), "      - name: %s\n        if: inputs.replay\n" % _DEFECTS_STEP,
     "exactly the code"),
    ("      - name: %s\n        if: %s\n" % (_DEFECTS_STEP, TRUSTED), "      - name: %s\n" % _DEFECTS_STEP, "exactly the code"),
])
def test_a_secret_or_a_condition_that_the_closed_list_does_not_say_is_red(old, new, problem):
    found = dry_run_problems(_changed(old, new))
    assert any(problem in f for f in found), found


@pytest.mark.parametrize("new", [
    "    secrets: inherit\n",
    "    secrets:\n      ENGINE_READ_APP_KEY: ${{ secrets.ENGINE_READ_APP_KEY }}\n",
    "    secrets:\n      OTHER: ${{ secrets.OTHER }}\n",
])
def test_a_caller_that_hands_over_more_than_the_key_by_name_is_red(new):
    old = re.compile(r"(?m)^    secrets:\n      ENGINE_READ_APP_KEY:[^\n]*\n")
    callers = {name: old.sub(lambda _: new, text.replace("\r\n", "\n")) for name, text in _callers().items()}
    assert any("passes secrets" in p for p in caller_problems(_publish(), callers)), callers


def test_a_pull_request_from_a_fork_is_told_that_the_engine_was_not_read(tmp_path):
    summary = tmp_path / "summary.md"
    ran = _run(tmp_path, _step("gate", _NOT_READ_STEP), "", tmp_path, GITHUB_STEP_SUMMARY=summary.as_posix())
    assert ran.returncode == 0 and "::warning::" in ran.stdout, ran.stdout + ran.stderr
    assert "NOT WALKED" in summary.read_text(encoding="utf-8")


def test_the_dry_run_judges_the_files_and_the_rules_after_the_tools_of_the_lock():
    steps = read_workflow(_publish())["jobs"]["rehearse"]["steps"]
    ran = "\n".join(step.get("run", "") for step in steps)
    asked = ["scripts/release_lock.py install", "publish_rehearsal.py package dist", "publish_rehearsal.py rules", "publish_rehearsal.py outside"]
    assert all(a in ran for a in asked), [a for a in asked if a not in ran]
    assert ran.index(asked[0]) < ran.index(asked[1])


def test_a_change_of_the_road_starts_the_dry_run():
    paths = read_workflow((_WORKFLOWS / "publish-dry-run.yml").read_text(encoding="utf-8"))["on"]["pull_request"]["paths"]
    road = {"pyproject.toml", "CHANGELOG.md", ".github/workflows/publish.yml", ".github/workflows/publish-dry-run.yml", ".github/actions/**",
            "scripts/**", "ci/py-lock/**"}
    assert road <= set(paths), road - set(paths)


# ----------------------------------------------------------------------------------------------- the red cases


def _changed(old: str, new: str, count: int = 1) -> str:
    text = _publish()
    assert text.count(old) >= 1, f"the anchor of this red case is not in publish.yml: {old!r}"
    assert count != 1 or text.count(old) == 1, f"the anchor of this red case is not in publish.yml exactly once: {old!r}"
    return text.replace(old, new, count)


def test_a_check_added_to_the_upload_alone_is_red():
    text = _changed("      - uses: pypa/gh-action-pypi-publish@", "      - name: a new check\n        run: python scripts/new_check.py\n"
                    "      - uses: pypa/gh-action-pypi-publish@")
    assert dry_run_problems(text) == ["step 'a new check' of job 'upload' runs only on the day of the publication: run it in the dry run too"]


def test_a_check_changed_in_the_real_road_alone_is_red():
    # the step of the publication (on-index) changes and the copy the dry run runs stays as it was
    before, job = _publish().split("\n  on-index:\n")
    assert "for i in $(seq 1 40); do" in job
    changed = before + "\n  on-index:\n" + job.replace("for i in $(seq 1 40); do", "for i in $(seq 1 80); do", 1)
    assert dry_run_problems(changed) == [
        "step 'the index serves these files and no others' of job 'on-index' runs only on the day of the publication: run it in the dry run too"]


def test_a_new_job_that_only_the_publication_runs_is_red():
    text = _changed("\n  upload:\n", "\n  last-look:\n    needs: gate\n    if: ${{ !inputs.dry_run }}\n    runs-on: ubuntu-latest\n    steps:\n"
                    "      - name: one more look\n        run: python scripts/new_check.py\n\n  upload:\n")
    assert dry_run_problems(text) == ["step 'one more look' of job 'last-look' runs only on the day of the publication: run it in the dry run too"]


def test_a_job_that_forgets_the_dry_run_is_red():
    text = _changed("\n  upload:\n", "\n  last-look:\n    needs: gate\n    if: needs.already-published.outputs.present != 'yes'\n"
                    "    runs-on: ubuntu-latest\n    steps:\n      - run: python scripts/new_check.py\n\n  upload:\n")
    assert dry_run_problems(text) == [
        "job 'last-look': whether it runs in the dry run depends on the index or on an earlier answer; say `inputs.dry_run` in its `if`"]


@pytest.mark.parametrize("added, problem", [
    ("        if: ${{ !inputs.dry_run }}\n", "can be skipped"),
    ("        continue-on-error: true\n", "can be skipped"),
    ("        env:\n          DRY: ${{ inputs.dry_run }}\n", "reads which road it is on"),
])
def test_a_check_that_is_weaker_in_the_dry_run_is_red(added, problem):
    # a step with no `env` of its own: a second `env` key would replace the first one added here
    anchor = "      - name: the pinned invisible-core is ON THE INDEX\n"
    found = dry_run_problems(_changed(anchor, anchor + added))
    assert any(problem in f and "the pinned invisible-core" in f for f in found), found


def test_a_job_that_can_write_may_not_run_in_the_dry_run():
    text = _changed("      attestations: read\n    outputs:", "      attestations: read\n      id-token: write\n    outputs:")
    assert "job 'gate' can write or holds a secret, and it runs in the dry run" in dry_run_problems(text)


def test_a_caller_that_grants_less_than_the_called_file_declares_is_red():
    callers = {name: text.replace("      id-token: write\n", "") for name, text in _callers().items()}
    assert any("startup_failure" in p for p in caller_problems(_publish(), callers))


def test_a_caller_without_dry_run_is_red():
    callers = {name: text.replace("dry_run: true", "dry_run: false") for name, text in _callers().items()}
    assert any("without `dry_run: true`" in p for p in caller_problems(_publish(), callers))


@pytest.mark.parametrize("condition, dry, real", [
    ("", True, True),
    ("${{ !inputs.dry_run && needs.already-published.outputs.present != 'yes' }}", False, None),
    ("inputs.dry_run || needs.already-published.outputs.present != 'yes'", True, None),
    ("${{ !cancelled() && (inputs.dry_run || needs.a.outputs.x != 'yes') }}", True, None),
    ("${{ inputs.dry_run && !cancelled() && needs.already-published.result == 'success' }}", True, False),
    ("${{ !inputs.dry_run && needs.x.outputs.y == 'a' || needs.z.outputs.w == 'b' }}", None, None),
])
def test_the_reader_of_a_job_condition(condition, dry, real):
    assert (evaluate(condition, True), evaluate(condition, False)) == (dry, real)


# ----------------------------------------------------------------------------------------------- the steps, run


def _bash():
    if os.name == "nt":  # never the bash.exe of the Windows subsystem for Linux that sits in System32: the one of Git for Windows is on every runner
        for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramW6432"), "C:/Program Files"):
            candidate = pathlib.Path(base or "C:/Program Files") / "Git" / "bin" / "bash.exe"
            if candidate.is_file():
                return str(candidate)
    found = shutil.which("bash")
    assert found, "no bash on this machine, and every runner of the rounds has one"
    return found


def test_no_checkout_of_the_road_takes_a_ref():
    # No `ref:` chosen at run time.
    jobs = read_workflow(_publish())["jobs"]
    chosen = [(name, step["with"]["ref"]) for name, job in jobs.items() for step in job.get("steps", [])
              if str(step.get("uses", "")).startswith("actions/checkout@") and (step.get("with") or {}).get("ref")]
    assert chosen == []


def _step(job: str, name: str, file: pathlib.Path = _PUBLISH) -> str:
    steps = read_workflow(file.read_text(encoding="utf-8"))["jobs"][job]["steps"]
    (step,) = [s for s in steps if (s.get("name") or s.get("id")) == name]
    return step["run"]


def _run(tmp_path: pathlib.Path, script: str, stubs: str, cwd: pathlib.Path, **env: str) -> subprocess.CompletedProcess:
    (tmp_path / "step.sh").write_text(script, encoding="utf-8", newline="\n")
    (tmp_path / "stub.sh").write_text(stubs, encoding="utf-8", newline="\n")
    given = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    given.update(env, BASH_ENV=(tmp_path / "stub.sh").as_posix())
    return subprocess.run([_bash(), "--noprofile", "--norc", "-eo", "pipefail", (tmp_path / "step.sh").as_posix()], cwd=cwd, env=given,
                          capture_output=True, text=True, timeout=60)


class _Repo:
    """A git repository of the test: no hook, no signature and no line-ending rewrite of the machine."""

    def __init__(self, path: pathlib.Path):
        self.path = path
        path.mkdir()
        self.git("init", "-q", "-b", "main")
        # The steps under test call git without the options of `git` below: the temporary repo keeps the bytes it was given on every PC.
        self.git("config", "core.autocrlf", "false")

    def git(self, *args: str) -> str:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        base = ["git", "-c", "user.name=test", "-c", "user.email=test@users.noreply.github.com", "-c", "commit.gpgsign=false",
                "-c", "tag.gpgsign=false", "-c", "core.hooksPath=no-hooks", "-c", "core.autocrlf=false"]
        return subprocess.run(base + list(args), cwd=self.path, env=env, capture_output=True, text=True, check=True, timeout=60).stdout.strip()

    def commit(self, message: str, files: dict[str, str] | None = None, gone: tuple[str, ...] = ()) -> str:
        for rel, text in (files or {}).items():
            (self.path / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.path / rel).write_bytes(text.encode("utf-8"))
        for rel in gone:
            self.git("rm", "-q", rel)
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")


@pytest.mark.parametrize("replay, walked", [("", "main"), ("false", "main"), ("true", "v79.10.0")])
def test_a_replay_walks_the_last_release(tmp_path, replay, walked):
    repo = _Repo(tmp_path / "repo")
    commits = {}
    # 79.10.0 is newer than 79.9.0: the order is the number's, not the alphabet's
    for name in ("v79.9.0", "v79.10.0", "main"):
        commits[name] = repo.commit(name)
        if name != "main":
            repo.git("tag", name)
    out = tmp_path / "out.txt"
    ran = _run(tmp_path, _step("already-published", _COMMIT_STEP), "", repo.path, REPLAY=replay, GITHUB_OUTPUT=out.as_posix())
    assert ran.returncode == 0, ran.stderr
    assert out.read_text(encoding="utf-8").split() == [f"sha={commits[walked]}"]
    assert repo.git("rev-parse", "HEAD") == commits[walked]


@pytest.mark.parametrize("job", ["gate", "rehearse"])
def test_a_replay_moves_every_job_that_runs_the_tree_to_the_released_commit(tmp_path, job):
    repo = _Repo(tmp_path / "repo")
    released = repo.commit("released")
    repo.git("tag", "v79.10.0")
    changed = repo.commit("the change under test")
    steps = read_workflow(_publish())["jobs"][job]["steps"]
    (step,) = [s for s in steps if label(s) == _TREE_STEP]
    assert steps.index(step) == 1, "nothing of the tree runs before the job is on that commit"
    stayed = _run(tmp_path, step["run"], "", repo.path, SHA=changed)
    assert stayed.returncode == 0, stayed.stderr
    assert repo.git("rev-parse", "HEAD") == changed, "a publication walks the commit that started it"
    ran = _run(tmp_path, step["run"], "", repo.path, SHA=released)
    assert ran.returncode == 0, ran.stderr
    assert repo.git("rev-parse", "HEAD") == released
    repo.git("checkout", "-q", "--detach", changed)
    assert _run(tmp_path, step["run"], "", repo.path, SHA="0" * 40).returncode != 0, "a job went on beside the commit the road named"


# A replay walks the tree of the last release, which holds the scripts and the locks of that day. Those of the change are laid over it: without
# them the change of a lock is installed for the first time on the day of the next publication.
_RELEASED = {"scripts/release_lock.py": "of the release\n", "scripts/gone_since.py": "of the release\n", "src/pkg.py": "of the release\n",
             "pyproject.toml": "of the release\n"}
_OF_THE_CHANGE = {"scripts/release_lock.py": "of the change\n", "scripts/new_one.py": "of the change\n", ".github/workflows/x.yml": "of the change\n",
                  "ci/py-lock/release.txt": "of the change\n"}


def _overlay(tmp_path, job, change, replay="true", base_ref=""):
    repo = _Repo(tmp_path / "repo")
    released = repo.commit("released", _RELEASED)
    changed = repo.commit("the change under test", change, gone=("scripts/gone_since.py",))
    repo.git("checkout", "-q", "--detach", released)
    ran = _run(tmp_path, _step(job, _OVERLAY_STEP), "", repo.path, REPLAY=replay, GITHUB_SHA=changed, GITHUB_BASE_REF=base_ref)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert repo.git("rev-parse", "HEAD") == released, "the tree a replay proves is the released one"
    return repo, ran.stdout


@pytest.mark.parametrize("job", ["gate", "rehearse"])
def test_a_replay_takes_the_scripts_and_the_locks_of_the_change(tmp_path, job):
    repo, said = _overlay(tmp_path, job, _OF_THE_CHANGE)
    held = {p.relative_to(repo.path).as_posix(): p.read_bytes().decode("utf-8")
            for p in repo.path.rglob("*") if p.is_file() and ".git" != p.relative_to(repo.path).parts[0]}
    assert held == {**_OF_THE_CHANGE, "src/pkg.py": "of the release\n", "pyproject.toml": "of the release\n"}
    assert "From this change" in said and "From the released commit" in said and "scripts/gone_since.py" in said
    assert "::warning::" not in said


@pytest.mark.parametrize("job", ["gate", "rehearse"])
def test_a_replay_says_which_files_of_the_change_it_does_not_read(tmp_path, job):
    # Every file it does not lay over the released tree, whatever its name: a list of names leaves the next one unsaid.
    left = ["README.md", "src/pkg.py", "tests/test_new.py", "ci/other.json"]
    said = _overlay(tmp_path, job, {**_OF_THE_CHANGE, **{name: "of the change\n" for name in left}})[1]
    (warning,) = [line for line in said.splitlines() if line.startswith("::warning::")]
    assert sorted(warning.split("next release: ", 1)[1].split()) == sorted(left)


_PUSH_STEP = "push the ledger entry"


@pytest.mark.parametrize("base", ["main", "release/79.x"])
def test_the_record_goes_to_a_branch_of_its_own_and_asks_for_a_pull_request(tmp_path, base):
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True, timeout=60)
    repo = _Repo(tmp_path / "repo")
    before = repo.commit("the line")
    repo.git("remote", "add", "origin", origin.as_posix())
    repo.git("push", "-q", "origin", f"HEAD:refs/heads/{base}")
    record = repo.commit("record 79.14.0 as published", {"PUBLISHED.json": "{}\n"})
    out, summary = tmp_path / "out.txt", tmp_path / "summary.md"
    ran = _run(tmp_path, _step("upload", _PUSH_STEP), "", repo.path, BRANCH=base, VERSION="79.14.0", GITHUB_REPOSITORY="o/r",
               GITHUB_OUTPUT=out.as_posix(), GITHUB_STEP_SUMMARY=summary.as_posix())
    assert ran.returncode == 0, ran.stdout + ran.stderr
    heads = dict(line.split()[::-1] for line in repo.git("ls-remote", "--heads", "origin").splitlines())
    assert heads == {f"refs/heads/{base}": before, "refs/heads/ledger/79.14.0": record}
    assert out.read_text(encoding="utf-8").split() == ["branch=ledger/79.14.0"]
    command = f'gh pr create -R o/r --base {base} --head ledger/79.14.0 --title "record 79.14.0 as published" --body ""'
    assert command in ran.stdout and command in summary.read_text(encoding="utf-8")


def test_a_record_that_reached_no_branch_is_red(tmp_path):
    repo = _Repo(tmp_path / "repo")
    repo.commit("the line")
    repo.git("remote", "add", "origin", (tmp_path / "gone.git").as_posix())
    out = tmp_path / "out.txt"
    ran = _run(tmp_path, _step("upload", _PUSH_STEP), "sleep() { :; }\n", repo.path, BRANCH="main", VERSION="79.14.0",
               GITHUB_REPOSITORY="o/r", GITHUB_OUTPUT=out.as_posix(), GITHUB_STEP_SUMMARY=(tmp_path / "summary.md").as_posix())
    assert ran.returncode != 0 and "::error::" in ran.stdout and "79.14.0" in ran.stdout, ran.stdout + ran.stderr
    assert not out.exists()


def test_the_road_of_a_publication_lays_nothing_over_its_tree(tmp_path):
    repo, said = _overlay(tmp_path, "gate", _OF_THE_CHANGE, replay="false")
    assert repo.git("status", "--porcelain") == "" and said == ""


_OPEN = "RED: 3 known defects are open, and no release is made while one is"


@pytest.mark.parametrize("replay, code, printed, passes", [
    ("", 0, "closed", True), ("true", 0, "closed", True),
    ("", 1, _OPEN, False), ("false", 1, _OPEN, False), ("true", 1, _OPEN, True),
    ("true", 1, "RED: the known defects cannot be read: gone", False), ("true", 1, "RED: tools/open-defects.json is wrong:", False),
    ("true", 2, _OPEN, False), ("true", 127, "", False),
])
def test_an_open_defect_stops_every_road_but_a_replay(tmp_path, replay, code, printed, passes):
    stubs = 'gh() { echo file; }\npython() { echo "$PRINTED"; return "$PY_EXIT"; }\n'
    ran = _run(tmp_path, _step("gate", _DEFECTS_STEP), stubs, tmp_path, REPLAY=replay, VERSION="79.14.0", RUNNER_TEMP=tmp_path.as_posix(),
               PRINTED=printed, PY_EXIT=str(code))
    # The list describes defects of code that is not public and this log is: nothing the judge prints reaches it.
    assert not printed or printed not in ran.stdout + ran.stderr, ran.stdout + ran.stderr
    assert passes or "tools/open_defects.py" in ran.stderr, ran.stdout + ran.stderr
    assert (ran.returncode == 0) is passes, ran.stdout + ran.stderr
    assert ("would be refused today" in ran.stdout) is (passes and code == 1)


@pytest.mark.parametrize("replay, asked", [("", True), ("false", True), ("true", False)])
def test_only_a_replay_does_not_ask_the_index_about_its_own_version(tmp_path, replay, asked):
    stubs = 'jq() { echo firefox-79; }\npython() { echo "python $*"; }\n'
    ran = _run(tmp_path, _step("gate", _NUMBER_STEP), stubs, tmp_path, REPLAY=replay, VERSION="79.14.0", PREDICATE="predicate.json")
    assert ran.returncode == 0, ran.stdout + ran.stderr
    (command,) = [line for line in ran.stdout.splitlines() if line.startswith("python ")]
    assert command == "python -m invisible_core.release check" + (" --verify-index" if asked else "")
    wrong = _run(tmp_path, _step("gate", _NUMBER_STEP), stubs, tmp_path, REPLAY=replay, VERSION="78.14.0", PREDICATE="predicate.json")
    assert wrong.returncode != 0, "a number that is not the engine's stops every road"


def test_a_tree_without_an_engine_pointer_has_nothing_to_compare_and_one_with_it_does(tmp_path):
    step = _step("gate", _POINTER_STEP)
    stubs = "gh() { echo asked; return 7; }\njq() { echo 1; }\n"
    (tmp_path / "tree" / "ci").mkdir(parents=True)
    ran = _run(tmp_path, step, stubs, tmp_path / "tree", RUNNER_TEMP=tmp_path.as_posix())
    assert ran.returncode == 0 and "asked" not in ran.stdout, ran.stdout + ran.stderr
    (tmp_path / "tree" / "ci" / "engine-candidate.json").write_text('{"core_run": 1}', encoding="utf-8")
    ran = _run(tmp_path, step, stubs, tmp_path / "tree", RUNNER_TEMP=tmp_path.as_posix())
    assert ran.returncode != 0 and "asked" in ran.stdout, ran.stdout + ran.stderr


@pytest.mark.parametrize("base, tagged, replay", [
    ("release/79.x", False, "false"), ("release/79.x", True, "true"), ("main", False, "true"), ("", False, "true"),
])
def test_only_a_pull_request_that_asks_a_release_walks_its_own_tree(tmp_path, base, tagged, replay):
    repo = _Repo(tmp_path / "repo")
    repo.commit("released", {"pyproject.toml": 'version = "79.9.0"\n'})
    repo.git("tag", "v79.9.0")
    repo.commit("next", {"pyproject.toml": 'version = "79.10.0"\n'})
    if tagged:
        repo.git("tag", "v79.10.0")
    out = tmp_path / "out.txt"
    step = _step("plan", "plan", _WORKFLOWS / "publish-dry-run.yml")
    ran = _run(tmp_path, step, "", repo.path, BASE=base, GITHUB_OUTPUT=out.as_posix())
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert out.read_text(encoding="utf-8").split() == [f"replay={replay}"]
