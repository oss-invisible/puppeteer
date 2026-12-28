"""scripts/ci_round.py: a round is reused only on the proof of a green run of a pull request or of the queue with the same key."""
from __future__ import annotations

import importlib.util
import base64
import io
import json
import re
import shlex
import subprocess
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ci_round", ROOT / "scripts" / "ci_round.py")
ci_round = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci_round)

WORKFLOWS = ROOT / ".github" / "workflows"
LABEL = r"(?:ubuntu|windows|macos)-[A-Za-z0-9.-]+"
# Workflows of other repositories the round calls. noreply-identity runs on every event, a reused round included, so no
# verdict of it is reused; linux-deps runs on the Ubuntu of the jobs that read its packages.
REMOTE = ("noreply-identity.yml", "linux-deps.yml")


def jobs_of(name):
    body = (WORKFLOWS / name).read_text(encoding="utf-8").split("\njobs:\n", 1)[1]
    parts = re.split(r"(?m)^  ([A-Za-z0-9_-]+):\n", body)
    return dict(zip(parts[1::2], parts[2::2]))


def labels_of(name):
    """The runner labels of the jobs of a workflow and of those it calls, the job that reads the images aside."""
    found = set()
    for job, body in jobs_of(name).items():
        if (name, job) == ("tests.yml", "images"):
            continue
        called = re.search(r"(?m)^    uses: (\S+)", body)
        if called:
            path = called.group(1)
            if path.startswith("./.github/workflows/"):
                found |= labels_of(path.rsplit("/", 1)[1])
            else:
                assert path.split("@")[0].rsplit("/", 1)[1] in REMOTE, "a workflow whose runners nothing here reads: " + path
            continue
        runs_on = re.search(r"(?m)^    runs-on: (.*)$", body).group(1).strip()
        matrix = re.fullmatch(r"\$\{\{ matrix\.([\w-]+) \}\}", runs_on)
        if matrix:
            listed = re.search(r"(?m)^ +%s: \[([^\]]*)\]" % matrix.group(1), body)
            labels = [value.strip() for value in listed.group(1).split(",")] if listed else []
            labels += re.findall(r"\b%s: (%s)" % (matrix.group(1), LABEL), body)
        elif "${{" in runs_on:
            labels = re.findall(r"'(%s)'" % LABEL, runs_on)
        else:
            labels = [runs_on]
        assert labels and all(re.fullmatch(LABEL, label) for label in labels), "cannot read the labels of %s:%s" % (name, job)
        found |= set(labels)
    return found


ROUND_LABELS = sorted(labels_of("tests.yml"))
IMAGES = {label: "image-1" for label in ROUND_LABELS}


def reported(images):
    """The outputs of the `images` job of tests.yml, as its route step receives them: an output name holds no dot."""
    return json.dumps({label.replace(".", "_"): image for label, image in images.items()})


REPO = "oss-invisible/puppeteer"
# The playwright that chromium-roots installs to read a list of apt packages: its version is the one of the commit of
# oss-invisible/playwright written in the workflow, so the tree carries it.
COMPUTED = ["playwright"]
RUN = {"id": 7, "path": ".github/workflows/tests.yml", "event": "pull_request", "conclusion": "success",
       "head_repository": {"full_name": REPO}}


def api_of(run=RUN, **artifact):
    listed = {"artifacts": [dict({"expired": False, "workflow_run": {"id": 7, "repository_id": 1, "head_repository_id": 1}}, **artifact)]}
    return lambda path: listed if "/artifacts?" in path else run


def test_a_key_needs_every_part():
    full = ci_round.key_of("tree", "judge", IMAGES, ["pytest==9.0.0"])
    assert len(full) == 64
    assert ci_round.key_of("", "judge", IMAGES, ["pytest==9.0.0"]) == ""
    assert ci_round.key_of("tree", "", IMAGES, ["pytest==9.0.0"]) == ""
    for label in ROUND_LABELS:
        assert ci_round.key_of("tree", "judge", dict(IMAGES, **{label: ""}), ["pytest==9.0.0"]) == ""
    assert ci_round.key_of("tree", "judge", IMAGES, []) == ""


