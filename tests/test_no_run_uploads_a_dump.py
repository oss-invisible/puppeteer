"""A run of this public repository never uploads a dump: a minidump holds the environment of its process, and with it the secrets of the job."""
from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import no_dumps  # noqa: E402

_STEP = "jobs:\n  a:\n    steps:\n      - uses: actions/upload-artifact@v4\n        with:\n          name: x\n          path: %s\n"


def test_no_upload_step_can_take_a_dump():
    assert no_dumps.problems(ROOT / ".github" / "workflows") == []


def test_a_folder_without_the_exclusions_is_red_and_the_fix_adds_them(tmp_path):
    (tmp_path / "w.yml").write_text(_STEP % "${{ runner.temp }}/evidence", encoding="utf-8")
    assert len(no_dumps.problems(tmp_path)) == 1
    assert no_dumps.fix(tmp_path) == 1
    assert no_dumps.problems(tmp_path) == []
    assert "!${{ runner.temp }}/evidence/**/*.dmp" in (tmp_path / "w.yml").read_text(encoding="utf-8")


def test_a_path_that_names_a_dump_is_red(tmp_path):
    (tmp_path / "w.yml").write_text(_STEP % "out/python.exe.dmp", encoding="utf-8")
    assert "uploads a dump" in no_dumps.problems(tmp_path)[0]
