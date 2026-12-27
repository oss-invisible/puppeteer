"""The judge, the runner and the rules of the upstream suite (official_suite/): what is red, what is green, what does not run."""
import json
import os
import subprocess
import sys
from pathlib import Path

import runpy
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "official_suite"))
import judge  # noqa: E402
import rules  # noqa: E402
import run  # noqa: E402

GROUPS = {"a": {"open": "no", "message": "-"}, "cdp": {"open": "no", "message": "createCDPSession"}, "z": {"open": "yes", "message": "-"}}
STOCK = {("linux", "m::a"): "passed", ("linux", "m::b"): "passed"}


def ours(a=("passed", ""), b=("passed", "")):
    return {("ours", "linux"): {"m::a": a, "m::b": b}}


def reds(differences, results, **flags):
    return judge.judge(STOCK, differences, GROUPS, results, [], **flags)


def test_same_as_stock_is_green():
    assert reds({}, ours()) == []


def test_a_difference_is_red_unless_it_is_listed():
    assert "not listed" in reds({}, ours(a=("failed", "x")))[0]
    assert reds({("linux", "m::a"): "a"}, ours(a=("failed", "x"))) == []


def test_a_listed_test_that_passes_is_red():
    assert "remove its line" in reds({("linux", "m::a"): "a"}, ours())[0]


def test_a_group_with_a_message_takes_no_other_message():
    listed = {("linux", "m::a"): "cdp"}
    assert reds(listed, ours(a=("failed", "AttributeError: no createCDPSession"))) == []
    assert "not the one of the group" in reds(listed, ours(a=("failed", "boom")))[0]


def test_a_bench_stand_in_is_red_even_when_listed():
    found = reds({("linux", "m::a"): "a"}, ours(a=("failed", "NotImplementedError: bench stand-in: Launcher")))
    assert len(found) == 1 and "stand-in" in found[0]


def test_a_test_that_did_not_run_and_an_unknown_one_are_red():
    found = reds({}, {("ours", "linux"): {"m::a": ("passed", ""), "m::c": ("passed", "")}})
    assert any("did not run" in line for line in found) and any("not in stock.tsv" in line for line in found)


def test_an_open_group_is_red_only_in_a_release():
    listed, results = {("linux", "m::a"): "z"}, ours(a=("failed", ""))
    assert reds(listed, results) == []
    assert "still open" in reds(listed, results, release=True)[0]


def for_good(**over):
    return {"class": "firefox", "open": "no", "message": "^AssertionError: 'Chrome' not found$", "reason": "the name of Chromium",
            "source": "retail Firefox 159 answers the same", "fixed_by": "", **over}


def judged(group, results, lines=("m::a",)):
    return judge.judge(STOCK, {("linux", test): "g" for test in lines}, {"g": group}, results, [], release=True)


CHROME = ("failed", "AssertionError: 'Chrome' not found")


@pytest.mark.parametrize("kind", ["firefox", "page-visible"])
def test_a_release_carries_a_case_that_stays_different_with_its_proof(kind):
    assert judged(for_good(**{"class": kind}), ours(a=CHROME)) == []


@pytest.mark.parametrize("over, said", [({"source": ""}, "names no proof"), ({"source": "-"}, "names no proof"),
                                        ({"reason": ""}, "names no reason"), ({"message": "not found"}, "anchored"),
                                        ({"message": "-"}, "anchored"), ({"message": "^not found\\$"}, "anchored"),
                                        ({"message": "^not found"}, "anchored"), ({"message": "not found$"}, "anchored"),
                                        ({"message": "^a|not found$"}, "anchored"), ({"message": "^.*not found.*$"}, "anchored"),
                                        ({"message": "^AssertionError.*$"}, "anchored"), ({"message": "^not (found)$"}, "anchored"),
                                        ({"message": "^not [a-z]+$"}, "anchored"), ({"message": "^\\w+$"}, "anchored"),
                                        ({"open": "yes"}, "open = no")])
def test_a_case_that_stays_different_is_red_without_what_proves_it(over, said):
    assert any(said in line for line in judged(for_good(**over), ours(a=CHROME)))


@pytest.mark.parametrize("message", ["^AssertionError: 'Chrome' not found$", r"^\d+ != 59$", r"^a \(b\) \[0\]\.\n c \| d \$$"])
def test_literal_text_with_numbers_is_a_message_of_one_failure(message):
    assert judge.ONE_FAILURE.fullmatch(message)


def test_a_case_that_stays_different_takes_no_other_message_and_may_not_pass():
    assert "not the one of the group" in judged(for_good(), ours(a=("failed", "AssertionError: 'Chrome' not found\nTimeout")))[0]
    assert "remove its line" in judged(for_good(), ours())[0]