@pytest.mark.parametrize("changed", [
    ("other", "judge", IMAGES, ["pytest==9.0.0"]),
    ("tree", "other", IMAGES, ["pytest==9.0.0"]),
    *[("tree", "judge", dict(IMAGES, **{label: "image-2"}), ["pytest==9.0.0"]) for label in ROUND_LABELS],
    ("tree", "judge", IMAGES, ["pytest==9.0.1"]),
])
def test_every_part_changes_the_key(changed):
    assert ci_round.key_of(*changed) != ci_round.key_of("tree", "judge", IMAGES, ["pytest==9.0.0"])


PINS = ["playwright==1.61.0"]


def sets_of_the_round():
    return ci_round.requirement_sets(ROOT, PINS)


def test_what_the_jobs_install_is_in_the_key():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert {*project["dependencies"], *project["optional-dependencies"]["dev"]} <= set(sets_of_the_round()[".[dev]"])
    wanted = [requirement for requirements in sets_of_the_round().values() for requirement in requirements]
    assert any(r.startswith("invisible_core==") for r in wanted)
    for name in ("pytest", "hatchling", "ruff", "pip", "editables", "playwright=="):
        assert any(r.startswith(name) for r in wanted), name
    # build and twine come from the locks, which the tree of the key holds with their hashes
    for lock, names in (("build.txt", ("build", "hatchling", "twine")), ("release.txt", ("build", "hatchling"))):
        locked = (ROOT / "ci" / "py-lock" / lock).read_text(encoding="utf-8")
        for name in names:
            assert re.search(r"(?m)^%s==[0-9.]+ \\\n    --hash=sha256:" % name, locked), (lock, name)


def fake_index(monkeypatch, versions):
    """The two ways of asking the index what would be installed. A universal resolution lists every platform and every
    Python; a `pip install --dry-run` sees only the machine it runs on (the job `route`: Linux, one Python)."""
    markers = {"everywhere": "", "windows-only": "sys_platform == 'win32'", "old-python-only": "python_full_version < '3.12'"}

    def run(command, **kwargs):
        if command[0] == "uv":
            said = "".join("%s==%s%s\n" % (name, version, " ; " + markers[name] if markers[name] else "")
                           for name, version in sorted(versions.items()))
            return SimpleNamespace(stdout=said)
        here = [{"metadata": {"name": name, "version": version}} for name, version in versions.items() if not markers[name]]
        Path(command[command.index("--report") + 1]).write_text(json.dumps({"install": here}), encoding="utf-8")
        return SimpleNamespace(stdout="")

    monkeypatch.setattr(ci_round.subprocess, "run", run)
    monkeypatch.setattr(ci_round, "downloaded_versions", lambda: ["geoip==1"])
    monkeypatch.setattr(ci_round, "judge_pins", lambda root: PINS, raising=False)


@pytest.mark.parametrize("moved", ["everywhere", "windows-only", "old-python-only"])
def test_a_new_version_for_any_machine_of_the_round_gives_a_new_key(monkeypatch, moved):
    versions = {"everywhere": "1.0", "windows-only": "310", "old-python-only": "2.0"}
    fake_index(monkeypatch, versions)
    before = ci_round.key_of("tree", "judge", IMAGES, ci_round.resolve_today(ROOT))
    fake_index(monkeypatch, dict(versions, **{moved: "999"}))
    assert ci_round.key_of("tree", "judge", IMAGES, ci_round.resolve_today(ROOT)) != before


def test_the_resolution_is_for_every_platform_from_the_lowest_python_of_the_package():
    asked = []

    def run(command, **kwargs):
        asked.append(command)
        return SimpleNamespace(stdout="# a comment==0\npywin32==311 ; sys_platform == 'win32'\n    # via x\n")

    assert ci_round.compile_with_uv(["x"], run) == ["pywin32==311 ; sys_platform == 'win32'"]
    lowest = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["requires-python"]
    assert asked[0][:3] == ["uv", "pip", "compile"] and "--universal" in asked[0]
    assert lowest == ">=" + asked[0][asked[0].index("--python-version") + 1]
    with pytest.raises(ValueError):
        ci_round.compile_with_uv(["x"], lambda command, **kwargs: SimpleNamespace(stdout=""))


