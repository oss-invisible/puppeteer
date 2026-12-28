"""Every change of this public repository is read for names we do not publish: the job `published-names` runs the core's
action with the organization's key, and `gate` waits for it."""
import re
from pathlib import Path

import pytest

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
GATE = "tests.yml"  # the workflow that holds `gate`
NAME = "published-names"
KEY = "INVISIBLE_NAMES_KEY"
# The only lines of `gate`, besides its needs, that may name the job: where a gate also asks for each result by hand.
ASKED = ('echo "published-names: ${{ needs.published-names.result }}"',
         'test "${{ needs.published-names.result }}" = "success"',
         '"published-names=${{ needs.published-names.result }}" \\')

# The whole job, comments aside. No `needs`, no `if`, no `env` and no step but these two: it runs on every round, and the
# job that holds the key runs none of the code of the change it reads.
JOB = re.compile(
    r"    runs-on: ubuntu-latest\n"
    r"    timeout-minutes: 5\n"
    r"    permissions:\n"
    r"      contents: read\n"
    r"      pull-requests: read(?: +#.*)?\n"
    r"    steps:\n"
    r"      - uses: actions/checkout@[0-9a-f]{40}(?: +#.*)?\n"
    r"        with:\n"
    r"          fetch-depth: 0\n"
    r"          persist-credentials: false\n"
    r"      - uses: oss-invisible/core/\.github/actions/published-names@[0-9a-f]{40}(?: +#.*)?\n"
    r"        with:\n"
    r"          key: \$\{\{ secrets\.INVISIBLE_NAMES_KEY \}\}\n")


def jobs(text):
    """{name: the lines of the job, without comments and blank lines}."""
    parts = re.split(r"(?m)^  ([A-Za-z0-9_-]+):[ \t]*\n", text.split("\njobs:\n", 1)[1])
    return {name: "".join(line + "\n" for line in block.splitlines() if line.strip() and not line.lstrip().startswith("#"))
            for name, block in zip(parts[1::2], parts[2::2])}


def problems(workflows):
    """What stops the job from reading every change, or lets its key out, in {file name: text}."""
    found = []
    of_the_round = jobs(workflows[GATE])
    if NAME not in of_the_round:
        found.append("no job %s" % NAME)
    elif not JOB.fullmatch(of_the_round[NAME]):
        found.append("the job %s is not the one every repository has" % NAME)
    gate = of_the_round["gate"]
    needs = re.search(r"(?m)^    needs: \[([^\]]*)\]", gate)
    if not needs or NAME not in re.split(r"[,\s]+", needs.group(1)):
        found.append("gate does not wait for %s" % NAME)
    elif any(NAME in line and line.strip() not in ASKED for line in gate.replace(needs.group(0), "").splitlines()):
        found.append("gate names %s where only its result is asked for: a skip of it is never accepted" % NAME)
    if sum(text.count(KEY) for text in workflows.values()) != 1:
        found.append("the key is named in the one job and nowhere else")
    for file, text in workflows.items():
        for name, block in jobs(text).items():
            calls = "\n    uses: ./.github/workflows/%s\n" % GATE in "\n" + block
            if calls and "\n    secrets: inherit\n" not in "\n" + block:
                found.append("%s:%s calls the round without its secrets" % (file, name))
    return found


def tree():
    return {path.name: path.read_text(encoding="utf-8") for path in sorted(WORKFLOWS.glob("*.yml"))}


def test_every_change_is_read_for_the_names_and_the_gate_waits():
    assert problems(tree()) == []


def replaced(pattern, new):
    def change(text):
        changed, count = re.subn(pattern, new, text)
        assert count == 1, pattern
        return changed
    return change


def appended(job):
    return lambda text: text + job


@pytest.mark.parametrize("change", [
    pytest.param(replaced(r", published-names\]", "]"), id="out of the needs of gate"),
    pytest.param(replaced(r"\n  published-names:\n", "\n  other-name:\n"), id="no job of that name"),
    pytest.param(replaced(r"\n  published-names:\n", "\n  published-names:\n    if: false\n"), id="skipped"),
    pytest.param(replaced(r"\n  published-names:\n", "\n  published-names:\n    needs: short\n"), id="waits for a job"),
    pytest.param(replaced(r"(key: \$\{\{ secrets\.INVISIBLE_NAMES_KEY \}\}\n)", r"\1      - run: pip install -e .\n"),
                 id="runs code of the change"),
    pytest.param(replaced(r"(actions/published-names)@[0-9a-f]{40}", r"\1@main"), id="the action is not pinned"),
    pytest.param(appended("\n  other:\n    runs-on: ubuntu-latest\n    env:\n      K: ${{ secrets.INVISIBLE_NAMES_KEY }}\n"),
                 id="the key in another job"),
    pytest.param(replaced(r"\n  gate:\n", "\n  gate:\n    env:\n      SKIPPED: published-names\n"),
                 id="gate accepts its skip"),
    pytest.param(appended("\n  again:\n    uses: ./.github/workflows/%s\n" % GATE), id="a caller without the secrets"),
])
def test_a_job_that_reads_less_or_lets_the_key_out_is_red(change):
    workflows = tree()
    assert problems({**workflows, GATE: change(workflows[GATE])}) != []