def test_a_group_that_stays_different_holds_one_case():
    found = judged(for_good(), ours(a=CHROME, b=CHROME), lines=("m::a", "m::b"))
    assert any("holds one case, not 2" in line for line in found)


ENDED = ("failed", "the process ended during this test (exit 1)")
PROOF = "tests/test_puppeteer_e2e.py::test_window_open_without_a_gesture_is_blocked_as_in_firefox"


def retail(**over):
    return for_good(**{"class": "retail", "message": r"^the process ended during this test \(exit 1\)$",
                       "source": "pref dom.disable_open_during_load (default true)", "proof": PROOF, **over})


@pytest.mark.parametrize("source", ["pref dom.disable_open_during_load (default true)",
                                    "dom/base/nsGlobalWindowOuter.cpp:6000 blocks it"])
def test_a_release_carries_what_firefox_does_too_with_its_test(source):
    assert judged(retail(source=source), ours(a=ENDED)) == []


@pytest.mark.parametrize("over, said", [
    ({"proof": ""}, "names a test"), ({"proof": None}, "names a test"),
    ({"proof": "tests/test_puppeteer_e2e.py::test_that_is_not_there"}, "names a test"),
    ({"proof": "tests/test_not_there.py::test_x"}, "names a test"),
    ({"proof": "official_suite/judge.py::judge"}, "names a test"),
    ({"proof": "tests/test_official_suite_judge.py::retail"}, "names a test"),
    ({"source": "Firefox blocks popups"}, "preference"), ({"source": "src/invisible_puppeteer/page.py"}, "preference"),
    ({"message": "-"}, "anchored"), ({"open": "yes"}, "open = no")])
def test_what_firefox_does_too_is_red_without_what_proves_it(over, said):
    assert any(said in line for line in judged(retail(**over), ours(a=ENDED)))


def test_what_firefox_does_too_is_red_when_it_passes_or_fails_otherwise():
    assert "remove its line" in judged(retail(), ours())[0]
    assert "not the one of the group" in judged(retail(), ours(a=("failed", "AssertionError: 2 != 1")))[0]


PROMISE = 'README.md: "The viewport defaults to the fingerprint\'s screen size instead of Puppeteer\'s 800x600."'
VIEWPORT = "tests/test_puppeteer_e2e.py::test_the_viewport_is_the_profile_screen_not_800x600"


def design(**over):
    return for_good(**{"class": "design", "message": r"^AssertionError: \d+ != 800$", "source": PROMISE, "proof": VIEWPORT, **over})


@pytest.mark.parametrize("width", [1366, 1920])
def test_a_release_carries_a_documented_choice_with_its_test(width):
    assert judged(design(), ours(a=("failed", f"AssertionError: {width} != 800"))) == []


@pytest.mark.parametrize("over, said", [
    ({"proof": ""}, "names a test"), ({"proof": "tests/test_puppeteer_e2e.py::test_that_is_not_there"}, "names a test"),
    ({"source": "README.md:111"}, "quotes the promise"),
    ({"source": 'README.md: "a sentence the file does not say"'}, "quotes the promise"),
    ({"source": 'NOT-THERE.md: "a sentence long enough to count"'}, "quotes the promise"),
    ({"message": "^AssertionError: .* != 800$"}, "anchored"), ({"message": r"^AssertionError: \d+"}, "anchored")])
def test_a_documented_choice_is_red_without_what_proves_it(over, said):
    assert any(said in line for line in judged(design(**over), ours(a=("failed", "AssertionError: 1366 != 800"))))


def test_a_documented_choice_is_red_when_it_passes_or_fails_otherwise():
    assert "remove its line" in judged(design(), ours())[0]
    assert "not the one of the group" in judged(design(), ours(a=("failed", "AssertionError: 1366 != 375")))[0]


GOTO = "tests/test_page.py::TestGoto::test_goto_bad_resource"
NEVER = ("failed", "invisible_puppeteer.errors.TimeoutError: Navigation Timeout Exceeded: 30000 ms exceeded.")


OFFLINE = "tests/test_page.py::TestOfflineMode::test_offline_mode"
NONE = ("failed", "AttributeError: 'NoneType' object has no attribute 'status'")


@pytest.mark.parametrize("engine, result, excused", [(77, NONE, True), (78, NONE, True), (79, NONE, True), (80, NONE, False),
                                                    (78, NEVER, False), (77, NEVER, True)])
def test_the_offline_reload_race_is_excused_until_firefox_80(engine, result, excused):
    assert judge.lost_its_race(OFFLINE, result, engine) is excused


