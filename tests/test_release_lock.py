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
# What fetches from an index: pip and its kin however they are spelled, npm and npx, `python -m build` outside an
# environment made from the lock (isolation installs the backend that day), and a download piped into an interpreter.
_INSTALLER = re.compile(
    r"(?:(?<![\w-])(?:-[A-Za-z]*m|get-)?|(?<=:-))(?:pip[\d.]*|pipx|uvx|uv)(?![\w-])"
    r"|(?<![\w-])(?:npx|npm (?:i|ci|install))(?![\w-])"
    r"|(?<![\w-])(?:pyproject-build|-[A-Za-z]*m ?build(?![^|;&\n]*--no-isolation))(?![\w-])"
    r"|(?<![\w-])(?:curl|wget)(?![\w-])[^\n]*\|\s*(?:sudo )?(?:[a-z]*sh|python[\d.]*)(?![\w-])", re.I)


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def installers(workflow: str) -> list[str]:
    """The lines of a workflow that call a Python installer themselves, comments aside."""
    lines = (line.strip() for line in workflow.replace("\\\n", " ").split("\n"))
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
    "python -mpipx run build",
    "python -Impip install ruff",
    "python get-pip.py ruff",
    "curl https://bootstrap.pypa.io/get-pip.py | python",
    "${PIP:-pip} install ruff",
    "PIP install ruff",
    "pip3.12 install ruff",
    "python -m build",
    "python -Im build --wheel",
    "pyproject-build",
    "npx -y prettier --check .",
    "curl -LsSf https://example.org/i.sh | sh",
    "wget -qO- https://example.org/i.sh | sudo bash",
])
def test_an_install_outside_the_lock_is_seen(line):
    assert installers("      - run: |\n          %s\n" % line) == [line]


@pytest.mark.parametrize("line", [
    "python -m build --no-isolation",
    "curl -fsS https://pypi.org/pypi/invisible-core/json > index.json",
    "python scripts/release_lock.py install --core",
])
def test_what_runs_from_the_lock_or_only_reads_is_not_an_install(line):
    assert installers("      - run: |\n          %s\n" % line) == []


def test_a_command_broken_over_two_lines_is_read_whole():
    assert installers("      - run: |\n          curl https://example.org/i.sh \\\n            | sh\n")


def jobs(workflow: str) -> dict[str, str]:
    """name to the text of every job of a workflow."""
    parts = re.split(r"(?m)^  ([\w-]+):\n", workflow.split("\njobs:\n", 1)[1])
    return dict(zip(parts[1::2], parts[2::2]))


def pythons(job: str) -> list[str]:
    """The Python versions a job sets up."""
    return re.findall(r"""(?m)^\s+python-version:\s*["']?([0-9.]+)""", job)


def off_the_lock(workflows: list[str]) -> dict[str, list[str]]:
    """The jobs that install the lock and do not set up the one Python it was resolved for."""
    import release_lock

    return {name: pythons(job) for workflow in workflows for name, job in jobs(workflow).items()
            if "release_lock.py install" in job and pythons(job) != [release_lock.PYTHON_VERSION]}


def test_every_job_that_installs_the_lock_runs_the_python_it_was_resolved_for():
    workflows = [_text(PUBLISH), _text(TESTS)]
    assert sum("release_lock.py install" in job for workflow in workflows for job in jobs(workflow).values()) == 3
    assert off_the_lock(workflows) == {}


@pytest.mark.parametrize("setup, found", [
    ('          python-version: "3.13"\n', ["3.13"]),
    ("          python-version: 3.11\n", ["3.11"]),
    ("", []),
])
def test_a_job_on_another_python_is_seen(setup, found):
    workflow = "on: push\njobs:\n  gate:\n    steps:\n%s      - run: python scripts/release_lock.py install\n" % setup
    assert off_the_lock([workflow]) == {"gate": found}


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


def _files(*names: str, yanked: bool = False) -> list[dict]:
    return [{"filename": name, "digests": {"sha256": hashlib.sha256(name.encode()).hexdigest()}, "yanked": yanked}
            for name in names]


def test_the_lock_of_the_core_holds_the_hash_of_every_wheel_the_index_gives():
    import release_lock

    files = _files("b.whl", "a.whl", "c.tar.gz") + _files("d.whl", yanked=True)
    lock = release_lock.core_lock("79.93.0", files)
    wheels = sorted(hashlib.sha256(name.encode()).hexdigest() for name in ("a.whl", "b.whl"))
    assert lock.endswith("\ninvisible-core==79.93.0" + "".join(" \\\n    --hash=sha256:%s" % d for d in wheels) + "\n")
    assert release_lock.locked_core(lock) == "79.93.0"
    with pytest.raises(ValueError):
        release_lock.core_lock("79.93.0", _files("c.tar.gz") + _files("d.whl", yanked=True))


def test_the_core_is_locked_at_the_version_the_package_pins():
    import release_lock

    lock = _text(release_lock.CORE_PATH)
    assert re.fullmatch(r"(?:#[^\n]*\n)+invisible-core==[0-9.]+(?: \\\n    --hash=sha256:[0-9a-f]{64})+\n", lock)
    # A line of the engine pins a core that is not on the index: there is nothing to hash until it is published.
    if not (ROOT / "ci" / "engine-candidate.json").exists():
        assert release_lock.locked_core(lock) == release_lock.pinned_core(_text(ROOT / "pyproject.toml"))


def _locked(monkeypatch, tmp_path: Path, version: str) -> Path:
    import release_lock

    path = tmp_path / "core.txt"
    path.write_text(release_lock.core_lock(version, _files("a.whl")), encoding="utf-8", newline="\n")
    monkeypatch.setattr(release_lock, "CORE_PATH", path)
    return path


PINNED = 'dependencies = [\n    "invisible_core==79.93.0",\n]\n'


def test_the_install_takes_every_file_by_its_hash_the_core_too(monkeypatch, tmp_path):
    import release_lock

    core = _locked(monkeypatch, tmp_path, "79.93.0")
    pip = [sys.executable, "-m", "pip"]
    by_hash = pip + ["install", "--require-hashes", "--only-binary=:all:"]
    tools = by_hash + ["-r", str(release_lock.TXT_PATH)]
    assert release_lock.commands(PINNED, core=False) == [tools]
    assert release_lock.commands(PINNED, core=True) == [tools, by_hash + ["--no-deps", "-r", str(core)], pip + ["check"]]


def test_a_core_lock_of_another_version_is_refused(monkeypatch, tmp_path):
    import release_lock

    _locked(monkeypatch, tmp_path, "79.92.0")
    with pytest.raises(SystemExit, match="release_lock.py write"):
        release_lock.commands(PINNED, core=True)


def test_an_install_that_fails_stops_the_publication(monkeypatch, tmp_path):
    import release_lock

    _locked(monkeypatch, tmp_path, "79.93.0")
    (tmp_path / "pyproject.toml").write_text(PINNED, encoding="utf-8")
    monkeypatch.setattr(release_lock, "ROOT", tmp_path)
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
