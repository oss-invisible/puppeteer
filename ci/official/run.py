"""Run one part of an upstream suite, one pytest process per test file.

    python run.py --suite DIR --part K --parts N --results DIR -- <pytest args>

A test that stays silent for IDLE seconds is recorded as "hang" and the tests
of its file that never started are run in a new process. Nothing that ran is
run again.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
IDLE = 300
PART_DEADLINE = 40 * 60


def part_of(name, parts):
    """A fixed function of the file name: which part, from 1, runs it."""
    return int(hashlib.sha256(name.encode()).hexdigest(), 16) % parts + 1


def test_files(suite, config):
    root = Path(suite, config["rootdir"])
    found = []
    for path in sorted(root.joinpath(config["tests"]).rglob("*.py")):
        relative = path.relative_to(root).as_posix()
        if any("/%s/" % skipped in relative for skipped in config.get("other_browsers", [])):
            continue
        if path.name.startswith("test_") or path.name.endswith(("_test.py", "_tests.py")):
            found.append(relative)
    return found


def records(path):
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass  # a line cut by the kill
    return out


def remaining(seen):
    """(collected, finished, in flight) out of the records of a file."""
    collected, finished, started = None, set(), []
    for record in seen:
        if "collected" in record and collected is None:
            collected = record["collected"]
        elif "start" in record:
            started.append(record["start"])
        elif "test" in record:
            finished.add(record["test"])
    in_flight = [name for name in started if name not in finished]
    return collected, finished, in_flight


def kill_tree(process):
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True)
    else:
        import signal
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def args_for(name, config):
    """What the suite's own build passes to the files under a directory."""
    return [a for prefix, extra in config.get("args_for", {}).items()
            if name.startswith(prefix) for a in extra]


def run_file(name, root, results, pytest_args, deadline):
    stem = name.replace("/", "__")[:-3]
    out = results / (stem + ".jsonl")
    only = results / (stem + ".only.json")
    attempt = 0
    while True:
        attempt += 1
        env = dict(os.environ, OFFICIAL_OUT=str(out))
        if attempt > 1:
            env["OFFICIAL_ONLY"] = str(only)
        log = results / ("%s.%d.log" % (stem, attempt))
        with open(log, "wb") as handle:
            process = subprocess.Popen(
                [sys.executable, "-m", "pytest", name, "-p", "official_plugin", "--tb=short",
                 "-o", "junit_family=xunit1", "--junitxml", str(results / ("%s.%d.xml" % (stem, attempt)))]
                + pytest_args,
                cwd=root, env=env, stdout=handle, stderr=subprocess.STDOUT,
                start_new_session=os.name != "nt")
            hung, last, size = False, time.monotonic(), -1
            while process.poll() is None:
                time.sleep(1)
                now = out.stat().st_size if out.exists() else 0
                if now != size:
                    size, last = now, time.monotonic()
                if time.monotonic() - last > IDLE or time.monotonic() > deadline:
                    hung = True
                    kill_tree(process)
                    break
        collected, finished, in_flight = remaining(records(out))
        for test in in_flight:
            with open(out, "a", encoding="utf-8") as handle:
                handle.write(json.dumps({"test": test, "outcome": "hang" if hung else "crash",
                                         "message": "no result after %d s" % IDLE if hung
                                         else "the test process died"}) + "\n")
        _, finished, _ = remaining(records(out))
        left = [test for test in (collected or []) if test not in finished]
        if not left or not (hung or in_flight) or time.monotonic() > deadline:
            seen = records(out)
            if collected is None and not any("collect_error" in r for r in seen):
                tail = log.read_bytes()[-1500:].decode("utf-8", "replace")
                with open(out, "a", encoding="utf-8") as handle:
                    handle.write(json.dumps({"collect_error": name,
                                             "message": " ".join(tail.split())[-400:]}) + "\n")
            return
        only.write_text(json.dumps(left), encoding="utf-8")


def main():
    argv = sys.argv[1:]
    cut = argv.index("--") if "--" in argv else len(argv)
    parser = argparse.ArgumentParser()
    parser.add_argument("--suite", required=True)
    parser.add_argument("--part", type=int, required=True)
    parser.add_argument("--parts", type=int, required=True)
    parser.add_argument("--results", type=Path, required=True)
    args = parser.parse_args(argv[:cut])
    config = json.loads((HERE / "suite.json").read_text(encoding="utf-8"))
    args.results.mkdir(parents=True, exist_ok=True)
    os.environ["OFFICIAL_UPSTREAM"] = config["upstream"]
    paths = [str(HERE)]
    # A test that starts a script with sys.executable gets our package there too.
    if os.environ.get("OFFICIAL_SIDE") in ("ours", "probe") and (HERE / "shim" / config["upstream"]).is_dir():
        paths.insert(0, str(HERE / "shim"))
    os.environ["PYTHONPATH"] = os.pathsep.join(paths)
    root = Path(args.suite, config["rootdir"]).resolve()
    names = [n for n in test_files(args.suite, config) if part_of(n, args.parts) == args.part]
    deadline = time.monotonic() + PART_DEADLINE
    (args.results / "files.json").write_text(json.dumps(names), encoding="utf-8")
    for name in names:
        started = time.monotonic()
        if started > deadline:
            print("deadline: not run", name, flush=True)
            continue
        run_file(name, root, args.results.resolve(), argv[cut + 1:] + args_for(name, config), deadline)
        print("%5.0f s  %s" % (time.monotonic() - started, name), flush=True)


if __name__ == "__main__":
    main()