@pytest.mark.parametrize("engine, result, red", [(77, NEVER, False), (78, NEVER, True),
                                                 (77, ("failed", "AssertionError: 2 != 1"), True),
                                                 (77, ("failed", NEVER[1] + " more"), True)])
def test_our_race_is_excused_for_its_one_failure_until_the_engine_that_fixes_it(engine, result, red):
    stock = {("linux", GOTO): "passed"}
    found = judge.judge(stock, {}, {}, {("ours", "linux"): {GOTO: result}}, [], engine=engine)
    assert bool(found) == red


@pytest.mark.parametrize("test", ["tests/test_page.py::TestAuthenticate::test_auth",
                                  "tests/test_page.py::TestAuthenticateFailed::test_auth_fail", OFFLINE])
def test_the_goto_that_never_returns_is_excused_for_these_tests_until_firefox_78(test):
    assert judge.lost_its_race(test, NEVER, 77)
    assert not judge.lost_its_race(test, NEVER, 78)
    assert not judge.lost_its_race(test, ("failed", NEVER[1] + " more"), 77)
    assert not judge.lost_its_race(test, NEVER)


def race(**over):
    return {"class": "race", "open": "yes", "message": "was destroyed", "source": "file.cpp:1", "fixed_by": "firefox-78", **over}


def raced(group, engine=77, results=None, release=True):
    return judge.judge(STOCK, {("linux", "m::a"): "r"}, {"r": group}, results or ours(), [], release=release, engine=engine)


def test_a_race_may_pass_or_fail_with_its_message_and_with_no_other():
    assert raced(race()) == []
    assert raced(race(), results=ours(a=("failed", "Execution context was destroyed"))) == []
    assert "not the one of the group" in raced(race(), results=ours(a=("failed", "Timeout")))[0]


def test_a_race_without_a_message_is_red():
    assert any("names no message" in line for line in raced(race(message="-", fixed_by="")))


def test_a_release_carries_an_open_race_only_when_a_newer_engine_fixes_it():
    assert raced(race()) == []
    assert "still open" in raced(race(fixed_by=""))[0]


@pytest.mark.parametrize("group, engine", [(race(), 78), (race(open="no"), 78), (race(), 79), (race(fixed_by="firefox-77"), 77)])
def test_a_race_line_on_the_engine_that_fixes_it_is_red_in_every_round(group, engine):
    for release in (False, True):
        got = raced(group, engine, release=release)
        assert len(got) == 1 and "remove its line" in got[0]


@pytest.mark.parametrize("group", [race(**{"class": "3"}), race(message="-"), race(source=""), race(fixed_by="engine 78")])
def test_fixed_by_is_taken_only_from_a_race_with_message_and_source(group):
    got = raced(group)
    assert any("fixed_by names the engine" in line for line in got) and any("still open" in line for line in got)


@pytest.mark.parametrize("message, refused", [(".*", True), (".+", True), ("", True), ("^", True), ("-", False), ("was destroyed", False)])
def test_a_message_that_accepts_any_failure_is_red(message, refused):
    got = judge.judge(STOCK, {}, {"r": race(message=message, fixed_by="")}, ours(), [])
    assert any("accepts any failure" in line for line in got) is refused


@pytest.mark.parametrize("pointer, engine", [(None, 77), ("firefox-78-candidate", 78), ("firefox-76-candidate", 77)])
def test_the_engine_of_a_round_is_the_package_or_its_newer_candidate(tmp_path, monkeypatch, pointer, engine):
    (tmp_path / "pyproject.toml").write_text('version = "77.65.2"\n', encoding="utf-8")
    if pointer:
        (tmp_path / "ci").mkdir()
        (tmp_path / "ci" / "engine-candidate.json").write_text('{"seal_tag": "%s"}' % pointer, encoding="utf-8")
    monkeypatch.setattr(judge, "ROOT", tmp_path)
    assert judge.engine_in_use() == engine


def test_fresh_stock_has_to_be_stock_tsv():
    results = ours()
    results[("stock", "linux")] = {"m::a": ("passed", ""), "m::b": ("failed", "")}
    assert "stock gave failed" in reds({}, results, fresh_stock=True)[0]


def test_the_lists_only_shorten():
    assert judge.shortened(STOCK, STOCK, {("linux", "m::a"): "a"}, {}) == []
    assert len(judge.shortened(STOCK, {}, {}, {("linux", "m::a"): "a"})) == 3


ERROR = r"invisible_puppeteer\.errors\.PyppeteerError: "
DOCUMENTED = 'README.md: "isMobile, hasTouch and deviceScaleFactor are set at launch, in defaultViewport, and another value is refused by name."'


