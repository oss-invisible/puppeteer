"""publish.yml installs through scripts/release_lock.py alone: every file by its sha256, the core by its exact version.

A tool installed without a hash runs in the job that holds the right to upload, with whatever the index answered that day.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
import sys
from importlib import metadata
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

PUBLISH = ROOT / ".github" / "workflows" / "publish.yml"
TESTS = ROOT / ".github" / "workflows" / "tests.yml"
INSTALL = "python scripts/release_lock.py install --core"
_INSTALLER = re.compile(r"(?<![\w-])(?:pip3?|-mpip|uv|uvx|pipx)(?![\w-])")


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def installers(workflow: str) -> list[str]:
    """The lines of a workflow that call a Python installer themselves, comments aside."""
    lines = (line.strip() for line in workflow.split("\n"))
    return [line for line in lines if not line.startswith("#") and _INSTALLER.search(line.split(" #")[0])]


def test_the_publication_installs_only_through_the_lock():
    text = _text(PUBLISH)
    assert installers(text) == []
    # the gate, which builds the package again to judge it, and the upload, which builds it again to record it
    assert text.count(INSTALL) == 2


@pytest.mark.parametrize("line", [
    "pip install twine",
    "python -m pip install --upgrade pip",
    "python -mpip install build",
    "uvx twine check dist/*",
    "pipx run build",
    "uv pip install hatchling",
])
def test_an_install_outside_the_lock_is_seen(line):
    assert installers("      - run: |\n          %s\n" % line) == [line]


def test_a_comment_and_the_upload_action_install_nothing():
    assert installers("      # pip reads the simple index\n      - uses: pypa/gh-action-pypi-publish@0 # v1\n") == []


def _core_requires() -> list[str]:
    return [r for r in metadata.requires("invisible_core") if "extra ==" not in r]


def test_the_lock_holds_what_the_pinned_core_depends_on():
    """The core is installed without its dependencies, so a new one has to be in the lock: run `release_lock.py write`."""
    import release_lock

    assert release_lock.make_in(_core_requires()) == _text(release_lock.IN_PATH)
    assert release_lock.make_in(_core_requires() + ["something-new>=1"]) != _text(release_lock.IN_PATH)


def _entries(lock: str) -> dict[str, str]:
    """name to the whole entry, hashes included."""
    out: dict[str, str] = {}
    name = None
    for line in lock.split("\n"):
        match = re.match(r"([A-Za-z0-9_.-]+)==", line)
        if match:
            name = match.group(1).lower().replace("_", "-")
            out[name] = out.get(name, "") + line + "\n"
        elif name and line.startswith("    "):
            out[name] += line + "\n"
    return out


def test_every_entry_of_the_lock_has_its_hash_and_the_lock_is_of_its_input():
    import release_lock

    lock, wanted = _text(release_lock.TXT_PATH), _text(release_lock.IN_PATH)
    assert "# input: ci/py-lock/release.in sha256 %s\n" % hashlib.sha256(wanted.encode()).hexdigest() in lock
    entries = _entries(lock)
    assert [name for name, entry in entries.items() if "--hash=sha256:" not in entry] == []
    named = {re.match(r"[A-Za-z0-9_.-]+", line).group(0).lower().replace("_", "-")
             for line in wanted.split("\n") if line and not line.startswith("#")}
    assert named - set(entries) == set()


def test_the_install_takes_files_by_hash_and_the_core_by_its_version():
    import release_lock

    pip = [sys.executable, "-m", "pip"]
    pyproject = 'dependencies = [\n    "invisible_core==79.93.0",\n]\n'
    tools = pip + ["install", "--require-hashes", "--only-binary=:all:", "-r", str(release_lock.TXT_PATH)]
    assert release_lock.commands(pyproject, core=False) == [tools]
    assert release_lock.commands(pyproject, core=True) == [
        tools,
        pip + ["install", "--no-deps", "--only-binary=:all:", "invisible_core==79.93.0"],
        pip + ["check"],
    ]


def test_an_install_that_fails_stops_the_publication(monkeypatch):
    import release_lock

    ran = []

    def fail(command, check):
        ran.append(command)
        if check:
            raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(release_lock.subprocess, "run", fail)
    with pytest.raises(subprocess.CalledProcessError):
        release_lock.main(["install", "--core"])
    assert len(ran) == 1


def test_a_round_installs_the_lock_before_the_day_of_a_publication_needs_it():
    build = _text(TESTS).split("\n  build:\n", 1)[1].split("\n  user-install:\n", 1)[0]
    step = build.split("- name: the tools of the publication install from their lock\n", 1)[1].split("\n      - ", 1)[0]
    assert "if: needs.core-on-index.outputs.available == 'true' && hashFiles('ci/engine-candidate.json') == ''" in step
    assert '"$RUNNER_TEMP/release/bin/python" scripts/release_lock.py install --core' in step
    assert '"$RUNNER_TEMP/release/bin/python" -m invisible_core.release show' in step
    assert "    needs: [core-on-index, short]\n" in build
