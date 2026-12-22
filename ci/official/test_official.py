import json

import pytest

import merge
import run


def job(tmp_path, name, lines):
    directory = tmp_path / name
    directory.mkdir()
    (directory / "a.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")


def test_a_file_that_does_not_load_keeps_its_tests_in_the_count(tmp_path):
    for r in "12":
        job(tmp_path, "results-linux-stock-%s-1" % r, [{"test": "t/a.py::x", "outcome": "passed"}])
        job(tmp_path, "results-linux-ours-%s-1" % r,
            [{"collect_error": "t/a.py", "message": "ImportError: no By"}])
    rows = merge.table(*merge.load(tmp_path))
    assert [(x["stock1"], x["ours1"]) for x in rows] == [("passed", "load-error")]
    assert "ImportError: no By" in merge.summary(rows)


def test_what_never_finished_is_in_flight():
    collected, finished, in_flight = run.remaining(
        [{"collected": ["a", "b", "c"]}, {"start": "a"}, {"test": "a"}, {"start": "b"}])
    assert (collected, finished, in_flight) == (["a", "b", "c"], {"a"}, ["b"])


def test_the_part_of_a_file_is_fixed():
    assert run.part_of("x.py", 4) == run.part_of("x.py", 4)
    assert 1 <= run.part_of("y.py", 4) <= 4


def test_the_suites_own_arguments_follow_the_directory():
    config = {"args_for": {"a/bidi/": ["--bidi"]}}
    assert run.args_for("a/bidi/x_tests.py", config) == ["--bidi"]
    assert run.args_for("a/x_tests.py", config) == []


def test_a_name_we_lack_can_be_imported_by_the_probe_and_not_used():
    import importlib
    import sys

    import official_plugin

    finder = official_plugin._Placeholders()
    sys.meta_path.insert(0, finder)
    try:
        sys.modules["selenium"] = importlib.util.module_from_spec(
            importlib.machinery.ModuleSpec("selenium", None, is_package=True))
        from selenium.nothing.here import Thing

        assert Thing.ID is Thing
        with pytest.raises(NotImplementedError):
            Thing()
    finally:
        sys.meta_path.remove(finder)
        for name in [n for n in sys.modules if n.split(".")[0] == "selenium"]:
            del sys.modules[name]