def test_the_route_job_installs_the_pinned_resolver():
    text = (WORKFLOWS / "tests.yml").read_text(encoding="utf-8").replace("\r\n", "\n")
    job = text.split("\n  route:\n", 1)[1].split("\n  core-on-index:\n", 1)[0]
    assert re.fullmatch(r"uv==\d+\.\d+\.\d+", ci_round.UV)
    assert job.index('python -m pip install --quiet "%s"' % ci_round.UV) < job.index("python scripts/ci_round.py")


def test_what_the_jobs_download_is_in_the_key():
    assert ci_round.downloaded_versions(lambda path: {"tag_name": "2026.12.01"}) == ["geoip==2026.12.01"]
    with pytest.raises(ValueError):
        ci_round.downloaded_versions(lambda path: {"tag_name": ""})


def test_a_green_run_of_a_pull_request_of_this_repository_proves():
    assert ci_round.prove(REPO, "k", api_of()) == 7
    assert ci_round.prove(REPO, "k", api_of(dict(RUN, event="merge_group"))) == 7


@pytest.mark.parametrize("api", [
    api_of(dict(RUN, conclusion="failure")),
    api_of(dict(RUN, conclusion=None)),
    api_of(dict(RUN, event="push")),
    api_of(dict(RUN, event="workflow_dispatch")),
    api_of(dict(RUN, path=".github/workflows/other.yml")),
    api_of(dict(RUN, head_repository={"full_name": "someone/puppeteer"})),
    api_of(expired=True),
    api_of(workflow_run={"id": 7, "repository_id": 1, "head_repository_id": 2}),
])
def test_nothing_else_proves(api):
    assert ci_round.prove(REPO, "k", api) is None


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-q")
    (tmp_path / "a.txt").write_text("a\n", encoding="utf-8")
    git(tmp_path, "add", "a.txt")
    git(tmp_path, "-c", "user.name=t", "-c", "user.email=t@users.noreply.github.com", "commit", "-q", "-m", "one")
    return tmp_path


def env_of(event, ref, base="HEAD"):
    return {"EVENT": event, "REF": ref, "REPO": REPO, "BASE": base, "IMAGES": reported(IMAGES)}


def routed(repo, event, ref, api=api_of(), **env):
    return ci_round.route(dict(env_of(event, ref), **env), repo, api, lambda root: ["pytest==9.0.0"])


def test_main_and_the_queue_reuse_a_proved_key(repo):
    for event, ref in (("push", "refs/heads/main"), ("merge_group", "refs/heads/gh-readonly-queue/main/x")):
        found = routed(repo, event, ref)
        assert (found["mode"], found["run"]) == ("reuse", "7")
        assert found["key"]


def test_a_pull_request_runs_and_leaves_its_key(repo):
    found = routed(repo, "pull_request", "refs/pull/1/merge")
    assert (found["mode"], found["run"]) == ("full", "")
    assert found["key"] == routed(repo, "push", "refs/heads/main")["key"]


def test_a_round_by_hand_and_a_line_never_reuse(repo):
    for event, ref in (("workflow_dispatch", "refs/heads/main"), ("push", "refs/heads/engine/firefox-79")):
        assert routed(repo, event, ref) == {"mode": "full", "key": "", "run": ""}


def test_a_doubt_runs_the_round(repo):
    def broken(path):
        raise OSError("no network")

    assert routed(repo, "push", "refs/heads/main", broken)["mode"] == "full"
    assert routed(repo, "push", "refs/heads/main", BASE="0" * 40) == {"mode": "full", "key": "", "run": ""}
    assert routed(repo, "push", "refs/heads/main", IMAGES="")["mode"] == "full"


