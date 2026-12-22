import json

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