def refusal(**over):
    group = {"class": "refusal", "open": "no", "reason": "the profile has no touch screen", "source": DOCUMENTED,
             "message": rf"^{ERROR}this browser refuses isMobile: width and height can be set$"}
    return {**group, **over}


def test_a_refusal_by_name_may_bring_a_new_line():
    assert judge.unrefused("r", refusal()) == []
    assert judge.shortened(STOCK, STOCK, {}, {("linux", "m::a"): "r"}, groups={"r": refusal()}) == []


@pytest.mark.parametrize("over, said", [
    ({"message": "^AssertionError: 2 != 1$"}, "the whole error"),
    ({"message": rf"^{ERROR}this browser refuses : width and height can be set$"}, "the whole error"),
    ({"message": rf"^{ERROR}isMobile cannot be changed$"}, "the whole error"),
    ({"message": rf"^{ERROR}this browser refuses isMobile: \d+$"}, "the whole error"),
    ({"message": "refuses"}, "the whole error"), ({"open": "yes"}, "open = no"), ({"source": "src"}, "documented"),
    ({"source": 'README.md: "The viewport defaults to the fingerprint\'s screen size"'}, "documented")])
def test_any_other_new_line_is_red(over, said):
    assert any(said in line for line in judge.unrefused("r", refusal(**over)))
    assert judge.shortened(STOCK, STOCK, {}, {("linux", "m::a"): "r"}, groups={"r": refusal(**over)}) != []


def test_a_new_line_of_another_class_is_red():
    assert judge.shortened(STOCK, STOCK, {}, {("linux", "m::a"): "d"}, groups={"d": design()}) != []


RETAIL_TEST = "playwright:tests/test_a_drag_past_the_block_selects_as_on_retail_e2e.py::test_a_drag_past_the_block_selects_as_on_retail"
WINDOWS_LINE, LINUX_LINE = ("windows", "m::a"), ("linux", "m::a")


def test_a_line_of_linux_may_follow_that_of_windows_with_a_test_against_retail():
    groups = {"d": for_good(proof=RETAIL_TEST)}
    assert judge.shortened(STOCK, STOCK, {WINDOWS_LINE: "d"}, {WINDOWS_LINE: "d", LINUX_LINE: "d"}, groups=groups) == []


@pytest.mark.parametrize("base, proof", [
    ({}, RETAIL_TEST),
    ({WINDOWS_LINE: "another"}, RETAIL_TEST),
    ({("windows", "m::b"): "d"}, RETAIL_TEST),
    ({WINDOWS_LINE: "d"}, ""),
    ({WINDOWS_LINE: "d"}, None),
    ({WINDOWS_LINE: "d"}, "tests/test_puppeteer_e2e.py::test_a_click"),
    ({WINDOWS_LINE: "d"}, "elsewhere:tests/test_a.py::test_b"),
    ({WINDOWS_LINE: "d"}, "playwright:README.md")])
def test_a_line_of_linux_is_red_without_its_line_of_windows_or_its_test(base, proof):
    groups = {"d": for_good(proof=proof)}
    found = judge.shortened(STOCK, STOCK, base, {**base, LINUX_LINE: "d"}, groups=groups)
    assert [line for line in found if "a new line" in line] == [f"{LINUX_LINE}: a new line of differences.tsv: the list may only shorten"]


def test_a_new_line_of_windows_is_red_whatever_linux_lists():
    groups = {"d": for_good(proof=RETAIL_TEST)}
    found = judge.shortened(STOCK, STOCK, {LINUX_LINE: "d"}, {LINUX_LINE: "d", WINDOWS_LINE: "d"}, groups=groups)
    assert found == [f"{WINDOWS_LINE}: a new line of differences.tsv: the list may only shorten"]


def test_the_error_the_package_raises_is_the_one_a_group_names():
    errors = runpy.run_path(str(judge.ROOT / "src" / "invisible_puppeteer" / "errors.py"))
    said = errors["refused"]("isMobile", "width and height can be set")
    assert f"{judge.REFUSAL_ERROR}{said}" == f"invisible_puppeteer.errors.{type(said).__name__}: " \
        "this browser refuses isMobile: width and height can be set"
    assert str(said).startswith(errors["REFUSED"])


def test_a_test_a_rule_takes_out_needs_no_line_and_may_lose_it():
    stock, differences = judge.applicable(STOCK, {("linux", "m::a"): "a"}, {"m::a": "a-rule"})
    assert differences == {} and {test for _, test in stock} == {test for _, test in STOCK} - {"m::a"}
    assert judge.shortened(STOCK, stock, {}, {}, {"m::a": "a-rule"}) == []
    assert judge.shortened(STOCK, stock, {}, {}) != []