def test_every_label_the_round_runs_on_is_in_the_key():
    assert ROUND_LABELS == sorted(getattr(ci_round, "LABELS", ())), "a label whose image is not part of the key"
    images = jobs_of("tests.yml")["images"]
    matrix = re.search(r"(?m)^        label: \[(.*)\]$", images).group(1).split(", ")
    assert sorted(matrix) == ROUND_LABELS
    for label in ROUND_LABELS:
        output = label.replace(".", "_")
        assert "      %s: ${{ steps.image.outputs.%s }}\n" % (output, output) in images


@pytest.mark.parametrize("label", ROUND_LABELS)
def test_a_new_image_of_a_label_gives_a_new_key(repo, label):
    before = routed(repo, "pull_request", "refs/pull/1/merge")["key"]
    after = routed(repo, "pull_request", "refs/pull/1/merge", IMAGES=reported(dict(IMAGES, **{label: "image-2"})))["key"]
    assert before and after and before != after


@pytest.mark.parametrize("label", ROUND_LABELS)
def test_a_label_without_its_image_runs_the_round(repo, label):
    images = {other: image for other, image in IMAGES.items() if other != label}
    assert routed(repo, "push", "refs/heads/main", IMAGES=reported(images)) == {"mode": "full", "key": "", "run": ""}


def test_what_the_official_suite_installs_is_in_the_key():
    text = (WORKFLOWS / "official-suite.yml").read_text(encoding="utf-8")
    tokens = re.findall(r"(?<![\w$.-])([A-Za-z][\w.-]*)==([^\s\"'\\]+)", text)
    pinned = {"%s==%s" % found for found in tokens if re.match(r"\d", found[1])}
    keyed = {requirement for wanted in sets_of_the_round().values() for requirement in wanted}
    assert pinned and pinned <= keyed, sorted(pinned - keyed)
    # The one version a shell computes: the pin of the wrapper, which judge_pins reads at the commit the workflows name.
    assert sorted({name for name, version in tokens if not re.match(r"\d", version)}) == COMPUTED


def test_every_set_is_resolved_as_its_job_installs_it(monkeypatch):
    asked = []

    def uv(command, **kwargs):
        asked.append(Path(command[3]).read_text(encoding="utf-8").splitlines())
        return SimpleNamespace(stdout="pkg==%d\n" % len(asked))

    monkeypatch.setattr(ci_round.subprocess, "run", uv)
    monkeypatch.setattr(ci_round, "downloaded_versions", lambda: ["geoip==1"])
    monkeypatch.setattr(ci_round, "judge_pins", lambda root: PINS)
    found = ci_round.resolve_today(ROOT)
    assert asked == list(sets_of_the_round().values())
    assert len(asked) > 1
    assert found == ["%s: pkg==%d" % (name, number + 1) for number, name in enumerate(sets_of_the_round())] + ["geoip==1"]


def test_a_constraint_of_one_install_does_not_hide_what_another_gets(monkeypatch):
    # The core and twine pull urllib3, and pyppeteer (dev extra) keeps it at 1.26: `pip install . websockets==10.4` and
    # `pip install build twine` install the newest.
    def keyed(newest):
        def uv(command, **kwargs):
            asked = Path(command[3]).read_text(encoding="utf-8").splitlines()
            if not any(line.startswith(("invisible_core", "twine")) for line in asked):
                return SimpleNamespace(stdout="other==1\n")
            held = any(line.startswith("pyppeteer") for line in asked)
            return SimpleNamespace(stdout="urllib3==%s\n" % ("1.26.0" if held else newest))

        monkeypatch.setattr(ci_round.subprocess, "run", uv)
        monkeypatch.setattr(ci_round, "downloaded_versions", lambda: ["geoip==1"])
        monkeypatch.setattr(ci_round, "judge_pins", lambda root: PINS, raising=False)
        return ci_round.key_of("tree", "judge", IMAGES, ci_round.resolve_today(ROOT))

    assert keyed("2.8.1") != keyed("2.9.0")


