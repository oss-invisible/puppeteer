#!/usr/bin/env python3
"""What publish.yml installs, from a lock with hashes (ci/py-lock/release.txt). The publication installs nothing else.

A tool installed without a hash runs in the job that holds the right to upload, with whatever the index answered that day.

`write` writes ci/py-lock/release.in (the tools below and what the pinned invisible-core depends on, as the index declares it) and
    release.txt, with uv;
`install` installs the lock with --require-hashes and wheels only;
`install --core` adds the invisible_core that pyproject.toml pins, without dependencies, and `pip check` refuses a dependency the lock
    does not hold. The core is ours and is taken by its exact version.

tests/test_release_lock.py is red while the core depends on something release.in does not name: run `write` again.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IN_PATH = ROOT / "ci" / "py-lock" / "release.in"
TXT_PATH = ROOT / "ci" / "py-lock" / "release.txt"
#: The python of the jobs of publish.yml.
PYTHON_VERSION = "3.12"
#: What builds the package again, for the version gate and for the ledger.
TOOLS = ["build>=1", "hatchling>=1"]


def pinned_core(pyproject_text: str) -> str:
    pins = re.findall(r'"invisible[_-]core==([0-9]+\.[0-9]+\.[0-9]+)"', pyproject_text)
    if len(pins) != 1:
        raise SystemExit("pyproject.toml must pin invisible_core by one exact version, and it has %d pins" % len(pins))
    return pins[0]


def make_in(core_requires: list[str]) -> str:
    """release.in for a core that declares `core_requires`; the requirements of its extras are not installed."""
    wanted = set(TOOLS) | {r for r in core_requires if "extra ==" not in r}
    return "# Written by `python scripts/release_lock.py write`: do not edit.\n" + "".join("%s\n" % r for r in sorted(wanted))


def write(uv: str) -> None:
    version = pinned_core((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    with urllib.request.urlopen("https://pypi.org/pypi/invisible-core/%s/json" % version, timeout=60) as answer:
        requires = json.load(answer)["info"]["requires_dist"] or []
    in_text = make_in(requires)
    IN_PATH.parent.mkdir(parents=True, exist_ok=True)
    IN_PATH.write_text(in_text, encoding="utf-8", newline="\n")
    resolver = "uv pip compile --universal --generate-hashes --no-build --python-version %s" % PYTHON_VERSION
    compiled = subprocess.run([uv] + resolver.split()[1:] + ["--no-header", IN_PATH.relative_to(ROOT).as_posix()],
                              cwd=ROOT, check=True, stdout=subprocess.PIPE, encoding="utf-8").stdout
    head = ("# Written by `python scripts/release_lock.py write`: do not edit.\n"
            "# input: ci/py-lock/release.in sha256 %s\n"
            "# resolver: %s\n" % (hashlib.sha256(in_text.encode()).hexdigest(), resolver))
    TXT_PATH.write_text(head + compiled.replace("\r\n", "\n"), encoding="utf-8", newline="\n")


def commands(pyproject_text: str, core: bool) -> list[list[str]]:
    pip = [sys.executable, "-m", "pip"]
    out = [pip + ["install", "--require-hashes", "--only-binary=:all:", "-r", str(TXT_PATH)]]
    if core:
        out.append(pip + ["install", "--no-deps", "--only-binary=:all:", "invisible_core==%s" % pinned_core(pyproject_text)])
        out.append(pip + ["check"])
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("install").add_argument("--core", action="store_true")
    sub.add_parser("write").add_argument("--uv", default="uv")
    args = parser.parse_args(argv)
    if args.cmd == "write":
        write(args.uv)
        return 0
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    for command in commands(pyproject, args.core):
        subprocess.run(command, check=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