def test_the_lists_of_this_tree_hold_together():
    stock = judge.read_stock((judge.HERE / "stock.tsv").read_text(encoding="utf-8"))
    differences = judge.read_differences((judge.HERE / "differences.tsv").read_text(encoding="utf-8"))
    groups = {row["group"]: row for row in judge.table((judge.HERE / "groups.tsv").read_text(encoding="utf-8"))}
    assert len(stock) > 800 and differences
    assert not set(differences) - set(stock)
    assert set(differences.values()) <= set(groups)
    assert all(row["open"] in ("yes", "no") and row["class"] in ("1", "3", "race", "refusal", *judge.FOR_GOOD) and row["source"] and row["reason"] for row in groups.values())


def test_every_file_is_in_one_part():
    names = [f"tests/test_{i}.py" for i in range(30)]
    parts = run.split(names, 4, dict({n: 1 for n in names}, **{names[0]: 500}))
    assert sorted(n for part in parts for n in part) == sorted(names)
    assert parts[0] == [names[0]]


def test_a_killed_process_loses_no_test(tmp_path):
    # A stand-in for pytest: it starts the tests it was not told to skip, and dies in the second.
    fake = tmp_path / "fake.py"
    fake.write_text(
        "import json, os\n"
        "skip = os.environ['OFFICIAL_SKIP']\n"
        "done = json.load(open(skip)) if os.path.exists(skip) else []\n"
        "log = open(os.environ['OFFICIAL_LOG'], 'a')\n"
        "for n in ['t.py::a', 't.py::b', 't.py::c']:\n"
        "    if n in done: continue\n"
        "    log.write(json.dumps({'start': n}) + '\\n'); log.flush()\n"
        "    if n == 't.py::b': os._exit(1)\n"
        "    log.write(json.dumps({'end': n, 'outcome': 'passed', 'message': ''}) + '\\n'); log.flush()\n"
        "log.write(json.dumps({'done': True}) + '\\n')\n")
    results, why = run.run_file("t.py", [sys.executable, str(fake)], tmp_path, {**os.environ}, tmp_path)
    assert why is None
    assert {name: value[0] for name, value in results.items()} == {"t.py::a": "passed", "t.py::b": "failed", "t.py::c": "passed"}


def test_the_downloaded_tests_get_no_token_of_the_job():
    assert run.without_tokens({"GITHUB_TOKEN": "a", "GH_TOKEN": "b", "Github_Token": "c", "PATH": "p"}) == {"PATH": "p"}


def test_a_file_that_cannot_be_imported_gives_every_test_an_error(tmp_path):
    fake = tmp_path / "fake.py"
    fake.write_text(
        "import json, os\n"
        "log = open(os.environ['OFFICIAL_LOG'], 'a')\n"
        "log.write(json.dumps({'collect_error': 'a/test_b.py', 'message': 'E ModuleNotFoundError: no module x'}) + '\\n')\n")
    expected = ["a/test_b.py::test_a", "a/test_b.py::TestX::test_b", "a/test_bb.py::test_c"]
    results, why = run.run_file("a/test_b.py", [sys.executable, str(fake)], tmp_path, {**os.environ}, tmp_path, expected)
    assert why is None
    assert sorted(results) == ["a/test_b.py::TestX::test_b", "a/test_b.py::test_a"]
    assert {value[0] for value in results.values()} == {"error"}
    # A file stock.tsv knows nothing of is broken: nothing would be judged.
    assert run.run_file("a/test_b.py", [sys.executable, str(fake)], tmp_path, {**os.environ}, tmp_path)[1]


@pytest.mark.parametrize("source, rule", [
    ("from pyppeteer.launcher import Launcher\ndef test_a():\n    Launcher()", "internal-name"),
    ("from pyppeteer.page import convertPrintParameterToInches\ndef test_a():\n    convertPrintParameterToInches('1px')", "internal-name"),
    ("class T:\n    def test_a(self):\n        self.page._client.send('x')", "private-attribute"),
    ("class T:\n    def test_a(self):\n        self._old = 1\n        assert self.__class__", None),
    ("from pyppeteer.errors import NetworkError\ndef test_a():\n    NetworkError", None),
    ("from pyppeteer.frame_manager import Frame\ndef test_a():\n    Frame", None),
    ("from pyppeteer.chromium_downloader import current_platform\ndef test_a():\n    current_platform()", None),
    ("import pyppeteer\ndef test_a():\n    pyppeteer.DEBUG = True", None),
    ("from pyppeteer.launcher import Launcher\ndef test_a():\n    pass", None),
    ("def test_a():\n    goto('https://example.com/a')\n    goto('http://localhost/')", "outside-laboratory: example.com"),
    ("def test_a():\n    goto('http://google.com'), goto('http://www.example.com')", "outside-laboratory: google.com, www.example.com"),
    ("def test_a():\n    \"\"\"http://example.com/\"\"\"\n    goto('http://127.0.0.1:1/'), goto('http://a.test/'), goto(f'http://{host}/')", None),
    ("def test_a():\n    reload(waitUntil='networkidle2')\n    assert responses['a.css'].fromCache", "cache-read-after-networkidle2"),
    ("def test_a():\n    goto(u, waitUntil='networkidle2')\n    assert responses['sw.html'].status == 200", None),
    ("def test_a():\n    reload()\n    assert responses['a.css'].fromCache", None),
])
def test_a_rule_reads_the_source_of_a_test(source, rule):
    assert list(rules.inapplicable(source).values()) == ([rule] if rule else [])


