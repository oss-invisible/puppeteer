"""The one verdict of the official suite, and which sides a round has to run.

`plan <base>` prints `sides=[...]`: the stock side runs only when the version of this package, the commit of the suite or one of the lists
differs from <base>. `judge <reports> <out> [--stock] [--base <commit>] [--release]` reads `r-<side>-<os>-<part>/part.json` and is red when:

- a test of stock.tsv did not run on this package, or a test ran that stock.tsv does not hold;
- a test does not end here as it ends on the stock client and differences.tsv does not list it, or it is listed and now does (remove the line);
- a test of a group of class `race` (a race whose cause is proven, fixed by an engine or a change not yet in use) fails with another
  message than the one of its group, or the group names none; it alone may also end as on stock, its line stays until the fix is in use;
- a group says in `fixed_by` which newer engine fixes it (`firefox-<n>`): an open group does not stop a release then, and on that engine
  or a newer one its lines are red, in every round. `fixed_by` is taken only from a race with a message and a source;
- the message of a group accepts two failures with nothing in common (`.*`);
- a group of class `firefox` (the test asks for an answer only Chromium gives) or `page-visible` (doing it would show to a page what a
  person on Firefox never shows) does not hold one case only, or does not give its message (literal text between ^ and $, only a
  number may vary), its reason and, in `source`, the proof; such a group is closed, and a release carries it;
- a group of class `retail` (a person's Firefox does the same, and the stock client sees another thing only because it starts Chromium
  with its own options) misses any of the above, does not begin `source` with the preference (`pref a.b`) or the line (`file.cpp:12`)
  of Firefox that does it, or does not name in `proof` a test of tests/ of this repository that shows it (`tests/x.py::name`);
- a group of class `design` (a choice of this package that it documents) misses the same, or its `source` is not the file and the
  sentence that promise it (`README.md: "..."`), the sentence being in that file;
- a group of class `refusal` is not one refusal of a parameter by name: its message is the whole error of `refused()` of errors.py, its
  prefix and the parameter, and its `source` is the file and the sentence that document it and name the parameter. Such a group may
  bring a new line of differences.tsv: a parameter this package cannot give as Firefox would is refused, never taken and ignored;
- a listed test of a group with a message fails with another message (groups.tsv);
- a bench stand-in of plugin_ours.py was reached: a test that needs one has to be matched by a rule of rules.py, never listed;
- with --stock, the fresh outcomes of stock are not those of stock.tsv;
- against <base>, on the same commit of the suite, stock.tsv lost a test or differences.tsv gained a line. Two lines may be new: that
  of a group of class `refusal`, and a line of linux that repeats the line windows has in <base>, of a group whose `proof` names the
  test of the core or of the wrapper that compares with the retail Firefox of Windows (`playwright:tests/x.py::name`): this package
  declares Windows on Linux too, so Linux ends as Windows does. The judge reads the form of that name, not the test;
- the version of this package differs from <base> (or --release) and a line of differences.tsv belongs to a group still open.

The engine of a round is the first number of this package, or that of the candidate `ci/engine-candidate.json` points at when it is newer.
"""
import csv
import json
import pathlib
import re
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
SYSTEMS = ("linux", "windows")
LISTS = ("SHA", "differences.tsv", "groups.tsv", "rules.py", "stock.tsv")
#: what a stand-in of plugin_ours.py raises
STAND_IN = "bench stand-in"


def table(text: str):
    lines = [line for line in text.splitlines() if line and not line.startswith("#")]
    return list(csv.DictReader(lines, delimiter="\t", quoting=csv.QUOTE_NONE))


def read_stock(text: str) -> dict:
    """{(system, test): outcome}"""
    return {(system, row["test"]): row[system] for row in table(text) for system in SYSTEMS if row[system] != "-"}


def read_differences(text: str) -> dict:
    """{(system, test): group}"""
    rows = table(text)
    out = {(row["system"], row["test"]): row["group"] for row in rows}
    if len(out) != len(rows):
        raise ValueError("differences.tsv lists a test twice for one system")
    return out


