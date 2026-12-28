#!/usr/bin/env python3
"""What publish.yml installs, from a lock with hashes (ci/py-lock/release.txt). The publication installs nothing else.

A tool installed without a hash runs in the job that holds the right to upload, with whatever the index answered that day.

`write` writes ci/py-lock/release.in (the tools below and what the pinned invisible-core depends on, as the index declares it),
    release.txt with uv, and core.txt (the pinned invisible-core with the sha256 of its wheels, as the index gives them);
`install` installs release.txt with --require-hashes and wheels only;
`install --core` adds the invisible_core of core.txt, by hash and without dependencies, and `pip check` refuses a dependency the
    lock does not hold. It refuses a core.txt of another version than the one pyproject.toml pins.

core.txt is apart because scripts/core_follow.py moves the pin by itself and writes the new hashes with it.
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
CORE_PATH = ROOT / "ci" / "py-lock" / "core.txt"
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


def core_lock(version: str, files: list[dict]) -> str:
    """core.txt for invisible-core `version`, from the files the index lists for it: the wheels that are not yanked."""
    digests = sorted(f["digests"]["sha256"] for f in files if f["filename"].endswith(".whl") and not f.get("yanked"))
    if not digests:
        raise ValueError("the index has no wheel of invisible-core %s" % version)
    return ("# Written by `python scripts/release_lock.py write` and by scripts/core_follow.py: do not edit.\n"
            "invisible-core==%s%s\n" % (version, "".join(" \\\n    --hash=sha256:%s" % digest for digest in digests)))


def locked_core(lock_text: str) -> str:
    found = re.findall(r"(?m)^invisible-core==([0-9]+\.[0-9]+\.[0-9]+)", lock_text)
    if len(found) != 1:
        raise SystemExit("core.txt must name one invisible-core, and it names %d" % len(found))
    return found[0]


def write(uv: str) -> None:
    version = pinned_core((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    with urllib.request.urlopen("https://pypi.org/pypi/invisible-core/%s/json" % version, timeout=60) as answer:
        release = json.load(answer)
    in_text = make_in(release["info"]["requires_dist"] or [])
    IN_PATH.parent.mkdir(parents=True, exist_ok=True)
    CORE_PATH.write_text(core_lock(version, release["urls"]), encoding="utf-8", newline="\n")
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
        pinned, locked = pinned_core(pyproject_text), locked_core(CORE_PATH.read_text(encoding="utf-8"))
        if locked != pinned:
            raise SystemExit("pyproject.toml pins invisible_core %s and core.txt locks %s: run `python scripts/release_lock.py"
                             " write`" % (pinned, locked))
        out.append(pip + ["install", "--require-hashes", "--only-binary=:all:", "--no-deps", "-r", str(CORE_PATH)])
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
