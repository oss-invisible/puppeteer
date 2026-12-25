"""No job that tests downloads a package from Ubuntu's archive while it tests.

The speed of a mirror is a third party's: a part of the official suite was cancelled at its time limit while apt was still fetching, before
its first test. The packages of a run are read once by the linux-deps job (a workflow of oss-invisible/playwright), and the jobs install
them with .github/actions/linux-deps.
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
GITHUB = ROOT / ".github"
ACTION = GITHUB / "actions" / "linux-deps" / "action.yml"
READS_THE_ARCHIVE = re.compile(r"\bapt(-get)?\s|\binstall-deps\b|--with-deps")
REPOSITORY = re.compile(r"uses: oss-invisible/playwright/\.github/workflows/linux-deps\.yml@[0-9a-f]{40}\b")


def code(path):
    return [line for line in path.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#")]


def jobs(path):
    """name -> text of each job of a workflow."""
    text = "\n".join(code(path)).split("\njobs:\n", 1)[1]
    parts = re.split(r"(?m)^  ([A-Za-z0-9_-]+):\s*$", text)
    return dict(zip(parts[1::2], parts[2::2]))


def test_no_workflow_calls_apt_outside_the_repository_of_the_run():
    found = [
        f"{path.relative_to(ROOT)}: {line.strip()}"
        for path in GITHUB.rglob("*.yml")
        if path != ACTION
        for line in code(path)
        if READS_THE_ARCHIVE.search(line)
    ]
    assert not found, found


def test_the_install_step_reads_only_the_files_of_the_run():
    calls = [line.strip() for line in code(ACTION) if "apt-get" in line]
    assert calls
    assert all(line.startswith("sudo apt-get $APT ") for line in calls), calls
    assert all("--no-download" in line for line in calls if " install " in line), calls
    options = [line.strip() for line in code(ACTION) if line.strip().startswith("APT=")]
    assert len(options) == 1, options
    for option in ("SourceList=/tmp/linux-deps-apt/sources.list", "SourceParts=/tmp/linux-deps-apt/parts", "State::Lists=/tmp/linux-deps-apt/lists"):
        assert option in options[0], option
    sources = [line for line in code(ACTION) if "sources.list" in line and "tee" in line]
    assert len(sources) == 1 and '"deb [trusted=yes] file:/tmp/linux-deps ./"' in sources[0], sources


def test_every_job_that_installs_them_waits_for_the_job_that_made_them():
    users = 0
    for path in (GITHUB / "workflows").glob("*.yml"):
        found = jobs(path)
        makers = [name for name, body in found.items() if REPOSITORY.search(body)]
        for name, body in found.items():
            if "uses: ./.github/actions/linux-deps" not in body:
                continue
            users += 1
            asked = re.search(r"artifact: \$\{\{ needs\.([A-Za-z0-9_-]+)\.outputs\.artifact \}\}", body)
            assert asked and asked[1] in makers, (path.name, name)
            needs = re.search(r"(?m)^    needs: (.*)$", body)
            assert needs and asked[1] in re.findall(r"[A-Za-z0-9_-]+", needs[1]), (path.name, name)
    assert users >= 3, users


def test_the_e2e_job_is_red_and_not_skipped_when_the_packages_job_fails():
    # publish.yml takes this workflow's answer from scripts/e2e_is_green.py, where a red leg says what failed and a skipped one does not.
    body = jobs(GITHUB / "workflows" / "e2e.yml")["e2e"]
    assert "if: ${{ (!cancelled() || needs.linux-deps.result != 'success') && needs.core-on-index.outputs.available == 'true' }}" in body
    first = body.split("    steps:\n", 1)[1].split("\n      - ")[0]
    assert "if: always() && needs.linux-deps.result != 'success'" in first and "exit 1" in first, first