FIXED_BY = re.compile(r"firefox-(\d+)")

#: the classes of a case that stays different for good, one group for one case
FOR_GOOD = ("firefox", "page-visible", "retail", "design")
#: the `source` of class `design`: the file of this repository and the sentence of it that promises the behaviour
PROMISE = re.compile(r'([\w./-]+\.md): "(.{20,})"')
#: how the `source` of class `retail` begins: the preference of Firefox, or the line of its source
FIREFOX_SOURCE = re.compile(r"(?:pref [a-z][\w-]*(?:\.[\w-]+)+|[\w./-]+\.(?:cpp|h|js|mjs|yaml|webidl|rs):\d+)\b")
#: the `proof` of class `retail`: one test of this repository
OUR_TEST = re.compile(r"(tests/(?:[\w/]+/)?test_\w+\.py)::(test_\w+)")
#: the `proof` of a group whose line of linux repeats that of windows: the test of the core or of the wrapper that compares with the
#: retail Firefox of Windows. That the test exists and passes is for the gate of that repository.
RETAIL_TEST = re.compile(r"(?:core|playwright):tests/(?:[\w/]+/)?test_\w+\.py::test_\w+")
#: the error a refusal by name raises, as a report reads it; the prefix is the constant of errors.py
REFUSAL_ERROR = "invisible_puppeteer.errors.PyppeteerError: "
PREFIX = re.compile(r'(?m)^REFUSED = "([^"]+)"\r?$')
#: their message: literal text between ^ and $ (punctuation escaped), where only a number (\d+) may vary. No `|`, `.*`, set or group,
#: which would take another failure
ONE_FAILURE = re.compile(r"\^(?:[^\\.^$*+?{}\[\]()|]|\\[^A-Za-z0-9]|\\n|\\d\+)+\$")

# Two failure messages with nothing in common: a `message` of groups.tsv that takes both names no failure.
UNRELATED = ("zq 0", "AssertionError: kx")

#: Class `clock`, a closed list: the official test itself measures the machine's clock, with a window in time written in it that an
#: answer has to beat or not to beat, on the stock client as on this one. {test: (where the upstream suite writes the window, the
#: whole message of the failure a late clock gives)}. Such a test may pass or fail with that message; any other message is red. A row
#: is added only when the window is written in the test, at the line it names. That the waits of this package do end, with no window
#: to beat, is held by tests/test_puppeteer_e2e.py and tests/test_adapter.py.
NOT_FALSE = re.compile(r"AssertionError: \[True\] is not false")
NOT_ONE_MESSAGE = re.compile(r"AssertionError: 0 != 1")
CLOCK = {
    # polling=100: two evaluates and a sleep of 0.02 s have to end before the second turn of the wait
    "tests/test_frame.py::TestWaitForFunction::test_poll_on_interval": ("tests/test_frame.py:137", NOT_FALSE),
    # polling='raf': the evaluate and one turn of the loop have to end before the next turn of the wait
    "tests/test_frame.py::TestWaitForFunction::test_poll_on_raf": ("tests/test_frame.py:169", NOT_FALSE),
    # the wait has to end within a sleep of 0.1 s
    "tests/test_frame.py::TestWaitForSelector::test_wait_for_selector_node_mutation": (
        "tests/test_frame.py:463", re.compile(r"AssertionError: \[\] is not true")),
    # the console message has to arrive within a sleep of 0.01 s, and of 0.1 s
    "tests/test_page.py::TestConsole::test_console_event": ("tests/test_page.py:326", NOT_ONE_MESSAGE),
    "tests/test_page.py::TestConsole::test_console_window": ("tests/test_page.py:369", NOT_ONE_MESSAGE),
    # waits 100 ms and measures with `time.perf_counter`, while asyncio runs a timer up to one resolution of its clock early (15.6 ms
    # on Windows): the stock client gave 0.0997 (run 51560202890). That this package waits the whole time is held by
    # tests/test_wait_for_a_time_does_not_end_early.py.
    "tests/test_page.py::TestWaitFor::test_wait_for_timeout": (
        "tests/test_page.py:306", re.compile(r"AssertionError: 0\.(?:08[4-9]|09)\d* not greater than 0\.1")),
    # the 'error' event of the crashed tab has to arrive within 100 sleeps of 0.01 s: the stock client gave `[] is not true` on Windows
    # once in 69 runs (run 52179842105). This package has no chrome://crash and is listed for it (F204-ff-crash).
    "tests/test_browser.py::TestBrowser::test_crash": (
        "tests/test_browser.py:108", re.compile(r"AssertionError: \[\] is not true")),
}