def test_the_pin_of_the_wrapper_is_read_at_every_commit_the_workflows_name():
    asked = []

    def api(path):
        asked.append(path)
        return {"content": base64.b64encode(b"1.61.0\n").decode()}

    assert ci_round.judge_pins(ROOT, api) == ["playwright==1.61.0"]
    named = set()
    for path in WORKFLOWS.glob("*.yml"):
        text = path.read_text(encoding="utf-8")
        named |= set(re.findall(r"playwright_wrapper_ref: ([0-9a-f]{40})", text))
        named |= set(re.findall(r"repository: oss-invisible/playwright\s+ref: ([0-9a-f]{40})", text))
    assert named and sorted(path.rsplit("=", 1)[1] for path in asked) == sorted(named)
    with pytest.raises(ValueError):
        ci_round.judge_pins(ROOT, lambda path: {"content": ""})


# What each action or workflow of another repository that the round uses installs from the index, one tuple per command.
# Named with the commit: a new one is read again. The actions of GitHub (actions/...) install nothing from an index.
CORE = "oss-invisible/core/.github/"
INSTALLS_OF_REMOTE = {
    CORE + "actions/workflow-rules@68e696f9eed0586ece128a4137f290d108068c79": [("pyyaml==6.0.3",)],
    # Installs only the wheels of a line, and a tree that names one has no key.
    CORE + "actions/engine-candidate@c97b6f8b2d9b35b3fb8fa01bbaf83a54ec77ff18": [],
    CORE + "actions/verdict@a5929eb5397b791668ae30641a0253862a10085b": [],
    CORE + "actions/attest-verdict@cc9d169d47db3ac141c38ef2cc43647b9abb758d": [],
    # Runs its own script over the change and installs nothing.
    CORE + "actions/published-names@5cc98c2f95914e4331f47ff13d0ac148c94ead1a": [],
    CORE + "workflows/noreply-identity.yml@0f404757c8a9aabfe3f4ce5ddf8b17c8fe5eecc6": [],
    "oss-invisible/playwright/.github/workflows/linux-deps.yml@8ee20f2426daa3f4d8772e27890353c0e1934046": [("playwright",)],
}
JUDGE_PIN = "playwright==$(tr -d '[:space:]' < scripts/playwright_pin.txt)"
# `--no-download` reads the repository of the run that linux-deps made: the Ubuntu packages are a declared limit of the key.
OTHER_INSTALLERS = re.compile(r"(?<![`\w-])(?:apt(?:-get)?(?: -\S+| \$\w+)* install(?!.*--no-download)"
                              r"|(?:brew|choco|winget|cargo|gem|dnf|zypper|conda) install|(?:yarn|pnpm) add"
                              r"|npx|npm (?:i|ci|install))(?![\w-])")
# A download fed to an interpreter runs what the index or a host served that day.
FETCHED_AND_RUN = re.compile(r"(?<![\w-])(?:curl|wget)(?![\w-])[^\n]*(?<!\|)\|(?!\|)\s*(?:sudo )?(?:[a-z]*sh|python[\d.]*)(?![\w-])")
# A build in its own environment installs the build requirements there; `--no-isolation` uses what is installed.
ISOLATED_BUILD = re.compile(r"(?<![\w-])(?:pyproject-build|-[A-Za-z]*m ?build)(?![\w-])(?!.*--no-isolation)")
# The programs of Python that install from an index are read the other way round: every command of a step that names one is a
# `pip install` this reader reads in full, or a form of the closed list below, which installs nothing. Anything else is refused.
PYTHON_INSTALLERS = re.compile(r"(?:(?<![\w-])(?:-[A-Za-z]*m|get-)?|(?<=:-))(?:pip[\d.]*|pipx|uvx|uv)(?![\w-])", re.I)
PIP_INSTALL = re.compile(r"(?<![`\w-])(?:uv )?pip3? install(?![\w-])")
# `uvx` has no such form, whatever follows it names a package to run, and `uv` itself has only the two below.
INSTALLS_NOTHING = re.compile(r"(?<![\w-])(?:(?:-mpip|pip3?|uv pip) (?:--version|freeze|list|check|cache|config)"
                              r"|uv (?:--version|cache))(?![\w-])")


