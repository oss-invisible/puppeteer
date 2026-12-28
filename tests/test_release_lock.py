"""publish.yml installs through scripts/release_lock.py alone: every file by its sha256, the core by its exact version.

A tool installed without a hash runs in the job that holds the right to upload, with whatever the index answered that day.
"""
from __future__ import annotations

import ast
import hashlib
import io
import json
import re
import subprocess
import sys
import urllib.error
import zipfile
from importlib import metadata
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

PUBLISH = ROOT / ".github" / "workflows" / "publish.yml"
TESTS = ROOT / ".github" / "workflows" / "tests.yml"
INSTALL = "python scripts/release_lock.py install --core"
# A download handed to what runs it: it runs whatever the address answers today. A shell or a Python by any path, in a
# pipe or in a substitution, and PowerShell's iex. A Python given its program with -c or -m only reads what it is sent.
_FETCH = r"(?<![\w-])(?:curl|wget|iwr|irm|Invoke-WebRequest|Invoke-RestMethod)(?![\w-])"
_EVAL = r"(?<![\w-])(?:iex|Invoke-Expression)(?![\w-])"
RUNS_A_DOWNLOAD = (
    _FETCH + r"""[\s\S]*?\|\s*(?:sudo(?: -\S+)* +)?(?:(?:/usr)?/bin/env +)?["']?(?:/[\w./-]*/)?"""
    r"(?:(?:[a-z]*sh|powershell|iex|Invoke-Expression)(?![\w-])|python[\d.]*(?![\w.-])(?! +-[cm](?![\w-])))"
    r"""|(?<![\w-])(?:ba|z|da)?sh(?: -\S+)* +["']?[<$]\(\s*(?:curl|wget)(?![\w-])"""
    r"|" + _EVAL + r"[^\n]*?(?:" + _FETCH + r"|\.DownloadString\()")
# What fetches from an index: pip and its kin however they are spelled, npm and npx, `python -m build` outside an
# environment made from the lock (isolation installs the backend that day), and a download that is run.
_INSTALLER = re.compile(
    r"(?:(?<![\w-])(?:-[A-Za-z]*m|get-)?|(?<=:-))(?:pip[\d.]*|pipx|uvx|uv)(?![\w-])"
    r"|(?<![\w-])(?:npx|npm (?:i|ci|install))(?![\w-])"
    r"|(?<![\w-])(?:pyproject-build|-[A-Za-z]*m ?build(?![^|;&\n]*--no-isolation))(?![\w-])"
    r"|" + RUNS_A_DOWNLOAD, re.I)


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
    "curl -LsSf https://example.org/i.sh | /bin/sh",
    "curl -LsSf https://example.org/i.sh | sudo /usr/bin/env bash",
    "wget -qO- https://example.org/i.py | python3",
    "curl -s https://example.org/i.py | /usr/bin/python3 -",
    "iwr https://example.org/i.ps1 -useb | iex",
    "irm https://example.org/i.ps1 | iex",
    "Invoke-WebRequest $url | Invoke-Expression",
    "iex (irm https://example.org/i.ps1)",
    "iex ((New-Object Net.WebClient).DownloadString($url))",
])
def test_an_install_outside_the_lock_is_seen(line):
    assert installers("      - run: |\n          %s\n" % line) == [line]