#: A closed list of two tests that read every event of the pointer: this package moves it along a path as a person does, so a page sees
#: more `mousemove` than the straight steps the test counts, and how many changes at every run. HUMAN_PROMISE is where that is
#: promised. Each test may fail on this package's side with the one message of its list of events, never on the stock side, and with no
#: other message. In the clicks the first event that differs is one more `mousemove`, or the `mouseout` of a path that leaves a small
#: target and comes back, as a hand does, with the same name in both places the message says it. A report cuts the two lists short, so the message cannot say which events
#: follow the movements nor where the path went: that one click fires its events once and in order, and that a move ends on its
#: target, is held by HUMAN_PROOF.
HUMAN_PROMISE = 'README.md: "Every click, hover and drag follows a natural mouse path with human timing, no teleporting cursor."'
HUMAN_PROOF = "tests/test_puppeteer_e2e.py::test_a_humanized_click_and_move_fire_one_click_and_end_on_the_target"
HUMAN = {
    "tests/test_input.py::TestClick::test_click_events": re.compile(
        r"AssertionError: Lists differ: \['mou\[\d+ chars\](mousemove|mouseout)', [^\n]*? != \['mou\[\d+ chars\]mousedown', 'mouseup', "
        r"'click', 'input', 'change'\] First differing element 3: '\1' 'mousedown' First list contains \d+ additional elements\. [^\n]*"),
    "tests/test_input.py::TestClick::test_mouse_movement": re.compile(
        r"AssertionError: Lists differ: \[\[1\d\d, 1\d\d\], [^\n]*?300\]\] != \[\[120, 140\], \[140, 180\], \[160, 220\], \[180, 260\], "
        r"\[200, 300\]\] First differing element 0: \[\d+, \d+\] \[120, 140\] First list contains \d+ additional elements\. [^\n]*"),
}


#: A closed list of one test that fails only because another test, run before it in the same browser, stopped on a refusal by
#: name: {test: (that other test, its whole refusal, the whole message of this test)}. test_across_session creates an incognito
#: context and reads `browser.wsEndpoint` before closing it (tests/test_browser_context.py:125): this package drives the browser
#: over a pipe and refuses the endpoint, so the context stays open and test_default_context counts two. The message is excused on
#: this package's side only, and only when the same round has the other test of the same system failed with that refusal: when it
#: passes, or fails otherwise, "2 != 1" is red.
CASCADE = {
    "tests/test_browser_context.py::TestBrowserContext::test_default_context": (
        "tests/test_browser_context.py::TestBrowserContext::test_across_session",
        re.compile(r"invisible_puppeteer\.errors\.BrowserError: there is no websocket endpoint: the browser is driven over a pipe"),
        re.compile(r"AssertionError: 2 != 1")),
}