def test_a_test_a_rule_matches_does_not_run(tmp_path):
    (tmp_path / "test_x.py").write_text("class TestX:\n    def test_in(self): pass\n    def test_out(self): pass\n")
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    env = dict(os.environ, PYTHONPATH=str(judge.HERE), OFFICIAL_INAPPLICABLE='["TestX.test_out"]')
    command = [sys.executable, "-m", "pytest", "test_x.py", "-p", "plugin_log", "-p", "no:cacheprovider"]
    results, why = run.run_file("test_x.py", command, tmp_path, env, tmp_path)
    assert why is None and [name.split("::")[-1] for name in results] == ["test_in"]


def test_a_failing_teardown_keeps_the_message_of_the_call(tmp_path):
    (tmp_path / "test_masked.py").write_text(
        "import unittest\n\n\n"
        "class T(unittest.TestCase):\n"
        "    def test_refused(self):\n"
        "        raise RuntimeError('pdf is not supported by this browser')\n\n"
        "    def tearDown(self):\n"
        "        raise FileNotFoundError('no test.pdf')\n",
        encoding="utf-8",
    )
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    log = tmp_path / "log.jsonl"
    env = dict(os.environ, OFFICIAL_LOG=str(log), PYTHONPATH=str(Path(__file__).resolve().parents[1] / "official_suite"))
    subprocess.run([sys.executable, "-m", "pytest", "-p", "plugin_log", "-q", "test_masked.py"],
                   cwd=tmp_path, env=env, capture_output=True, timeout=120)
    end = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if '"end"' in line]
    assert "pdf is not supported" in end[0]["message"]


def test_the_two_halves_of_a_file_run_every_class_once(tmp_path):
    (tmp_path / "tests").mkdir()
    source = "class A:\n    pass\n\n\nclass B:\n    pass\n\n\nclass C:\n    pass\n"
    (tmp_path / "tests" / "test_page.py").write_text(source, encoding="utf-8")
    units = run.test_files(tmp_path)
    assert units == ["tests/test_page.py#0", "tests/test_page.py#1"]
    assert sorted(t for unit in units for t in run.targets(unit, source)) == ["tests/test_page.py::" + c for c in "ABC"]


@pytest.mark.parametrize("engine", ["", "/engine/firefox"])
def test_the_bench_launches_our_side_at_scale_one(engine):
    script = """
import asyncio, sys
import invisible_puppeteer
async def fake(options):
    return options
invisible_puppeteer.launch = fake
sys.path.insert(0, sys.argv[1])
import plugin_ours
from pyppeteer import launch
print(asyncio.run(launch({"args": ["--no-sandbox"]}, headless=True)))
"""
    bench = Path(__file__).resolve().parents[1] / "official_suite"
    env = {name: value for name, value in os.environ.items() if name != "INVPW_BINARY_PATH"}
    if engine:
        env["INVPW_BINARY_PATH"] = engine
    done = subprocess.run([sys.executable, "-c", script, str(bench)], capture_output=True, text=True, timeout=60, env=env)
    launched = {"args": ["--no-sandbox"], "headless": True,
                "pin": {"screen.dpr": 1.0, "screen.width": 1920, "screen.height": 1080}, "locale": "en-US"}
    if engine:
        launched["executablePath"] = engine
    assert done.stdout.strip() == str(launched), done.stderr


WAIT = "tests/test_page.py::TestWaitFor::test_wait_for_timeout"


def judged_wait(message, test=WAIT, fresh=False):
    """The reds of a round where both sides, or this package alone, ended `test` with `message`."""
    results = {("ours", "windows"): {test: ("failed", message)}}
    if fresh:
        results[("stock", "windows")] = {test: ("failed", message)}
    return judge.judge({("windows", test): "passed"}, {}, GROUPS, results, [], fresh_stock=fresh)


