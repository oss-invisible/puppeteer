"""scripts/line_proof.py: only a green push run of a line of the engine, on the same tree, is a proof."""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("line_proof", ROOT / "scripts" / "line_proof.py")
line_proof = importlib.util.module_from_spec(spec)
spec.loader.exec_module(line_proof)

REPO = "oss-invisible/puppeteer"


def api_of(*runs):
    asked = []

    def api(path):
        asked.append(path)
        return {"workflow_runs": [{"id": i, "head_branch": branch, "head_commit": {"tree_id": tree}} for i, branch, tree in runs]}

    api.asked = asked
    return api


def test_a_green_push_of_a_line_with_the_tree_proves():
    api = api_of((3, "engine/firefox-79", "t"))
    assert line_proof.proving_run(REPO, "t", api) == 3
    assert api.asked == ["repos/oss-invisible/puppeteer/actions/workflows/tests.yml/runs?event=push&status=success&per_page=100"]


def test_another_branch_or_another_tree_does_not():
    assert line_proof.proving_run(REPO, "t", api_of((1, "main", "t"), (2, "release/79.x", "t"), (3, "engine/firefox-79", "u"))) is None
    assert line_proof.proving_run(REPO, "t", api_of()) is None