@pytest.mark.parametrize("line", [
    "python -m build --no-isolation",
    "curl -fsS https://pypi.org/pypi/invisible-core/json > index.json",
    "python scripts/release_lock.py install --core",
    "python scripts/release_lock.py install --build",
    "curl -s https://example.org/f | sha256sum",
    "curl -s https://example.org/index.json | python -c 'import json, sys; json.load(sys.stdin)'",
    "curl -s https://example.org/index.json | python3 -m json.tool",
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
    assert sum("release_lock.py install" in job for workflow in workflows for job in jobs(workflow).values()) == 4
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


def _name(requirement: str) -> str:
    return re.match(r"[A-Za-z0-9_.-]+", requirement).group(0).lower().replace("_", "-")


@pytest.mark.parametrize("name", ["release", "build"])
def test_every_entry_of_the_lock_has_its_hash_and_the_lock_is_of_its_input(name):
    lock, wanted = (_text(ROOT / "ci" / "py-lock" / (name + end)) for end in (".txt", ".in"))
    assert "# input: ci/py-lock/%s.in sha256 %s\n" % (name, hashlib.sha256(wanted.encode()).hexdigest()) in lock
    entries = _entries(lock)
    assert [entry for entry in entries.values() if "--hash=sha256:" not in entry] == []
    named = {_name(line) for line in wanted.split("\n") if line and not line.startswith("#")}
    assert named - set(entries) == set()


def _via(entry: str) -> set[str]:
    """What asked for an entry, as uv writes it under the entry: names of the lock and `-r <input file>`."""
    lines = (line.strip()[1:].strip() for line in entry.split("\n") if line.startswith("    #"))
    return {line.removeprefix("via").strip() for line in lines} - {""}


def test_beside_the_right_to_upload_only_what_record_uses_is_installed():
    """`record` runs `python -m build --no-isolation` with invisible_core: the frontend, the backend and what the core
    depends on. Nothing else is named, everything else is a dependency of those, and twine uploads nothing there."""
    import release_lock

    entries = _entries(_text(release_lock.TXT_PATH))
    reached = {name for name, entry in entries.items() if "-r ci/py-lock/release.in" in _via(entry)}
    assert reached == {"build", "hatchling"} | {_name(r) for r in _core_requires()}
    more = True
    while more:
        more = {name for name, entry in entries.items() if name not in reached and _via(entry) & reached}
        reached |= more
    assert set(entries) - reached == set()
    assert "twine" not in entries


def test_the_two_locks_hold_the_same_build_of_every_package_they_share():
    """The round builds the files with build.txt and `record` builds them again with release.txt."""
    def pins(path: Path) -> dict[str, tuple]:
        return {name: (re.match(r"[^=]+==([^ \n]+)", entry).group(1), set(re.findall(r"sha256:([0-9a-f]{64})", entry)))
                for name, entry in _entries(_text(path)).items()}

    import release_lock

    publication, build = pins(release_lock.TXT_PATH), pins(release_lock.BUILD_TXT_PATH)
    shared = set(publication) & set(build)
    assert {"build", "hatchling"} <= shared
    assert {name: build[name] for name in shared} == {name: publication[name] for name in shared}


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
    # A tree of a line pins a core that core.txt cannot name yet: there the install takes the wheel of the run the pointer
    # names (the tests of a line below), and core.txt is not read.
    pointer = ROOT / "ci" / "engine-candidate.json"
    if pointer.exists():
        assert type(json.loads(_text(pointer))["core_run"]) is int
    else:
        assert release_lock.locked_core(lock) == release_lock.pinned_core(_text(ROOT / "pyproject.toml"))


def _locked(monkeypatch, tmp_path: Path, version: str) -> Path:
    import release_lock

    path = tmp_path / "core.txt"
    path.write_text(release_lock.core_lock(version, _files("a.whl")), encoding="utf-8", newline="\n")
    monkeypatch.setattr(release_lock, "CORE_PATH", path)
    # no pointer: these tests are about a tree off a line, whatever tree they run on
    monkeypatch.setattr(release_lock, "POINTER_PATH", tmp_path / "engine-candidate.json", raising=False)
    return path


PINNED = 'dependencies = [\n    "invisible_core==79.93.0",\n]\n'


def test_the_install_takes_every_file_by_its_hash_the_core_too(monkeypatch, tmp_path):
    import release_lock

    core = _locked(monkeypatch, tmp_path, "79.93.0")
    pip = [sys.executable, "-m", "pip"]
    by_hash = pip + ["install", "--require-hashes", "--only-binary=:all:"]
    tools = by_hash + ["-r", str(release_lock.TXT_PATH)]
    assert release_lock.commands(PINNED, core=False) == [tools]
    assert release_lock.commands(PINNED, core=False, build=True) == [by_hash + ["-r", str(release_lock.BUILD_TXT_PATH)]]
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


WHEEL = "invisible_core-79.93.0-py3-none-any.whl"
COMMIT = "a" * 40


def _line(monkeypatch, tmp_path: Path, served: bytes = b"built", built: tuple[str, ...] = (WHEEL,),
          signed: str | None = COMMIT, written: str = '{"core_run": 7, "core_commit": "%s"}' % COMMIT):
    """A tree of a line: it pins 79.93.0, core.txt still locks 79.92.0 and the pointer names run 7 of oss-invisible/core
    and its commit; the artifact of the run holds `built`, `signed` is the commit its attestation is of (None: there is
    no attestation) and the index serves `served` for 79.93.0. Returns the commands run and what each requirements file
    of the core held when pip read it."""
    import release_lock

    core = _locked(monkeypatch, tmp_path, "79.92.0")
    pointer = tmp_path / "engine-candidate.json"
    pointer.write_text(written + "\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(PINNED, encoding="utf-8")
    monkeypatch.setattr(release_lock, "ROOT", tmp_path)
    index = {"urls": [{"filename": WHEEL, "digests": {"sha256": hashlib.sha256(served).hexdigest()}, "yanked": False}]}

    def urlopen(url, timeout):
        assert url == "https://pypi.org/pypi/invisible-core/79.93.0/json"
        return io.BytesIO(json.dumps(index).encode())

    monkeypatch.setattr(release_lock.urllib.request, "urlopen", urlopen)
    ran, read = [], []

    def run(command, check):
        assert check
        ran.append(command)
        if command[:2] == ["gh", "attestation"]:
            assert Path(command[3]).read_bytes() == b"built", "not the wheel of the run"
            assert command[:3] + command[4:] == [
                "gh", "attestation", "verify", "--repo", "oss-invisible/core", "--source-digest", COMMIT,
                "--signer-workflow", "oss-invisible/core/.github/workflows/ci.yml"]
            if signed != COMMIT:
                raise subprocess.CalledProcessError(1, command)
        elif command[0] == "gh":
            assert command[:-1] == ["gh", "run", "download", "7", "-R", "oss-invisible/core", "-n", "package-dist", "-D"]
            for name in built:
                (Path(command[-1]) / name).write_bytes(b"built")
        elif "--no-deps" in command:
            assert Path(command[-1]) != core and tmp_path not in Path(command[-1]).parents, "a file of the tree"
            read.append(_text(Path(command[-1])))

    monkeypatch.setattr(release_lock.subprocess, "run", run)
    return ran, read


def test_on_a_line_the_core_is_taken_by_the_hash_of_the_wheel_its_run_built(monkeypatch, tmp_path):
    import release_lock

    ran, read = _line(monkeypatch, tmp_path)
    before = _text(tmp_path / "core.txt")
    assert release_lock.main(["install", "--core"]) == 0
    digest = hashlib.sha256(b"built").hexdigest()
    assert read == ["invisible-core==79.93.0 \\\n    --hash=sha256:%s\n" % digest]
    assert [command[0] for command in ran] == ["gh", "gh", sys.executable, sys.executable, sys.executable]
    assert [command[1] for command in ran[:2]] == ["run", "attestation"]
    assert "--require-hashes" in ran[3] and ran[4][-1] == "check"
    assert _text(tmp_path / "core.txt") == before


@pytest.mark.parametrize("served, built, said, asked", [
    (b"another", (WHEEL,), "the index does not serve the %s that run 7 of oss-invisible/core built" % WHEEL,
     ["run", "attestation"]),
    (b"built", ("invisible_core-79.94.0-py3-none-any.whl",), "pins invisible_core 79.93.0 and run 7 .* built 79.94.0",
     ["run"]),
    (b"built", (), "run 7 of oss-invisible/core does not hold one wheel", ["run"]),
])
def test_on_a_line_a_core_the_index_does_not_hold_stops_the_publication(monkeypatch, tmp_path, served, built, said, asked):
    import release_lock

    ran, _ = _line(monkeypatch, tmp_path, served=served, built=built)
    with pytest.raises(SystemExit, match=said):
        release_lock.main(["install", "--core"])
    assert [command[0] for command in ran] == ["gh"] * len(asked), "something was installed"
    assert [command[1] for command in ran] == asked


@pytest.mark.parametrize("signed", [None, "b" * 40])  # no attestation of that wheel; the attestation of another commit
def test_on_a_line_a_wheel_without_the_attestation_of_the_commit_stops_the_publication(monkeypatch, tmp_path, signed):
    import release_lock

    ran, read = _line(monkeypatch, tmp_path, signed=signed)
    with pytest.raises(subprocess.CalledProcessError):
        release_lock.main(["install", "--core"])
    assert [command[1] for command in ran] == ["run", "attestation"] and read == [], "something was installed"


@pytest.mark.parametrize("written", [
    '{"core_run": 7}', '{"core_run": 7, "core_commit": ""}', '{"core_run": 7, "core_commit": "main"}'])
def test_on_a_line_a_pointer_without_the_commit_of_the_core_stops_the_publication(monkeypatch, tmp_path, written):
    """With no commit to compare it with, the attestation of any commit of the core would pass."""
    import release_lock

    ran, _ = _line(monkeypatch, tmp_path, written=written)
    with pytest.raises(SystemExit, match="core_commit"):
        release_lock.main(["install", "--core"])
    assert ran == []


def _index_answers(monkeypatch, code: int):
    import release_lock

    def urlopen(url, timeout):
        raise urllib.error.HTTPError(url, code, "answer", None, None)

    monkeypatch.setattr(release_lock.urllib.request, "urlopen", urlopen)


def test_the_round_of_a_line_takes_a_core_the_index_does_not_list_yet(monkeypatch, tmp_path):
    """The core of a release is published after the round of the line that is built on it."""
    import release_lock

    ran, read = _line(monkeypatch, tmp_path)
    _index_answers(monkeypatch, 404)
    assert release_lock.main(["install", "--core", "--before-the-index"]) == 0
    # the file of the run, not a version: `==` asks the index for a core it does not list
    assert len(read) == 1 and re.fullmatch(r"invisible-core @ file://\S+/%s \\\n    --hash=sha256:%s\n"
                                           % (re.escape(WHEEL), hashlib.sha256(b"built").hexdigest()), read[0]), read
    assert [command[1] for command in ran[:2]] == ["run", "attestation"]


@pytest.mark.parametrize("code, flags", [(404, []), (503, ["--before-the-index"])])
def test_an_index_that_does_not_answer_for_the_core_installs_nothing(monkeypatch, tmp_path, code, flags):
    import release_lock

    ran, read = _line(monkeypatch, tmp_path)
    _index_answers(monkeypatch, code)
    with pytest.raises(urllib.error.HTTPError):
        release_lock.main(["install", "--core", *flags])
    assert [command[1] for command in ran] == ["run", "attestation"] and read == []


@pytest.mark.parametrize("given, said", [
    ({"served": b"another"}, "the index does not serve"),
    ({"built": ("invisible_core-79.94.0-py3-none-any.whl",)}, "built 79.94.0"),
])
def test_the_round_of_a_line_still_refuses_another_wheel_than_the_published_one(monkeypatch, tmp_path, given, said):
    import release_lock

    _, read = _line(monkeypatch, tmp_path, **given)
    with pytest.raises(SystemExit, match=said):
        release_lock.main(["install", "--core", "--before-the-index"])
    assert read == []


def _empty_wheel(path: Path) -> None:
    info = "invisible_core-79.93.0.dist-info/"
    files = {info + "METADATA": "Metadata-Version: 2.1\nName: invisible-core\nVersion: 79.93.0\n",
             info + "WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"}
    with zipfile.ZipFile(path, "w") as wheel:
        for name, text in files.items():
            wheel.writestr(name, text)
        wheel.writestr(info + "RECORD", "".join("%s,,\n" % name for name in [*files, info + "RECORD"]))


def test_pip_installs_the_core_of_the_round_where_the_index_lists_none(monkeypatch, tmp_path):
    """The requirement the round writes is read by pip itself, with no index at all."""
    import release_lock

    directory = tmp_path / "a run"
    directory.mkdir()
    pointer = tmp_path / "engine-candidate.json"
    pointer.write_text('{"core_run": 7, "core_commit": "%s"}\n' % COMMIT, encoding="utf-8")
    monkeypatch.setattr(release_lock, "POINTER_PATH", pointer)
    monkeypatch.setattr(release_lock, "gh", lambda *args: _empty_wheel(Path(args[-1]) / WHEEL)
                        if args[:2] == ("run", "download") else None)
    _index_answers(monkeypatch, 404)
    requirement = release_lock.core_of_the_line("79.93.0", directory, before_the_index=True)
    pip = subprocess.run([sys.executable, "-m", "pip", "install", "--dry-run", "--ignore-installed", "--no-index",
                          "--require-hashes", "--only-binary=:all:", "--no-deps", "-r", str(requirement)],
                         capture_output=True, text=True)
    assert pip.returncode == 0 and "invisible_core-79.93.0" in pip.stdout.replace("-core", "_core"), pip.stderr


def test_a_publication_never_takes_a_core_the_index_does_not_list():
    assert "--before-the-index" not in _text(PUBLISH)


def test_the_steps_that_install_the_core_can_read_the_run_of_a_line():
    steps = [step for step in re.split(r"\n      - ", _text(PUBLISH)) if INSTALL in step]
    assert len(steps) == 2
    assert all("GH_TOKEN: ${{ github.token }}" in step for step in steps)
    of_those_steps = [job for job in jobs(_text(PUBLISH)).values() if INSTALL in job]
    assert len(of_those_steps) == 2
    assert all(re.search(r"(?m)^      attestations: read\b", job) for job in of_those_steps)


def test_write_resolves_the_tools_again_only_when_their_input_changes(monkeypatch, tmp_path):
    """A core that moves leaves release.txt as it is: the tree of a line and the tree of the follow commit stay equal."""
    import release_lock

    for name, path in (("ROOT", tmp_path), ("IN_PATH", tmp_path / "ci" / "release.in"),
                       ("TXT_PATH", tmp_path / "ci" / "release.txt"), ("CORE_PATH", tmp_path / "ci" / "core.txt"),
                       ("BUILD_IN_PATH", tmp_path / "ci" / "build.in"), ("BUILD_TXT_PATH", tmp_path / "ci" / "build.txt")):
        monkeypatch.setattr(release_lock, name, path)
    requires = ["psutil>=5.9"]

    def urlopen(url, timeout):
        return io.BytesIO(json.dumps({"info": {"requires_dist": requires}, "urls": _files("a.whl")}).encode())

    monkeypatch.setattr(release_lock.urllib.request, "urlopen", urlopen)
    resolved = []

    def uv(command, **kwargs):
        resolved.append(command)
        return SimpleNamespace(stdout="tool==%d\n" % len(resolved))

    monkeypatch.setattr(release_lock.subprocess, "run", uv)
    (tmp_path / "pyproject.toml").write_text(PINNED, encoding="utf-8")
    release_lock.write("uv")
    first = _text(release_lock.TXT_PATH)
    assert [command[-1] for command in resolved] == ["ci/release.in", "ci/build.in"]
    assert first.endswith("tool==1\n") and _text(release_lock.BUILD_TXT_PATH).endswith("tool==2\n")
    assert "psutil" not in _text(release_lock.BUILD_IN_PATH) and "twine" not in _text(release_lock.IN_PATH)

    (tmp_path / "pyproject.toml").write_text(PINNED.replace("79.93.0", "79.94.0"), encoding="utf-8")
    release_lock.write("uv")
    assert len(resolved) == 2 and _text(release_lock.TXT_PATH) == first
    assert release_lock.locked_core(_text(release_lock.CORE_PATH)) == "79.94.0"

    requires.append("something-new>=1")
    release_lock.write("uv")
    assert len(resolved) == 4 and _text(release_lock.TXT_PATH).endswith("tool==3\n")

    # one of the two locks deleted: both are resolved again, so they never hold two builds of one tool
    release_lock.BUILD_TXT_PATH.unlink()
    release_lock.write("uv")
    assert len(resolved) == 6 and _text(release_lock.TXT_PATH).endswith("tool==5\n")


def test_a_round_builds_the_files_with_the_tools_of_the_lock():
    import release_lock

    build = _text(TESTS).split("\n  build:\n", 1)[1].split("\n  user-install:\n", 1)[0]
    assert installers(build) == []
    python, publication = '"$RUNNER_TEMP/release/bin/python"', '"$RUNNER_TEMP/publication/bin/python"'
    order = [python + " scripts/release_lock.py install --build\n",
             python + " -m build --no-isolation\n",
             python + " -m twine check dist/*\n",
             publication + " scripts/release_lock.py install\n",
             publication + ' -m build --no-isolation --outdir "$RUNNER_TEMP/publication-dist"\n',
             "- name: what ships carries no pointer to an engine line\n",
             "uses: actions/upload-artifact@"]
    assert [build.count(line) for line in order] == [1] * len(order)
    assert sorted(order, key=build.index) == order
    step = build.split("- name: the wheel and sdist are built with the tools of the lock\n", 1)[1].split("\n      - ", 1)[0]
    # the tools come from the locks on every tree, a line included
    assert "if:" not in step and all(line in step for line in order[:5])
    for tool in ("build", "hatchling", "twine"):
        assert any(re.match(tool + r"\b", wanted) for wanted in release_lock.TOOLS + release_lock.CHECKS), tool
        assert re.search(r"(?m)^%s==" % tool, _text(release_lock.BUILD_TXT_PATH)), tool
    for tool in ("build", "hatchling"):
        assert tool + ">=1" in release_lock.make_in([]).split("\n"), tool


def test_a_round_installs_the_lock_before_the_day_of_a_publication_needs_it():
    build = _text(TESTS).split("\n  build:\n", 1)[1].split("\n  user-install:\n", 1)[0]
    step = build.split("- name: the tools of the publication install from their lock\n", 1)[1].split("\n      - ", 1)[0]
    # on a line too: a pointer that does not hold the pinned core is red in the round, not on the day of the publication
    assert "if: needs.core-on-index.outputs.available == 'true'\n" in step and "hashFiles" not in step
    assert '"$RUNNER_TEMP/publication/bin/python" scripts/release_lock.py install --core --before-the-index\n' in step
    assert "GH_TOKEN: ${{ github.token }}" in step
    assert '"$RUNNER_TEMP/publication/bin/python" -m invisible_core.release show' in step
    assert "    needs: [core-on-index, short]\n" in build


# A script a step calls is a step too: every line of the scripts that names an installer is in the closed list below.
SCRIPT_FOLDERS = ("scripts", "official_suite")
NAMES_AN_INSTALLER = re.compile(
    r"(?<![\w-])(?:-[A-Za-z]*m|get-)?(?:pip[\d.]*|pipx|uvx|uv|npm|npx|yarn|pnpm|corepack)(?![\w-])"
    r"|(?<![`\w-])(?:apt(?:-get)?(?: -\S+)* install|(?:brew|choco|winget|cargo|gem|dnf|zypper|conda) install)(?![\w-])"
    r"|" + RUNS_A_DOWNLOAD, re.I)
# What the scripts say about an installer today. None of these lines runs a package the tree does not name: release_lock.py
# installs only from the locks, by hash, `pip download` of ci_index_wait.py asks the index and installs nothing, `uv pip compile`
# resolves names (for the key of the round and when a lock is written), and the rest is the names of sets and text of messages.
IN_THE_SCRIPTS = {
    "scripts/ci_index_wait.py": [
        "::notice::pip resolves %s from the index, %d rounds in a row",
        "pip did not answer within %d s",
        "pip exited %d",
        "the index does not list %s to pip after %d s, %d of %d rounds in a row (%s): was it published?",
        "{} -m pip download --no-deps --no-cache-dir --disable-pip-version-check --quiet --index-url {} --dest {} {}",
    ],
    "scripts/ci_round.py": [
        "pip",
        "pip pytest",
        "uv pip compile named no package",
        "uv pip compile {} --universal --python-version {} --no-header --no-annotate",
        "uv==0.14.0",
    ],
    "scripts/release_lock.py": [
        "uv",
        "uv pip compile --universal --generate-hashes --no-build --python-version %s",
        "{} -m pip",
        "{} -m pip check",
        "{} -m pip install --require-hashes --only-binary=:all: --no-deps -r {}",
        "{} -m pip install --require-hashes --only-binary=:all: -r {}",
    ],
}
# The series' reader of its open defects, taken from its repository by the step that runs it; sync_core_pin.py is only named in the text of an error, a command for a person.
OUTSIDE_THE_SCRIPTS = {"$S/tools/open_defects.py", "scripts/sync_core_pin.py"}


def names_of_pip(tree):
    """The names a script holds pip's own code under: pip run as a module of the script names no installer in any string."""
    held = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            held.update(a.asname or "pip" for a in node.names if a.name.split(".")[0] == "pip")
        elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "pip":
            held.update(a.asname or a.name for a in node.names)
    return held


def installer_lines(source):
    """Every string of a script that names an installer, docstrings and comments aside, and every call of pip's own code.
    A list, a tuple or an f-string is read as the one command line it is, a word that is not written out as ``{}``, and so
    is a list added to a command held in a name."""
    def words(node):
        parts = node.values if isinstance(node, ast.JoinedStr) else node.elts
        return [w.value if isinstance(w, ast.Constant) and isinstance(w.value, str) else "{}" for w in parts]

    tree = ast.parse(source)
    prose = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    held = {node.targets[0].id: words(node.value) for node in ast.walk(tree)
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and isinstance(node.value, (ast.List, ast.Tuple))
            and NAMES_AN_INSTALLER.search(" ".join(words(node.value)))}
    found, taken = [], set()
    pip = names_of_pip(tree)
    for node in ast.walk(tree):  # a list is met before its words, an f-string before its parts
        if isinstance(node, ast.Call):
            root = node.func
            while isinstance(root, ast.Attribute):
                root = root.value
            if isinstance(root, ast.Name) and root.id in pip:
                asked = [words(a) if isinstance(a, (ast.List, ast.Tuple)) else ["{}"] for a in node.args]
                found.append(" ".join(["pip:", ast.unparse(node.func)] + [word for given in asked for word in given]))
        if isinstance(node, (ast.BinOp, ast.AugAssign)) and isinstance(node.op, ast.Add):
            name, added = (node.left, node.right) if isinstance(node, ast.BinOp) else (node.target, node.value)
            if isinstance(name, ast.Name) and name.id in held and isinstance(added, (ast.List, ast.Tuple)):
                found.append(" ".join(held[name.id] + words(added)))
                taken.update(id(w) for w in added.elts)
        elif isinstance(node, (ast.List, ast.Tuple, ast.JoinedStr)):
            line = ("" if isinstance(node, ast.JoinedStr) else " ").join(words(node))
            if id(node) not in taken and NAMES_AN_INSTALLER.search(line):
                found.append(line)
                taken.update(id(w) for w in (node.values if isinstance(node, ast.JoinedStr) else node.elts))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose | taken:
            if NAMES_AN_INSTALLER.search(node.value):
                found.append(node.value)
    return sorted(found)


def read_scripts():
    held = {"%s/%s" % (folder, path.name): installer_lines(_text(path))
            for folder in SCRIPT_FOLDERS for path in sorted((ROOT / folder).glob("*.py"))}
    return {name: lines for name, lines in held.items() if lines}


def scripts_called(workflow: str) -> set[str]:
    """The Python files a workflow names after ``python``, comment lines aside: the interpreter by its name or at the end
    of a path, quoted or not, and the script from the root of the checkout however the step spells it."""
    code = "\n".join(line for line in workflow.split("\n") if not line.lstrip().startswith("#"))
    root = r"""(?:\$\{\{ *github\.workspace *\}\}/|\$\{?GITHUB_WORKSPACE\}?/)?"""
    return set(re.findall(r"""python[\d.]*(?:\.exe)?["']?(?: -[IBu]+)* +["']?""" + root + r"""([^\s"'\\)]+\.py)""", code))


def scripts_the_steps_call():
    """The Python files the workflows of this repository call."""
    return set().union(*(scripts_called(_text(path)) for path in (ROOT / ".github" / "workflows").glob("*.yml")))


@pytest.mark.parametrize("line", [
    'python scripts/a.py',
    'python3 -I scripts/a.py',
    'python "scripts/a.py" --flag',
    '"$RUNNER_TEMP/publication/bin/python" scripts/a.py install',
    '"$RUNNER_TEMP/publication/bin/python3" -I scripts/a.py',
    '"$venv/Scripts/python.exe" scripts/a.py',
    "python3.12 scripts/a.py",
    'python "$GITHUB_WORKSPACE/scripts/a.py" propose',
    'python "${GITHUB_WORKSPACE}/scripts/a.py"',
    'python "${{ github.workspace }}/scripts/a.py"',
])
def test_a_script_is_seen_however_the_step_calls_it(line):
    assert scripts_called("      - run: |\n          %s\n" % line) == {"scripts/a.py"}


def test_no_script_names_an_installer_nobody_read():
    assert read_scripts() == IN_THE_SCRIPTS


def test_every_script_a_step_calls_is_one_of_the_scripts_read():
    called = scripts_the_steps_call()
    assert "scripts/release_lock.py" in called, "no step calls the installer of the locks: this test reads nothing"
    assert {path for path in called
            if not (path.split("/")[0] in SCRIPT_FOLDERS and (ROOT / path).is_file())} == OUTSIDE_THE_SCRIPTS


@pytest.mark.parametrize("source", [
    'npx = "npx.cmd" if win else "npx"\nsubprocess.run([npx, "-y", "@anthropic-ai/mcpb", "pack", a, b])\n',
    'subprocess.run(["npx", "-y", "prettier", "--check"])\n',
    'os.system("npx -y prettier --check .")\n',
    'subprocess.run("cd x && npm install -g y", shell=True)\n',
    'subprocess.run([sys.executable, "-m", "pip", "install", name])\n',
    'run(("uvx", tool))\n',
    'subprocess.run(f"pip install {name}", shell=True)\n',
])
def test_a_script_that_runs_a_package_of_the_index_is_seen(source):
    assert installer_lines(source) != [], source


def test_the_words_of_a_script_about_itself_are_not_read():
    assert installer_lines('''"""npx -y x"""\n# pip install x\ndef f():\n    "uvx x"\n    return "ci/npm-lock"\n''') == []


@pytest.mark.parametrize("source", [
    'subprocess.run([sys.executable, "-m", "pip", "%s", name])\n',
    'pip = [sys.executable, "-m", "pip"]\nrun(pip + ["%s", name])\n',
    'pip = [sys.executable, "-m", "pip"]\npip += ["%s", name]\n',
])
def test_a_verb_changed_in_a_command_is_seen(source):
    assert "{} -m pip download {}" in installer_lines(source % "download")
    assert "{} -m pip install {}" in installer_lines(source % "install")


@pytest.mark.parametrize("source", [
    'subprocess.run("curl -LsSf https://example.org/install.sh | sh", shell=True)\n',
    'subprocess.run(["bash", "-c", "wget -qO- https://example.org/x | sudo bash"])\n',
    'os.system(f"curl -fsSL {url} | sh -s -- -y")\n',
    'os.system("sh -c \\"$(curl -fsSL https://example.org)\\"")\n',
    'os.system(f"bash <(wget -qO- {url})")\n',
    'subprocess.run("curl -LsSf https://example.org/i.sh | /bin/sh", shell=True)\n',
    'os.system("wget -qO- https://example.org/i.py | python3")\n',
    'subprocess.run(["pwsh", "-c", "iwr https://example.org/i.ps1 | iex"])\n',
    'subprocess.run(["powershell", "-c", "iex (irm https://example.org/i.ps1)"])\n',
    'import pip\npip.main(["install", name])\n',
    'import pip._internal\npip._internal.main(["install", name])\n',
    'from pip._internal.cli.main import main as run\nrun(["install", name])\n',
    'import pip as installer\ninstaller.main(args)\n',
])
def test_a_download_run_by_a_shell_and_pip_called_as_a_module_are_seen(source):
    assert installer_lines(source) != [], source


@pytest.mark.parametrize("source", [
    'subprocess.run(["curl", "-sSf", url, "-o", out])\n',
    'subprocess.run("curl -s https://example.org/f | sha256sum", shell=True)\n',
    'import argparse\nargparse.main(["install"])\n',
])
def test_a_download_that_no_shell_runs_is_not_an_installer(source):
    assert installer_lines(source) == [], source