def steps_of(path):
    """([the script of every `run:`], [every `uses:`]) of a workflow or an action, read without a YAML library: the jobs that
    run these tests have none. A form this cannot read is refused."""
    scripts, uses, lines = [], [], path.read_text(encoding="utf-8").splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        if line.lstrip().startswith("#"):
            continue
        key = re.match(r"( *(?:- )?)(run|uses): *(.*)$", line)
        if not key:
            assert not re.search(r"[{,] *(?:run|uses):", line), "a step this reader cannot read: %s: %s" % (path.name, line.strip())
            continue
        column, name, value = len(key.group(1)), key.group(2), key.group(3).strip()
        if name == "uses":
            uses.append(value.split()[0])
            continue
        block = []  # the deeper lines that follow: a `|` or `>` block, or the rest of a plain scalar
        while index < len(lines) and (not lines[index].strip() or len(lines[index]) - len(lines[index].lstrip()) > column):
            block.append(lines[index].strip())
            index += 1
        if re.fullmatch(r"[|>][+-]?", value):
            scripts.append((" " if value.startswith(">") else "\n").join(block))
        else:
            quoted = re.fullmatch(r"([\"'])(.*)\1", value)
            scripts.append(" ".join([quoted.group(2) if quoted else value, *block]))
    return scripts, uses


def round_runs_and_uses():
    """([(file, script of a step)], [every `uses:` of another repository]) of tests.yml, of every workflow of this
    repository it calls and of every action of this repository they use."""
    files, runs, uses = [WORKFLOWS / "tests.yml"], [], []
    for path in files:  # grows while it is read
        scripts, named_here = steps_of(path)
        runs += [(path.name, script) for script in scripts]
        for named in named_here:
            if named.startswith("./.github/workflows/"):
                files.append(WORKFLOWS / named.rsplit("/", 1)[1])
            elif named.startswith("./"):
                files.append(ROOT / named[2:] / "action.yml")
            else:
                uses.append(named)
    return runs, uses


def installs_of(script):
    """[(command, [the words of each set it needs] or None when it cannot be read)] of one script."""
    found = []
    for line in script.replace("\\\n", " ").split("\n"):
        if line.lstrip().startswith("#"):
            continue
        if FETCHED_AND_RUN.search(line.split(" #")[0]):
            found.append((line.strip(), None))
            continue
        for part in re.split(r"\s#|;|&&|\|\|| \| |\s\d?>>?|(?<![>&])&(?![>&])", line):
            command = part.strip()
            pip = PIP_INSTALL.search(command)
            before = command[:pip.start()] if pip else command  # what follows an install is its arguments
            if PYTHON_INSTALLERS.search(INSTALLS_NOTHING.sub(" ", before)):
                found.append((command, None))
            elif pip:
                found.append((command, pip_sets(command[pip.end():])))
            elif ISOLATED_BUILD.search(command):
                found.append((command, [("build-system",)]))
            elif "astral.sh/uv/install" in command or OTHER_INSTALLERS.search(command):
                found.append((command, None))
    return found


def pip_sets(rest):
    """The sets of `pip install <rest>`: the command is one resolution, and an editable install also builds the tree."""
    words, editable = [], False
    for word in shlex.split(rest):
        built = re.fullmatch(r"(?:\$\(ls dist/\*\.whl\)|dist/\*\.whl)(\[[\w-]+\])?", word)
        if word == "-e":
            editable = True
        elif word in ("--upgrade", "--quiet", "-q"):
            continue
        elif word.startswith("-"):
            return None  # an option that changes what is installed
        elif word == JUDGE_PIN:
            words.append("playwright")
        else:
            words.append("." + (built.group(1) or "") if built else word)
    return [tuple(words)] + ([("build-system",)] if editable else [])