#: A race of ours that the next engine's core fixes, declared until then and never run again: {test: (first engine with the fix, the
#: whole message), ...)}. A goto to a port that refuses may never return: the client of firefox-77 ignores the abort when the
#: error page's own navigation has begun by the time the waiting thread wakes (core 2fe9301b fixes it; run 51579055791: 15 of 300 on
#: firefox-77, 0 of 450 on the firefox-78 candidate).
NEVER_RETURNED = re.compile(r"invisible_puppeteer\.errors\.TimeoutError: Navigation Timeout Exceeded: 30000 ms exceeded\.")
RACE_UNTIL_ENGINE = {
    "tests/test_page.py::TestGoto::test_goto_bad_resource": ((78, NEVER_RETURNED),),
    "tests/test_page.py::TestGoto::test_show_url_in_error_message": ((78, NEVER_RETURNED),),
    # The same goto of firefox-77 that never returns, on Linux (fix: core 2fe9301b): test_auth in run 51587486963, test_auth_fail and
    # test_offline_mode in run 51584629830.
    "tests/test_page.py::TestAuthenticate::test_auth": ((78, NEVER_RETURNED),),
    "tests/test_page.py::TestAuthenticateFailed::test_auth_fail": ((78, NEVER_RETURNED),),
    # A goto that fails offline raises before the error page is committed, so a reload at once reloads about:blank and answers None
    # (run 51585062854: 6 of 6 at once, 0 of 6 after a second). F375 is open: firefox-77 does the same (run 51635657966) and
    # the core of firefox-79 does not change it.
    "tests/test_page.py::TestOfflineMode::test_offline_mode": (
        (78, NEVER_RETURNED), (80, re.compile(r"AttributeError: 'NoneType' object has no attribute 'status'"))),
}


def lost_its_race(test: str, result: tuple, engine=None) -> bool:
    """`test` ended with the one failure its own clock gives (class `clock`), or, on this package's side (`engine` given), with that of
    its humanized pointer (HUMAN) or of a race of ours that the engine in use does not fix yet."""
    races = [CLOCK.get(test, (None, None))[1]]
    if engine is not None:
        races.append(HUMAN.get(test))
        races += [message for first_fixed, message in RACE_UNTIL_ENGINE.get(test, ()) if engine < first_fixed]
    return result[0] == "failed" and any(race is not None and race.fullmatch(result[1]) for race in races)


def left_behind(test: str, result: tuple, side: dict) -> bool:
    """`test` failed with its one message of CASCADE, and in `side`, this package's results of the same system, the test that
    leaves it that state failed with its refusal."""
    if test not in CASCADE:
        return False
    cause, refusal, message = CASCADE[test]
    before = side.get(cause)
    return (result[0] == "failed" and message.fullmatch(result[1]) is not None
            and before is not None and before[0] == "failed" and refusal.fullmatch(before[1]) is not None)


def engine_in_use() -> int:
    """The number of the engine of the round: the first of this package, or of the candidate this line points at."""
    engine = int(version_of((ROOT / "pyproject.toml").read_text(encoding="utf-8")).split(".")[0])
    pointer = ROOT / "ci" / "engine-candidate.json"
    if pointer.exists():
        engine = max(engine, int(FIXED_BY.match(json.loads(pointer.read_text(encoding="utf-8"))["seal_tag"]).group(1)))
    return engine


def fixing_engine(group: dict):
    """The engine that fixes the race of this group; None when the group does not say it, or says it where it cannot."""
    said = FIXED_BY.fullmatch(group.get("fixed_by") or "")
    if said and group.get("class") == "race" and group.get("message") not in (None, "", "-") and group.get("source"):
        return int(said.group(1))
    return None


def accepts_any_failure(group: dict) -> bool:
    """Read as a failure is read: an empty message, `.` or `^` take any failure where only a part has to match."""
    return group.get("message", "-") != "-" and all(re.search(group["message"], sentence) for sentence in UNRELATED)


def holds_test(proof: str) -> bool:
    """`proof` names a test function that a file of tests/ of this repository defines."""
    said = OUR_TEST.fullmatch(proof)
    if not said or not (ROOT / said.group(1)).is_file():
        return False
    source = (ROOT / said.group(1)).read_text(encoding="utf-8")
    return re.search(rf"(?m)^[ \t]*(?:async )?def {said.group(2)}\(", source) is not None


def holds_promise(source: str) -> bool:
    """`source` quotes a sentence that the file it names still says."""
    said = PROMISE.fullmatch(source)
    if not said or not (ROOT / said.group(1)).is_file():
        return False
    return said.group(2) in (ROOT / said.group(1)).read_text(encoding="utf-8")


