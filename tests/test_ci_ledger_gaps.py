"""scripts/ci_ledger_gaps.py against this repository's ledger and a fake index, and the run of the line asks it."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("ci_ledger_gaps", ROOT / "scripts" / "ci_ledger_gaps.py")
gaps_script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gaps_script)


def recorded() -> list:
    return [entry["version"] for entry in json.loads((ROOT / "PUBLISHED.json").read_text(encoding="utf-8"))["released"]]


def ask(tmp_path, served: list) -> int:
    page = tmp_path / "index.json"
    page.write_text(json.dumps({"releases": {version: [] for version in served}}), encoding="utf-8")
    return gaps_script.main(["--project-root", str(ROOT), "--index-json-url", page.as_uri()])


def test_a_served_version_the_ledger_does_not_record_is_red_and_named(tmp_path, capsys):
    assert ask(tmp_path, recorded() + ["999.0.0"]) == 1
    assert "999.0.0" in capsys.readouterr().err


def test_a_ledger_that_records_every_served_version_passes(tmp_path):
    assert ask(tmp_path, recorded()) == 0


def test_the_run_of_the_line_asks_it():
    workflow = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    claims = workflow.split("\n  claims:\n", 1)[1].split("\n  install-job:\n", 1)[0]
    assert "\n          python scripts/ci_ledger_gaps.py\n" in claims