@pytest.mark.parametrize("value", ["0.09974840000000995", "0.084", "0.0999"])
def test_the_race_of_a_test_is_excused_on_both_sides(value):
    assert judged_wait(f"AssertionError: {value} not greater than 0.1", fresh=True) == []


@pytest.mark.parametrize("message", [
    "AssertionError: 0.0839 not greater than 0.1", "AssertionError: 0.1 not greater than 0.1",
    "AssertionError: 0.0997 not greater than 0.2", "AssertionError: 0.0997 not greater than 0.1 : and more",
    "AssertionError: False is not true"])
def test_another_failure_of_that_test_is_red_on_both_sides(message):
    found = judged_wait(message, fresh=True)
    assert any("not listed" in line for line in found) and any("stock gave failed" in line for line in found)


#: one failure of each row of the class `clock`, as a report reads it
CLOCK_FAILURES = {
    "tests/test_frame.py::TestWaitForFunction::test_poll_on_interval": "AssertionError: [True] is not false",
    "tests/test_frame.py::TestWaitForFunction::test_poll_on_raf": "AssertionError: [True] is not false",
    "tests/test_frame.py::TestWaitForSelector::test_wait_for_selector_node_mutation": "AssertionError: [] is not true",
    "tests/test_page.py::TestConsole::test_console_event": "AssertionError: 0 != 1",
    "tests/test_page.py::TestConsole::test_console_window": "AssertionError: 0 != 1",
    WAIT: "AssertionError: 0.0997 not greater than 0.1",
    "tests/test_browser.py::TestBrowser::test_crash": "AssertionError: [] is not true",
}


#: one failure of each of the two tests of the humanized pointer, as a report of run 51602136810 reads it
HUMAN_FAILURES = {
    "tests/test_input.py::TestClick::test_click_events": (
        "AssertionError: Lists differ: ['mou[37 chars]mousemove', 'mousemove', 'mousemove', 'mousedo[38 chars]nge'] != "
        "['mou[37 chars]mousedown', 'mouseup', 'click', 'input', 'change'] First differing element 3: 'mousemove' 'mousedown' "
        "First list contains 3 additional elements. First extra element 8: 'click'"),
    "tests/test_input.py::TestClick::test_mouse_movement": (
        "AssertionError: Lists differ: [[101, 101], [103, 104], [105, 109], [109, 1[203 chars]300]] != [[120, 140], [140, 180], "
        "[160, 220], [180, 260], [200, 300]] First differing element 0: [101, 101] [120, 140] First list contains 16 additional "
        "elements. First extra element 5: [118, 130] + [[120, 140], [14"),
}


def test_the_humanized_pointer_is_two_tests_and_its_promise_is_in_the_readme():
    assert set(judge.HUMAN) == set(HUMAN_FAILURES)
    assert judge.holds_promise(judge.HUMAN_PROMISE)
    assert judge.holds_test(judge.HUMAN_PROOF)
    stock = judge.read_stock((judge.HERE / "stock.tsv").read_text(encoding="utf-8"))
    for test in judge.HUMAN:
        assert ("windows", test) in stock, test


@pytest.mark.parametrize("test", sorted(HUMAN_FAILURES))
def test_a_test_of_the_humanized_pointer_takes_its_one_failure_and_no_other(test):
    assert judged_wait(HUMAN_FAILURES[test], test=test) == []
    other_events = HUMAN_FAILURES[test].replace("'mousemove' 'mousedown'", "'mouseenter' 'mousedown'").replace("300]]", "299]]")
    for other in (other_events, "AssertionError: False is not true", "TimeoutError: "):
        assert any("not listed" in line for line in judged_wait(other, test=test)), other
    # the stock client moves in straight steps: the same failure there is red
    assert any("stock gave failed" in line for line in judged_wait(HUMAN_FAILURES[test], test=test, fresh=True))


#: the clicks where the path leaves the small checkbox and comes back before the press, as a report of run 52159870627 reads it
LEAVING_FAILURE = (
    "AssertionError: Lists differ: ['mou[37 chars]mouseout', 'mouseleave', 'mouseover', 'mouseen[143 chars]nge'] != "
    "['mou[37 chars]mousedown', 'mouseup', 'click', 'input', 'change'] First differing element 3: 'mouseout' 'mousedown' "
    "First list contains 11 additional elements. First extra element 8: 'mousemove'")


