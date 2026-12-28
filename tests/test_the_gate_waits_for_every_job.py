"""`gate` is the one check the branch protection requires: a job it does not wait for stops nothing."""
import re
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


def _jobs(name):
    body = (WORKFLOWS / name).read_text(encoding="utf-8").replace("\r\n", "\n").split("\njobs:\n", 1)[1]
    parts = re.split(r"(?m)^  ([A-Za-z0-9_-]+):\n", body)
    return dict(zip(parts[1::2], parts[2::2]))


def test_the_gate_waits_for_every_job_of_the_round():
    jobs = _jobs("tests.yml")
    needs = re.search(r"(?m)^    needs: \[(.*)\]$", jobs["gate"]).group(1).split(", ")
    assert sorted(needs) == sorted(set(jobs) - {"gate"})
    assert "    if: always()\n" in jobs["gate"]
    # The only skips the verdict accepts: the whole round when its key is already judged, and the install as a user on a
    # line of the engine. Anything else skipped is red.
    reused = "core-on-index, short, unit, pytest (*, official, e2e, build, the wheel and sdist*, user-install"
    declared = ("\n          declared-skips: >-\n            ${{ needs.route.outputs.mode == 'reuse' && '%s' || "
                "startsWith(github.ref, 'refs/heads/engine/') && 'user-install' || '' }}\n" % reused)
    assert declared in jobs["gate"]
    assert re.search(r"(?m)^      - id: verdict\n        uses: oss-invisible/core/\.github/actions/verdict@[0-9a-f]{40}$", jobs["gate"])
    assert "\n          needs: ${{ toJSON(needs) }}\n" in jobs["gate"]
    assert "\n      actions: read\n" in jobs["gate"]


def test_the_e2e_runs_inside_the_round_and_nowhere_beside_it():
    assert "uses: ./.github/workflows/e2e.yml" in _jobs("tests.yml")["e2e"]
    trigger = (WORKFLOWS / "e2e.yml").read_text(encoding="utf-8").replace("\r\n", "\n")
    trigger = trigger.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
    assert not re.search(r"(?m)^  (push|pull_request):", trigger)


def test_every_job_that_tests_waits_for_the_short_check():
    jobs = _jobs("tests.yml")
    assert "\n    uses: ./.github/workflows/short.yml\n" in "\n" + jobs["short"]
    for job in ("unit", "official", "build", "user-install"):
        needs = re.search(r"(?m)^    needs: (.*)$", jobs[job]).group(1).strip("[]").split(", ")
        assert "short" in needs, job
    assert "\n    needs: build\n" in "\n" + jobs["e2e"]