def unresolved(runs, uses):
    """(the faults, the sets the round needs)."""
    known = {frozenset(words) for words in getattr(ci_round, "INSTALLS", ())}
    faults, needed = [], set()
    listed = [(name, command, sets) for name, script in runs for command, sets in installs_of(script)]
    listed += [("uses", used, INSTALLS_OF_REMOTE.get(used)) for used in uses if not used.startswith("actions/")]
    for name, command, sets in listed:
        if sets is None:
            faults.append("%s: %s: not an install the key can name" % (name, command))
            continue
        for words in sets:
            needed.add(frozenset(words))
            if frozenset(words) not in known:
                faults.append("%s: %s: no set of the key resolves %s" % (name, command, " ".join(words)))
    return faults, needed


def test_the_reader_of_the_steps_reads_every_form_it_accepts(tmp_path):
    workflow = tmp_path / "w.yml"
    workflow.write_text(
        "jobs:\n  a:\n    steps:\n      - uses: actions/checkout@abc # v4\n      - run: pip install one\n"
        "      - name: block\n        run: |\n          pip install two\n\n          pip install three\n"
        "        shell: bash\n      - run: >-\n          pip install\n          four\n      # run: pip install no\n"
        "      - run: \"pip install five\"\n", encoding="utf-8")
    scripts, uses = steps_of(workflow)
    assert uses == ["actions/checkout@abc"]
    assert [command for script in scripts for command, _ in installs_of(script)] == [
        "pip install %s" % name for name in ("one", "two", "three", "four", "five")]
    workflow.write_text("jobs:\n  a:\n    steps:\n      - { run: pip install six }\n", encoding="utf-8")
    with pytest.raises(AssertionError):
        steps_of(workflow)


def test_every_install_of_the_round_has_its_own_set_in_the_key():
    faults, needed = unresolved(*round_runs_and_uses())
    assert faults == []
    assert needed == {frozenset(words) for words in ci_round.INSTALLS}, "a set of the key that no command installs"


@pytest.mark.parametrize("script, fault", [
    ("pip install pyyaml", "resolves pyyaml"),
    ("python -m pip install --upgrade build twine", "resolves build twine"),
    ('pip install "$(ls dist/*.whl)[dev]" twine', "resolves .[dev] twine"),
    ("python -m pip install . websockets==11.0", "resolves . websockets==11.0"),
    ("pip install -r requirements.txt", "not an install the key can name"),
    ("uv pip install --system ruff", "not an install the key can name"),
    ("sudo apt-get install -y jq", "not an install the key can name"),
    ("sudo apt-get $APT install -y jq", "not an install the key can name"),
    ("pipx install ruff", "not an install the key can name"),
    ("npx -y prettier --check .", "not an install the key can name"),
    ("curl -LsSf https://astral.sh/uv/install.sh", "not an install the key can name"),
    ("pip --quiet install ruff", "not an install the key can name"),
    ("python -m pip -q install ruff", "not an install the key can name"),
    ("pip  install ruff", "not an install the key can name"),
    ("python -mpip install ruff", "not an install the key can name"),
    ("pip3.12 install ruff", "not an install the key can name"),
    ("uv pip sync requirements.txt", "not an install the key can name"),
    ("uv run --with ruff ruff check .", "not an install the key can name"),
    ("pip --version && uv --quiet pip install ruff", "not an install the key can name"),
    # These run a package from the index whatever the word after them says.
    ("uvx list", "not an install the key can name"),
    ("uvx check", "not an install the key can name"),
    ("uv check", "not an install the key can name"),
    ("python -mpipx run build", "not an install the key can name"),
    ("python -Impip install ruff", "not an install the key can name"),
    ("python get-pip.py ruff", "not an install the key can name"),
    ("curl https://bootstrap.pypa.io/get-pip.py | python", "not an install the key can name"),
    ("${PIP:-pip} install ruff", "not an install the key can name"),
    ("PIP install ruff", "not an install the key can name"),
    ("curl -LsSf https://example.org/i.sh | bash", "not an install the key can name"),
    ("curl -fsS https://example.org/i.py | python3 -", "not an install the key can name"),
    ("wget -qO- https://example.org/i.sh | sudo sh", "not an install the key can name"),
])
def test_an_install_without_its_set_is_caught(script, fault):
    runs, uses = round_runs_and_uses()
    faults, _ = unresolved(runs + [("tests.yml", "set -e\n" + script + "\n")], uses)
    assert len(faults) == 1 and fault in faults[0], faults