def unrefused(name: str, group: dict) -> list:
    """What a group of class `refusal` does not give."""
    if group.get("class") != "refusal":
        return []
    prefix = PREFIX.search((ROOT / "src" / "invisible_puppeteer" / "errors.py").read_text(encoding="utf-8")).group(1)
    message = group.get("message") or ""
    literal = re.sub(r"\\(.)", r"\1", message[1:-1]) if ONE_FAILURE.fullmatch(message) and "\\d+" not in message else ""
    said = re.fullmatch(re.escape(REFUSAL_ERROR + prefix) + r"([A-Za-z]\w*(?:\.\w+)*): .+", literal)
    missing = []
    if not said:
        missing.append(f"its message is the whole error, ^{REFUSAL_ERROR}{prefix}<parameter>: what to do instead$")
    if group.get("reason") in (None, "", "-"):
        missing.append("it names no reason")
    if group.get("open") != "no":
        missing.append("it is closed, open = no")
    source = group.get("source") or ""
    if not holds_promise(source) or (said and said.group(1) not in source):
        missing.append('its source quotes where the refusal is documented, file.md: "sentence that names the parameter"')
    return [f"group {name}: class refusal: {line}" for line in missing]


def unproven(name: str, group: dict, differences: dict) -> list:
    """What a group of a class of FOR_GOOD does not give."""
    if group.get("class") not in FOR_GOOD:
        return []
    message = group.get("message") or ""
    missing = []
    if not ONE_FAILURE.fullmatch(message):
        missing.append("its message is anchored at both ends, ^...$, with literal text between them")
    if group.get("reason") in (None, "", "-"):
        missing.append("it names no reason")
    if group.get("source") in (None, "", "-"):
        missing.append("it names no proof")
    if group.get("open") != "no":
        missing.append("it is closed, open = no")
    if group["class"] == "retail" and not FIREFOX_SOURCE.match(group.get("source") or ""):
        missing.append("its source begins with the preference (pref a.b) or the line (file.cpp:12) of Firefox")
    if group["class"] == "design" and not holds_promise(group.get("source") or ""):
        missing.append('its source quotes the promise, file.md: "sentence", and the file says it')
    if group["class"] in ("retail", "design"):
        if not holds_test(group.get("proof") or ""):
            missing.append("its proof names a test of this repository, tests/x.py::name, that exists")
    cases = sorted({test for (_, test), listed in differences.items() if listed == name})
    if len(cases) > 1:
        missing.append(f"it holds one case, not {len(cases)}: " + ", ".join(cases))
    return [f"group {name}: class {group['class']}: {line}" for line in missing]


def read_reports(root) -> tuple:
    """({(side, system): {test: (outcome, message)}}, the files that are broken)"""
    results, broken = {}, []
    for folder in sorted(pathlib.Path(root).glob("r-*")):
        _, side, system, _part = folder.name.split("-")
        report = folder / "part.json"
        if not report.exists():
            broken.append(f"{folder.name}: no part.json")
            continue
        data = json.loads(report.read_text(encoding="utf-8"))
        results.setdefault((side, system), {}).update({test: tuple(value) for test, value in data["tests"].items()})
        broken += [f"{folder.name}: {name}: {why}" for name, why in sorted(data["broken"].items())]
    return results, broken


def read_inapplicable(root) -> dict:
    """{test: rule} of the tests that ran on neither side (rules.py)."""
    found = {}
    for report in sorted(pathlib.Path(root).glob("r-*/part.json")):
        found.update(json.loads(report.read_text(encoding="utf-8")).get("inapplicable", {}))
    return found