def test_a_click_whose_path_leaves_the_target_and_comes_back_takes_that_one_failure():
    test = "tests/test_input.py::TestClick::test_click_events"
    assert judged_wait(LEAVING_FAILURE, test=test) == []
    # another first event, two names that do not agree, or another list of the click stay red
    others = (LEAVING_FAILURE.replace("mouseout", "mouseleave"),
              LEAVING_FAILURE.replace("'mouseout' 'mousedown'", "'mousemove' 'mousedown'"),
              LEAVING_FAILURE.replace("'input', 'change']", "'change', 'input']"))
    for other in others:
        assert any("not listed" in line for line in judged_wait(other, test=test)), other
    assert any("stock gave failed" in line for line in judged_wait(LEAVING_FAILURE, test=test, fresh=True))


def test_a_third_test_cannot_take_the_failure_of_the_humanized_pointer():
    for message in HUMAN_FAILURES.values():
        found = judged_wait(message, test="tests/test_input.py::TestClick::test_click_the_button")
        assert any("not listed" in line for line in found), message


def test_the_class_clock_is_the_closed_list_and_each_row_names_its_window():
    assert set(judge.CLOCK) == set(CLOCK_FAILURES)
    stock = judge.read_stock((judge.HERE / "stock.tsv").read_text(encoding="utf-8"))
    for test, (source, _) in judge.CLOCK.items():
        path, _, line = source.partition(":")
        assert path == test.split("::")[0] and line.isdigit(), test
        assert ("windows", test) in stock, test


@pytest.mark.parametrize("test", sorted(CLOCK_FAILURES))
def test_a_row_of_clock_takes_its_one_failure_on_both_sides_and_no_other(test):
    assert judged_wait(CLOCK_FAILURES[test], test=test, fresh=True) == []
    for other in (CLOCK_FAILURES[test] + " : and more", "AssertionError: False is not true", "TimeoutError: "):
        found = judged_wait(other, test=test, fresh=True)
        assert any("not listed" in line for line in found) and any("stock gave failed" in line for line in found), other


def test_the_message_of_a_race_excuses_no_other_test():
    found = judged_wait("AssertionError: 0.0997 not greater than 0.1", test="tests/test_page.py::TestWaitFor::test_other", fresh=True)
    assert any("not listed" in line for line in found) and any("stock gave failed" in line for line in found)


LEFT, CAUSE = ("tests/test_browser_context.py::TestBrowserContext::test_default_context",
               "tests/test_browser_context.py::TestBrowserContext::test_across_session")
REFUSED = "invisible_puppeteer.errors.BrowserError: there is no websocket endpoint: the browser is driven over a pipe"


def cascaded(cause, message="AssertionError: 2 != 1", test=LEFT, system="linux"):
    """The reds about `test` in a round of linux, where CAUSE ended with `cause` (None: it did not run) on `system`."""
    stock = {("linux", test): "passed", ("linux", CAUSE): "passed"}
    results = {("ours", "linux"): {test: ("failed", message)}}
    if cause is not None:
        results.setdefault(("ours", system), {})[CAUSE] = cause
    listed = {("linux", CAUSE): "cdp"} if cause is not None and cause[0] == "failed" else {}
    groups = {"cdp": {"open": "no", "message": "-"}}
    return [line for line in judge.judge(stock, listed, groups, results, []) if line.startswith(f"linux {test}:")]


def test_the_cascade_is_one_test_and_its_cause_is_in_the_suite():
    assert set(judge.CASCADE) == {LEFT}
    assert judge.CASCADE[LEFT][0] == CAUSE
    stock = judge.read_stock((judge.HERE / "stock.tsv").read_text(encoding="utf-8"))
    for test in (LEFT, CAUSE):
        assert ("linux", test) in stock and ("windows", test) in stock, test


def test_the_count_left_by_a_refusal_is_excused_when_the_refusal_is_in_the_round():
    assert cascaded(("failed", REFUSED)) == []


@pytest.mark.parametrize("cause", [("passed", ""), ("failed", "TimeoutError: "), ("failed", REFUSED + " : and more"), None])
def test_the_count_is_red_when_the_cause_passed_failed_otherwise_or_did_not_run(cause):
    assert any("not listed" in line for line in cascaded(cause))


def test_the_count_is_red_when_the_refusal_is_of_the_other_system():
    assert any("not listed" in line for line in cascaded(("failed", REFUSED), system="windows"))


@pytest.mark.parametrize("message", ["AssertionError: 3 != 1", "AssertionError: 2 != 1 : and more", "TimeoutError: "])
def test_the_cascade_takes_its_one_message_and_no_other(message):
    assert any("not listed" in line for line in cascaded(("failed", REFUSED), message=message))


def test_a_third_test_cannot_take_the_cascade():
    other = "tests/test_browser_context.py::TestBrowserContext::test_window_open_should_use_parent_tab_context"
    assert any("not listed" in line for line in cascaded(("failed", REFUSED), test=other))