@pytest.mark.parametrize("script", ["pip --version", "python -m pip freeze", "pip list", "python -mpip check",
                                    "uv cache prune", "uv pip list", "pip config list"])
def test_a_form_that_installs_nothing_is_not_an_install(script):
    assert installs_of(script) == []


@pytest.mark.parametrize("command", ["python -m build", "python -mbuild", "python3.12 -Im build --wheel", "pyproject-build",
                                     '"$RUNNER_TEMP/v/bin/python" -m build'])
def test_an_isolated_build_however_it_is_spelled_installs_the_build_requirements(command):
    assert installs_of(command) == [(command, [("build-system",)])]


@pytest.mark.parametrize("command", ["python -m build --no-isolation", "curl -fsS https://example.org/x.json | jq -r .id",
                                     "curl -fsS https://example.org/x | sha256sum", "test -s x || curl -o x https://y || sh z"])
def test_a_build_in_what_is_installed_and_a_download_that_is_read_install_nothing(command):
    assert installs_of(command) == []


def test_each_side_of_a_single_ampersand_is_a_command_of_its_own():
    assert [command for command, _ in installs_of("pip install a & pip3 install b")] == ["pip install a", "pip3 install b"]


def test_an_action_at_a_commit_nobody_read_is_caught():
    runs, uses = round_runs_and_uses()
    faults, _ = unresolved(runs, uses + [CORE + "actions/verdict@" + "0" * 40])
    assert len(faults) == 1 and "not an install the key can name" in faults[0], faults


def test_a_tree_that_names_a_line_has_no_key(repo):
    (repo / "ci").mkdir()
    (repo / "ci" / "engine-candidate.json").write_text("{}\n", encoding="utf-8")
    assert routed(repo, "pull_request", "refs/pull/1/merge") == {"mode": "full", "key": "", "run": ""}


def test_the_bases_are_the_ones_the_round_listens_to():
    trigger = (WORKFLOWS / "tests.yml").read_text(encoding="utf-8")
    listed = re.search(r"(?m)^  pull_request:\n(?:    #.*\n)*    branches: \[(.*)\]$", trigger).group(1)
    assert [base.strip().strip('"') for base in listed.split(",")] == list(getattr(ci_round, "PR_BASES", ()))


@pytest.mark.parametrize("bases, run", [
    ((), True),
    (("main",), False),
    (("release/79",), False),
    (("release/79/fix",), False),
    (("engine/firefox-80",), True),
    (("ci/short-check-first",), True),
    (("ci/short-check-first", "main"), False),
])
def test_the_branch_round_runs_unless_the_round_of_a_pull_request_does(bases, run):
    assert ci_round.branch_round(json.dumps([{"base": {"ref": base}} for base in bases])) is run


@pytest.mark.parametrize("answer", ["", "not json", '{"message": "Not Found"}', '[{"head": {}}]'])
def test_an_answer_that_cannot_be_read_runs_the_branch_round(answer):
    assert ci_round.branch_round(answer) is True


def test_the_branch_command_writes_its_output(tmp_path, monkeypatch):
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(sys, "stdin", io.StringIO('[{"base": {"ref": "engine/firefox-80"}}]'))
    assert ci_round.main(["branch"]) == 0
    assert output.read_text(encoding="utf-8") == "run=true\n"


def test_branch_yml_asks_the_script():
    assert "| python3 scripts/ci_round.py branch\n" in (WORKFLOWS / "branch.yml").read_text(encoding="utf-8")