def judge(stock, differences, groups, results, broken, fresh_stock=False, release=False, engine=None) -> list:
    reds = [f"broken: {line}" for line in broken]
    reds += [f"group {name}: fixed_by names the engine that fixes a race: it takes class race, a message, a source and firefox-<n>"
             for name, group in sorted(groups.items()) if group.get("fixed_by") and fixing_engine(group) is None]
    reds += [f"group {name}: its message accepts any failure, it has to name the failure it stands for"
             for name, group in sorted(groups.items()) if accepts_any_failure(group)]
    reds += [line for name, group in sorted(groups.items()) for line in unproven(name, group, differences)]
    reds += [line for name, group in sorted(groups.items()) for line in unrefused(name, group)]
    engine = engine_in_use() if engine is None else engine
    for key, group in sorted(differences.items()):
        fixer = fixing_engine(groups[group]) if group in groups else None
        if group not in groups:
            reds.append(f"{key}: group {group} is not in groups.tsv")
        elif fixer is not None and fixer <= engine:
            reds.append(f"{key}: group {group} is fixed by firefox-{fixer} and the engine in use is firefox-{engine}: remove its line")
        elif release and groups[group]["open"] == "yes" and fixer is None:
            reds.append(f"{key}: group {group} is still open, a release cannot carry it")
        if group in groups and groups[group].get("class") == "race" and groups[group]["message"] == "-":
            reds.append(f"{key}: group {group} is a race and names no message, it would accept any failure")
        if key not in stock:
            reds.append(f"{key}: listed in differences.tsv and not in stock.tsv")
    for system in SYSTEMS:
        ours = results.get(("ours", system), {})
        for (name_system, test), expected in sorted(stock.items()):
            if name_system != system:
                continue
            if test not in ours:
                reds.append(f"{system} {test}: did not run on this package")
                continue
            outcome, message = ours[test]
            if STAND_IN in message:
                reds.append(f"{system} {test}: reached a bench stand-in, a rule of rules.py has to match it: {message}")
            group = differences.get((system, test))
            if group is None:
                excused = lost_its_race(test, ours[test], engine) or left_behind(test, ours[test], ours)
                if outcome != expected and not (expected == "passed" and excused):
                    reds.append(f"{system} {test}: {outcome}, stock {expected}, not listed: {message}")
            elif outcome == expected:
                if groups.get(group, {}).get("class") != "race":
                    reds.append(f"{system} {test}: {outcome} as stock: remove its line from differences.tsv")
            elif group in groups and groups[group]["message"] != "-" and not re.search(groups[group]["message"], message):
                reds.append(f"{system} {test}: listed as {group} and the message is not the one of the group: {message}")
        reds += [f"{system} {test}: ran and is not in stock.tsv" for test in sorted(ours) if (system, test) not in stock]
        if fresh_stock:
            fresh = results.get(("stock", system), {})
            for test in sorted({t for s, t in stock if s == system} | set(fresh)):
                was, now = stock.get((system, test)), fresh.get(test, ("missing",))[0]
                if was != now and not (was == "passed" and lost_its_race(test, fresh[test])):
                    reds.append(f"{system} {test}: stock.tsv says {was}, stock gave {now}")
    return reds


def applicable(stock, differences, inapplicable) -> tuple:
    """The two lists without the tests a rule matches: they run on neither side. The rules are those of the base (from_base.py), so a
    new rule takes its tests out from the first round after it is in, with their lines still in the lists."""
    return tuple({key: value for key, value in rows.items() if key[1] not in inapplicable} for rows in (stock, differences))


def follows_windows(key, base_differences, differences, groups) -> bool:
    """`key` is a line of linux that repeats the line windows has in <base>, of a group whose `proof` names its test against the retail
    Firefox of Windows."""
    system, test = key
    group = differences[key]
    return (system == "linux" and base_differences.get(("windows", test)) == group
            and RETAIL_TEST.fullmatch(groups.get(group, {}).get("proof") or "") is not None)


def shortened(base_stock, stock, base_differences, differences, inapplicable=(), groups=()) -> list:
    groups = dict(groups)
    refusals = {name for name, group in groups.items() if group.get("class") == "refusal" and not unrefused(name, group)}
    reds = [f"{key}: a new line of differences.tsv: the list may only shorten"
            for key in sorted(set(differences) - set(base_differences))
            if differences[key] not in refusals and not follows_windows(key, base_differences, differences, groups)]
    reds += [f"{key}: stock.tsv lost this test" for key in sorted(set(base_stock) - set(stock)) if key[1] not in inapplicable]
    return reds


