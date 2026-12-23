"""`-p plugin_log`: one line per test in OFFICIAL_LOG as it starts and as it ends, and no test that OFFICIAL_SKIP or
OFFICIAL_INAPPLICABLE names.

A junit report is written only when the session ends, so a process killed in a test (pytest-timeout does it on Windows) loses every test
of the file. The log keeps what ran, and run.py starts the file again for the tests that did not run.
"""
import json
import os

RANK = {"passed": 0, "skipped": 1, "failed": 2, "error": 3}
_seen = {}


def _write(record):
    with open(os.environ["OFFICIAL_LOG"], "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\n")


def pytest_collection_modifyitems(session, config, items):
    done, skip = set(), os.environ.get("OFFICIAL_SKIP")
    if skip and os.path.exists(skip):
        with open(skip, encoding="utf-8") as handle:
            done = set(json.load(handle))
    inapplicable = set(json.loads(os.environ.get("OFFICIAL_INAPPLICABLE", "[]")))
    dropped = [item for item in items
               if item.nodeid in done or ".".join(item.nodeid.split("[")[0].split("::")[1:]) in inapplicable]
    if dropped:
        config.hook.pytest_deselected(items=dropped)
        items[:] = [item for item in items if item not in dropped]


def pytest_collectreport(report):
    if report.failed:
        lines = [line.strip() for line in str(report.longrepr).splitlines() if line.strip()]
        errors = [line for line in lines if line.startswith("E ")]
        _write({"collect_error": report.nodeid, "message": " ".join(" ".join(errors or lines[-3:]).split())[:300]})


def pytest_runtest_logstart(nodeid, location):
    _write({"start": nodeid})


def _message(report):
    crash = getattr(report.longrepr, "reprcrash", None)
    if crash is not None:
        return crash.message
    if isinstance(report.longrepr, tuple):
        return report.longrepr[2]
    return str(report.longrepr or "")


def pytest_runtest_logreport(report):
    outcome = "failed" if report.failed and report.when == "call" else "error" if report.failed else "skipped" if report.skipped else "passed"
    old = _seen.get(report.nodeid)
    if old is None or RANK[outcome] > RANK[old[0]]:
        message = "" if outcome == "passed" else " ".join(_message(report).split())[:300]
        # a teardown that fails after the call failed says what followed, not why the test differs
        if old and old[0] == "failed":
            message = old[1]
        _seen[report.nodeid] = (outcome, message)


def pytest_runtest_logfinish(nodeid, location):
    outcome, message = _seen.pop(nodeid, ("error", "no report"))
    _write({"end": nodeid, "outcome": outcome, "message": message})


def pytest_sessionfinish(session):
    _write({"done": True})
