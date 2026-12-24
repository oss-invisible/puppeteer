"""Runs one part of the upstream suite on one side, one pytest process per file.

    python run.py --side S --part K --parts N --suite DIR --out DIR

When the process ends before its session does (a test that runs past TEST_LIMIT_S takes it down, or FILE_LIMIT_S), the test that was
running is recorded as failed and the file is started again for the tests that have not run. No test runs twice. A file that cannot be
imported gives every test stock.tsv holds for it the outcome `error`.
"""
import argparse
import importlib.metadata
import json
import os
import pathlib
import re
import subprocess
import sys

import judge
import rules

HERE = pathlib.Path(__file__).resolve().parent
# one file that takes longer than the rest of its part, and would keep its job past ten minutes
HALVED = ("tests/test_page.py",)
TEST_LIMIT_S = 60
FILE_LIMIT_S = 900
STOCK_VERSION = "1.0.2"
TESTS = "tests"


def test_files(suite: pathlib.Path):
    """The test files of the suite, as paths from its root. A file of HALVED is two units, `file#0` and `file#1`."""
    names = sorted(path.relative_to(suite).as_posix() for path in (suite / TESTS).rglob("test_*.py"))
    return [unit for name in names for unit in ([name + "#0", name + "#1"] if name in HALVED else [name])]


def targets(unit: str, source: str) -> list:
    """What pytest is given for a unit: the file, or every other class of a halved file, from the first or the second."""
    name, _, half = unit.partition("#")
    if not half:
        return [name]
    return [name + "::" + found for found in re.findall(r"^class (\w+)", source, re.M)[int(half)::2]]


def durations() -> dict:
    """Seconds of each file as last measured. It only balances the parts: no verdict reads it."""
    lines = (HERE / "durations.tsv").read_text(encoding="utf-8").splitlines()
    return {name: int(seconds) for name, seconds in (line.split("\t") for line in lines)}


def split(names, parts: int, seconds: dict):
    """The files of each part: longest first, each to the lightest part. The same list in every job."""
    usual = sum(seconds.values()) // max(len(seconds), 1)
    out, load = [[] for _ in range(parts)], [0] * parts
    for name in sorted(names, key=lambda n: (-seconds.get(n, usual), n)):
        lightest = load.index(min(load))
        out[lightest].append(name)
        load[lightest] += seconds.get(name, usual)
    return out


def plugins(side: str) -> list:
    """What pytest loads on a side. The port of the bench (plugin_port) is the same on both."""
    names = ["plugin_log", "plugin_port"] + (["plugin_ours"] if side == "ours" else [])
    return [argument for name in names for argument in ("-p", name)]


def without_tokens(environ) -> dict:
    return {k: v for k, v in environ.items() if k.upper() not in ("GITHUB_TOKEN", "GH_TOKEN")}


def tests_of(name: str, expected) -> list:
    """The tests stock.tsv holds for a file."""
    return [test for test in expected if test.startswith(name + "::")]


def read_log(path: pathlib.Path):
    records = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                records.append(json.loads(line))
            except ValueError:
                pass  # the line a killed process was writing
    return records


def run_file(name, command, suite, env, out: pathlib.Path, expected=()):
    """(`{test: (outcome, message)}` of the file, None or why the file is broken)."""
    path, _, half = name.partition("#")
    log = out / (path.replace("/", "__")[:-3] + half + ".jsonl")
    skip = log.with_suffix(".skip")
    env = dict(env, OFFICIAL_LOG=str(log), OFFICIAL_SKIP=str(skip))
    results, ran = {}, []
    while True:
        log.unlink(missing_ok=True)
        try:
            code = subprocess.run(command, cwd=suite, env=env, timeout=FILE_LIMIT_S).returncode
        except subprocess.TimeoutExpired:
            code = "limit"
        records = read_log(log)
        running, new = None, 0
        for record in records:
            if "start" in record:
                running = record["start"]
            elif "end" in record:
                results[record["end"]] = (record["outcome"], record["message"])
                ran.append(record["end"])
                running, new = None, new + 1
        errors = [r for r in records if "collect_error" in r]
        if errors:
            why = "collection failed: " + " ".join(errors[0]["message"].split())
            tests = tests_of(path, expected)
            results.update({test: ("error", why) for test in tests})
            return results, None if tests else why
        if any("done" in r for r in records):
            return results, None if code in (0, 1, 5) else f"exit {code}"
        if running is not None:
            results[running] = ("failed", f"the process ended during this test (exit {code})")
            ran.append(running)
            new += 1
        if not new:
            return results, f"the process ended with no test run (exit {code})"
        skip.write_text(json.dumps(ran), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--side", choices=("stock", "ours"), required=True)
    parser.add_argument("--part", type=int, required=True)
    parser.add_argument("--parts", type=int, required=True)
    parser.add_argument("--suite", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    suite = pathlib.Path(args.suite).resolve()
    out = pathlib.Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    paths, extra = [str(HERE)], plugins(args.side)
    if args.side == "ours":
        # A test that starts a script with sys.executable gets this package there too.
        paths.insert(0, str(HERE / "shim"))
    elif importlib.metadata.version("pyppeteer") != STOCK_VERSION:
        print(f"the stock side needs pyppeteer {STOCK_VERSION}, found " + importlib.metadata.version("pyppeteer"))
        return 1
    # The downloaded tests get no token of the job: it is there for the engine download, which the round did before.
    env = dict(without_tokens(os.environ), PYTHONUNBUFFERED="1", PYTHONPATH=os.pathsep.join(paths))
    names = split(test_files(suite), args.parts, durations())[args.part]
    if not names:
        print("no test file in this part: the suite was not checked out")
        return 1
    system = "windows" if os.name == "nt" else "linux"
    stock = judge.read_stock((HERE / "stock.tsv").read_text(encoding="utf-8"))
    expected = [test for where, test in stock if where == system]
    tests, broken, inapplicable = {}, {}, {}
    for name in names:
        path = name.partition("#")[0]
        source = (suite / path).read_text(encoding="utf-8")
        named = rules.inapplicable(source)
        for test, rule in named.items():
            inapplicable[path + "::" + test.replace(".", "::")] = rule
        # tox.ini of the suite asks for xdist: one process per file here.
        command = [sys.executable, "-m", "pytest", *targets(name, source), "-o", "addopts=", "--timeout", str(TEST_LIMIT_S),
                   "--timeout-method", "thread", *extra]
        print("::group::" + name, flush=True)
        results, why = run_file(name, command, suite, dict(env, OFFICIAL_INAPPLICABLE=json.dumps(list(named))), out, expected)
        print("::endgroup::", flush=True)
        tests.update(results)
        if why:
            broken[name] = why
            print(f"{name}: {why}", flush=True)
    (out / "part.json").write_text(json.dumps({"tests": tests, "broken": broken, "inapplicable": inapplicable}), encoding="utf-8")
    # Red tests are not red here: the verdict is judge.py's, over every part.
    return 1 if broken else 0


if __name__ == "__main__":
    sys.exit(main())