def proposed(out: pathlib.Path, stock, differences, results, fresh_stock) -> None:
    """The two lists as this round would write them: what to copy when a line has to go or stock has to be read again."""
    if fresh_stock:
        stock = {(system, test): value[0] for (side, system), tests in results.items() if side == "stock" for test, value in tests.items()}
    now = {}
    for (system, test), expected in stock.items():
        value = results.get(("ours", system), {}).get(test)
        if value is not None and value[0] != expected:
            now[(system, test)] = differences.get((system, test), "F204-rest")
    out.mkdir(parents=True, exist_ok=True)
    head = (HERE / "stock.tsv").read_text(encoding="utf-8").splitlines()[0]
    names = sorted({test for _, test in stock})
    rows = [head, "test\tlinux\twindows"] + ["\t".join([t, stock.get(("linux", t), "-"), stock.get(("windows", t), "-")]) for t in names]
    (out / "stock.tsv").write_bytes(("\n".join(rows) + "\n").encode())
    rows = ["test\tsystem\tgroup"] + [f"{test}\t{system}\t{now[(system, test)]}" for system, test in sorted(now, key=lambda k: (k[1], k[0]))]
    (out / "differences.tsv").write_bytes(("\n".join(rows) + "\n").encode())


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")


def at(base: str, path: str):
    """The file at <base>, None when <base> does not hold it. A <base> that cannot be read is an error, never "no file"."""
    if git("cat-file", "-e", base + "^{commit}").returncode:
        raise SystemExit(f"the base commit {base} is not in this checkout")
    got = git("show", f"{base}:{path}")
    return got.stdout if got.returncode == 0 else None


def version_of(pyproject: str) -> str:
    return re.search(r'(?m)^version = "([^"]+)"', pyproject).group(1)


def stock_needed(base: str) -> bool:
    for name in LISTS:
        if at(base, f"official_suite/{name}") != (HERE / name).read_text(encoding="utf-8"):
            return True
    return raises_the_version(base)


def raises_the_version(base: str) -> bool:
    """A change that raises the number of the package is a release: an open group stays only if a newer engine fixes it."""
    return version_of(at(base, "pyproject.toml")) != version_of((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def main(argv) -> int:
    if argv[0] == "plan":
        print("sides=" + json.dumps(["ours", "stock"] if stock_needed(argv[1]) else ["ours"]))
        return 0
    reports, out = argv[1], pathlib.Path(argv[2])
    flags = argv[3:]
    fresh = "--stock" in flags
    release = "--release" in flags or ("--base" in flags and raises_the_version(flags[flags.index("--base") + 1]))
    stock = read_stock((HERE / "stock.tsv").read_text(encoding="utf-8"))
    differences = read_differences((HERE / "differences.tsv").read_text(encoding="utf-8"))
    groups = {row["group"]: row for row in table((HERE / "groups.tsv").read_text(encoding="utf-8"))}
    results, broken = read_reports(reports)
    inapplicable = read_inapplicable(reports)
    stock, differences = applicable(stock, differences, inapplicable)
    reds = judge(stock, differences, groups, results, broken, fresh, release)
    print(f"{len(inapplicable)} tests run on neither side, a rule of rules.py matches them:")
    for test, rule in sorted(inapplicable.items()):
        print(f"  {test}: {rule}")
    if "--base" in flags:
        base = flags[flags.index("--base") + 1]
        if at(base, "official_suite/SHA") == (HERE / "SHA").read_text(encoding="utf-8"):
            reds += shortened(read_stock(at(base, "official_suite/stock.tsv")), stock,
                              read_differences(at(base, "official_suite/differences.tsv")), differences, inapplicable, groups)
    proposed(out, stock, differences, results, fresh)
    print(f"{len(CLOCK)} tests of class clock may pass or fail with their one message")
    print(f"{len(HUMAN)} tests of the humanized pointer may fail on this package with their one message")
    print(f"{len(CASCADE)} test may fail on this package with its one message, when the refusal that causes it is in the round")
    (out / "red.txt").write_text("".join(line + "\n" for line in reds), encoding="utf-8")
    print(f"{len(stock)} tests expected, {len(differences)} listed differences, {len(reds)} red")
    print("\n".join(reds[:200]))
    return 1 if reds else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
