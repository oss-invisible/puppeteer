"""scripts/ci_round.py: a round is reused only on the proof of a green run of a pull request or of the queue with the same key."""
from __future__ import annotations

import importlib.util
import io
import json
import re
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


def test_what_the_jobs_install_is_in_the_key():
    wanted = ci_round.requirements((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert any(r.startswith("invisible_core==") for r in wanted)
    for name in ("pytest", "hatchling", "ruff", "build", "twine", "pip"):
        assert any(r.startswith(name) for r in wanted), name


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
    keyed = {requirement for wanted in ci_round.requirement_sets(ROOT) for requirement in wanted}
    assert pinned and pinned <= keyed, sorted(pinned - keyed)
    # A version that a shell computes is not one the key can resolve.
    assert sorted({name for name, version in tokens if not re.match(r"\d", version)}) == COMPUTED


def test_every_set_is_resolved_as_its_job_installs_it(monkeypatch):
    asked = []

    def uv(command, **kwargs):
        asked.append(Path(command[3]).read_text(encoding="utf-8").splitlines())
        return SimpleNamespace(stdout="pkg==%d\n" % len(asked))

    monkeypatch.setattr(ci_round.subprocess, "run", uv)
    monkeypatch.setattr(ci_round, "downloaded_versions", lambda: ["geoip==1"])
    found = ci_round.resolve_today(ROOT)
    assert asked == ci_round.requirement_sets(ROOT)
    assert len(asked) > 1
    assert found == sorted("pkg==%d" % number for number in range(1, len(asked) + 1)) + ["geoip==1"]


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
