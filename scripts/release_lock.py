#!/usr/bin/env python3
"""What publish.yml installs, from a lock with hashes (ci/py-lock/release.txt), and what builds the files in a round
(ci/py-lock/build.txt). The publication installs nothing else.

A tool installed without a hash runs in the job that holds the right to upload, with whatever the index answered that day,
and a tool that job does not use is one more thing that runs there.

`write` writes ci/py-lock/release.in (what builds the package and what the pinned invisible-core depends on, as the index
    declares it), build.in (what builds the package and what checks the built files), core.txt (the pinned invisible-core with
    the sha256 of its wheels, as the index gives them) and, with uv, release.txt and build.txt. The two are resolved again
    only when release.in or build.in changes, together, so a core that moves leaves them as they are; delete one to take
    newer tools.
`install` installs release.txt with --require-hashes and wheels only: what `record` uses, for the publication;
`install --build` installs build.txt the same way: for the job that builds the files;
`install --core` adds to release.txt the invisible_core of core.txt, by hash and without dependencies, and `pip check` refuses a
    dependency the lock does not hold. It refuses a core.txt of another version than the one pyproject.toml pins.
    On a tree of a line (ci/engine-candidate.json) core.txt is not read: the pin is a core that core.txt could not name, so the
    hash is that of the wheel of the run of oss-invisible/core that the pointer names. That wheel has to carry the attestation
    of the pointer's core_commit, and the index has to serve it. It needs `gh` with a token.
    `--before-the-index`, for the round of a line only, installs the file of that wheel and so also takes a version the
    index does not list yet: there the core of the same release is published after the round.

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
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IN_PATH = ROOT / "ci" / "py-lock" / "release.in"
TXT_PATH = ROOT / "ci" / "py-lock" / "release.txt"
CORE_PATH = ROOT / "ci" / "py-lock" / "core.txt"
BUILD_IN_PATH = ROOT / "ci" / "py-lock" / "build.in"
BUILD_TXT_PATH = ROOT / "ci" / "py-lock" / "build.txt"
#: The pointer of an engine line, and the repository of the run it names as `core_run`.
POINTER_PATH = ROOT / "ci" / "engine-candidate.json"
CORE_REPO = "oss-invisible/core"
#: The workflow that attests the wheel of the core.
CORE_SIGNER = CORE_REPO + "/.github/workflows/ci.yml"
#: The python of the jobs of publish.yml.
PYTHON_VERSION = "3.12"
#: What builds the package, in the round and in the publication.
TOOLS = ["build>=1", "hatchling>=1"]
#: What checks the built files, in the round only: the publication does not use it.
CHECKS = ["twine>=6"]


def pinned_core(pyproject_text: str) -> str:
    pins = re.findall(r'"invisible[_-]core==([0-9]+\.[0-9]+\.[0-9]+)"', pyproject_text)
    if len(pins) != 1:
        raise SystemExit("pyproject.toml must pin invisible_core by one exact version, and it has %d pins" % len(pins))
    return pins[0]


def _input(wanted: set[str]) -> str:
    return "# Written by `python scripts/release_lock.py write`: do not edit.\n" + "".join("%s\n" % r for r in sorted(wanted))


def make_in(core_requires: list[str]) -> str:
    """release.in for a core that declares `core_requires`; the requirements of its extras are not installed."""
    return _input(set(TOOLS) | {r for r in core_requires if "extra ==" not in r})


def build_in() -> str:
    return _input(set(TOOLS) | set(CHECKS))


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


def index_release(version: str) -> dict:
    with urllib.request.urlopen("https://pypi.org/pypi/invisible-core/%s/json" % version, timeout=60) as answer:
        return json.load(answer)


def gh(*args: str) -> None:
    subprocess.run(["gh", *args], check=True)


def wheel_of_the_run(run: str, commit: str, version: str, directory: Path, before_the_index: bool = False) -> str:
    """The sha256 of the wheel of invisible_core `version` that run `run` of the core built, downloaded in `directory`.
    A wheel of another version, without the attestation of `commit`, or that the index does not serve with those bytes, is
    refused. `before_the_index` takes a version the index does not list at all: a round of a line runs before its core is
    published, a publication never does."""
    # an empty or a symbolic value would not hold the attestation to any commit
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise SystemExit("ci/engine-candidate.json names no core_commit of 40 hex digits to hold the attestation to")
    gh("run", "download", run, "-R", CORE_REPO, "-n", "package-dist", "-D", str(directory))
    wheels = sorted(directory.glob("*.whl"))
    if len(wheels) != 1:
        raise SystemExit("run %s of %s does not hold one wheel" % (run, CORE_REPO))
    built = wheels[0].name.split("-")[1]
    if built != version:
        raise SystemExit("pyproject.toml pins invisible_core %s and run %s of %s, which the pointer names, built %s"
                         % (version, run, CORE_REPO, built))
    # A run holds what was uploaded to it: the attestation says which commit of the core built these bytes.
    gh("attestation", "verify", str(wheels[0]), "--repo", CORE_REPO, "--source-digest", commit,
       "--signer-workflow", CORE_SIGNER)
    digest = hashlib.sha256(wheels[0].read_bytes()).hexdigest()
    try:
        files = index_release(version)["urls"]
    except urllib.error.HTTPError as exc:
        if exc.code != 404 or not before_the_index:
            raise
        print("the index does not list invisible_core %s yet: the wheel is that of run %s of %s" % (version, run, CORE_REPO))
        return digest
    if digest not in {f["digests"]["sha256"] for f in files if not f.get("yanked")}:
        raise SystemExit("the index does not serve the %s that run %s of %s built: the line did not run on what would be"
                         " installed" % (wheels[0].name, run, CORE_REPO))
    return digest


def core_of_the_line(pinned: str, directory: Path, before_the_index: bool = False) -> Path:
    """The requirements file of the core of a tree of a line, written in `directory`: one hash, that of the wheel the run
    of the pointer built (`wheel_of_the_run`). Before the index, the requirement is that file: `==` asks the index, which
    may not list the version, and where it does the bytes are the ones `wheel_of_the_run` compared."""
    pointer = json.loads(POINTER_PATH.read_text(encoding="utf-8"))
    digest = wheel_of_the_run(str(pointer["core_run"]), str(pointer.get("core_commit", "")), pinned, directory,
                              before_the_index)
    requirement = "invisible-core==%s" % pinned
    if before_the_index:
        requirement = "invisible-core @ %s" % next(directory.glob("*.whl")).resolve().as_uri()
    path = directory / "core.txt"
    path.write_text("%s \\\n    --hash=sha256:%s\n" % (requirement, digest), encoding="utf-8", newline="\n")
    return path


def write(uv: str) -> None:
    version = pinned_core((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    release = index_release(version)
    IN_PATH.parent.mkdir(parents=True, exist_ok=True)
    CORE_PATH.write_text(core_lock(version, release["urls"]), encoding="utf-8", newline="\n")
    resolver = "uv pip compile --universal --generate-hashes --no-build --python-version %s" % PYTHON_VERSION
    locks = []
    for in_path, txt_path, in_text in ((IN_PATH, TXT_PATH, make_in(release["info"]["requires_dist"] or [])),
                                       (BUILD_IN_PATH, BUILD_TXT_PATH, build_in())):
        in_path.write_text(in_text, encoding="utf-8", newline="\n")
        name = in_path.relative_to(ROOT).as_posix()
        head = ("# Written by `python scripts/release_lock.py write`: do not edit.\n"
                "# input: %s sha256 %s\n"
                "# resolver: %s\n" % (name, hashlib.sha256(in_text.encode()).hexdigest(), resolver))
        locks.append((name, txt_path, head))
    if all(path.exists() and path.read_text(encoding="utf-8").startswith(head) for _, path, head in locks):
        return
    for name, txt_path, head in locks:
        compiled = subprocess.run([uv] + resolver.split()[1:] + ["--no-header", name],
                                  cwd=ROOT, check=True, stdout=subprocess.PIPE, encoding="utf-8").stdout
        txt_path.write_text(head + compiled.replace("\r\n", "\n"), encoding="utf-8", newline="\n")


def commands(pyproject_text: str, core: bool, directory: Path | None = None, build: bool = False,
             before_the_index: bool = False) -> list[list[str]]:
    pip = [sys.executable, "-m", "pip"]
    lock = BUILD_TXT_PATH if build else TXT_PATH
    out = [pip + ["install", "--require-hashes", "--only-binary=:all:", "-r", str(lock)]]
    if core:
        pinned = pinned_core(pyproject_text)
        if POINTER_PATH.exists():
            requirement = core_of_the_line(pinned, directory, before_the_index)
        else:
            requirement, locked = CORE_PATH, locked_core(CORE_PATH.read_text(encoding="utf-8"))
            if locked != pinned:
                raise SystemExit("pyproject.toml pins invisible_core %s and core.txt locks %s: run `python"
                                 " scripts/release_lock.py write`" % (pinned, locked))
        out.append(pip + ["install", "--require-hashes", "--only-binary=:all:", "--no-deps", "-r", str(requirement)])
        out.append(pip + ["check"])
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    install = sub.add_parser("install")
    what = install.add_mutually_exclusive_group()
    what.add_argument("--core", action="store_true")
    what.add_argument("--build", action="store_true")
    install.add_argument("--before-the-index", action="store_true")
    sub.add_parser("write").add_argument("--uv", default="uv")
    args = parser.parse_args(argv)
    if args.cmd == "write":
        write(args.uv)
        return 0
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory() as directory:  # outside the tree, which stays the one that was proved
        for command in commands(pyproject, args.core, Path(directory), args.build, args.before_the_index):
            subprocess.run(command, check=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
