"""The route of a round of tests.yml: the key of what would be judged, and whether a green run already judged it.

The key is one hash of everything that decides a verdict: the tree, the judge of the official suite at the commit the change
is compared with (official_suite/from_base.py reads it from there), the image of every runner label the round runs on, the
versions the index serves today for what the jobs install, and the release of the GeoIP database, which the core downloads
at run time. Every install command of the round is resolved on its own, for every platform from the lowest Python of the
package (`uv pip compile --universal`), so a dependency that only Windows or only one Python installs is in the key. A part
that is unknown gives no key, and so does a tree that names a line of the engine (ci/engine-candidate.json): its jobs
install wheels the key cannot read. Two declared limits: the Ubuntu packages of linux-deps are not in the key, and GitHub can roll out two builds of the same
image within a round, of which the key reads one. The install as a user, from the index, is never reused.

The gate of a green pull request run, or of a merge queue run, uploads the artifact `round-key-<key>`. A push of main and a
queue entry look for it, and only a run of .github/workflows/tests.yml of this repository (never of a fork), of a pull request
or of the queue, concluded with success, proves anything. Then the mode is `reuse` and no suite runs again. A round started by
hand, a round of a line of the engine and anything that cannot be computed or asked is `full`: the answer to a doubt is to run.

    python scripts/ci_round.py           writes mode, key and run to GITHUB_OUTPUT
    python scripts/ci_round.py branch    reads the open pull requests of a branch (GitHub's list, on stdin) and writes
                                         run=false when tests.yml judges the commit in one of them
"""
import base64
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARTIFACT = "round-key-"
WORKFLOW = ".github/workflows/tests.yml"
PROVING_EVENTS = ("pull_request", "merge_group")
# What judges the official suite, read at the commit the change is compared with.
JUDGE = "official_suite"
# The runner labels of the jobs of the round, tests.yml and what it calls. The `images` job of tests.yml reports the image of
# each; test_ci_round.py holds the labels of the workflows, that matrix and this list equal.
LABELS = ("ubuntu-24.04", "ubuntu-latest", "windows-2025", "windows-latest")
# The bases tests.yml runs a pull request for (on.pull_request.branches).
PR_BASES = ("main", "release/**")
# The tool that resolves the packages (the step of the job `route` installs this version).
UV = "uv==0.14.0"
# One set for every way a job of the round installs from the index, worded as the command words it. Each set is resolved on
# its own: resolved together, a constraint of one (the dev extra) holds a package back and the key misses the version
# another command gets. tests/test_ci_round.py reads the workflows and refuses a command with no set.
INSTALLS = (
    (UV,),
    ("pip",),
    (".[dev]",),                  # the unit and e2e jobs
    (".[dev]", "ruff"),           # the short check
    ("build-system",),            # the isolated environment that builds the tree: `python -m build`, an editable install
    ("pip", "pytest"),            # the harness of the install as a user
    ("pytest==9.1.1", "pytest-timeout==2.4.0", "tornado==6.1", "syncer==1.3.0"),  # the imports of the official suite
    ("pyppeteer==1.0.2",),        # its stock side
    (".", "websockets==10.4"),    # our side
    ("playwright",),              # the jobs that read the names of the Ubuntu packages, at the pin of the wrapper
    ("pyyaml==6.0.3",),           # the workflow-rules action
    ("cryptography>=42",),        # the jobs that make the laboratory key: the key maker signs with it
)
# What hatchling asks for on top of the build requirements of pyproject.toml, for an editable install.
EDITABLE = "editables~=0.3"
# The pin of the wrapper's Playwright, read at each commit of the wrapper that the workflows name.
WRAPPER_PIN = "repos/oss-invisible/playwright/contents/scripts/playwright_pin.txt?ref=%s"
WRAPPER_REF = r"(?:playwright_wrapper_ref:|repository: oss-invisible/playwright\s+ref:) ([0-9a-f]{40})"
# The pointer of an engine line: the wheels it names are installed, and their dependencies are not those of this tree.
POINTER = "ci/engine-candidate.json"
# The lowest Python of the package: a universal resolution then covers every platform and every later Python.
PYTHON = "3.11"
# Downloaded at run time, not from the index: the latest release is the one a job gets.
GEOIP_RELEASE = "repos/daijro/geoip-all-in-one/releases/latest"


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()


def judge_of(commit, root=ROOT):
    """The git object of the judge at `commit`, "absent" when that commit has none. A commit the checkout does not have raises."""
    _git(root, "cat-file", "-e", commit + "^{commit}")
    try:
        return _git(root, "rev-parse", "--verify", "--quiet", "%s:%s" % (commit, JUDGE))
    except subprocess.CalledProcessError:
        return "absent"


def requirement_sets(root, pins):
    """{the words of the command: what it asks the index for}, one for every set of INSTALLS. `pins` is judge_pins()."""
    data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    project = data["project"]
    of_tree = {".": project.get("dependencies", [])}
    of_tree[".[dev]"] = [*of_tree["."], *project.get("optional-dependencies", {}).get("dev", [])]
    of_tree["build-system"] = [*data.get("build-system", {}).get("requires", []), EDITABLE]
    sets = {}
    for words in INSTALLS:
        if words == ("playwright",):
            sets.update({pin: [pin] for pin in pins})  # two commits of the wrapper may pin two versions
        else:
            sets[" ".join(words)] = [requirement for word in words for requirement in of_tree.get(word, [word])]
    return sets


def compile_with_uv(reqs, run=subprocess.run):
    """`name==version ; marker` for every platform and Python the round can run on."""
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "requirements.in"
        source.write_text("\n".join(reqs) + "\n", encoding="utf-8")
        done = run(["uv", "pip", "compile", str(source), "--universal", "--python-version", PYTHON, "--no-header", "--no-annotate"],
                   capture_output=True, text=True, check=True, timeout=300)
    lines = [line.strip() for line in done.stdout.splitlines() if "==" in line and not line.lstrip().startswith("#")]
    if not lines:
        raise ValueError("uv pip compile named no package")
    return lines


def gh_api(path):
    done = subprocess.run(["gh", "api", path], check=True, capture_output=True, text=True, encoding="utf-8", timeout=60)
    return json.loads(done.stdout)


def downloaded_versions(api=gh_api):
    """The versions of what the jobs download outside the index. An empty answer raises."""
    geoip = api(GEOIP_RELEASE)["tag_name"]
    if not geoip:
        raise ValueError("no version for the GeoIP database")
    return ["geoip==%s" % geoip]


def judge_pins(root, api=gh_api):
    """`playwright==<pin>` of every commit of the wrapper the workflows name. A commit or a pin that cannot be read raises."""
    workflows = sorted((root / ".github" / "workflows").glob("*.yml"))
    refs = {ref for path in workflows for ref in re.findall(WRAPPER_REF, path.read_text(encoding="utf-8"))}
    pins = {base64.b64decode(api(WRAPPER_PIN % ref)["content"]).decode("utf-8").strip() for ref in sorted(refs)}
    if not pins or not all(pins):
        raise ValueError("no Playwright pin of the wrapper")
    return ["playwright==%s" % pin for pin in sorted(pins)]


def resolve_today(root=ROOT):
    sets = requirement_sets(root, judge_pins(root))
    versions = ["%s: %s" % (name, line) for name, wanted in sets.items() for line in compile_with_uv(wanted, subprocess.run)]
    versions += downloaded_versions()
    print("in the key:\n" + "\n".join(versions))
    return versions


def key_of(tree, judge, images, versions):
    """One hash over everything that decides a verdict. A part that is unknown gives no key ("")."""
    if not tree or not judge or not images or not all(images.values()) or not versions:
        return ""
    parts = {"tree": tree, "judge": judge, "images": images, "versions": versions}
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode("utf-8")).hexdigest()


def prove(repo, key, api=gh_api):
    """The id of a green run of a pull request or of the queue that judged `key`, or None."""
    listed = api("repos/%s/actions/artifacts?name=%s%s&per_page=30" % (repo, ARTIFACT, key))
    for artifact in listed.get("artifacts", []):
        origin = artifact.get("workflow_run") or {}
        if artifact.get("expired") or not origin.get("id") or origin.get("head_repository_id") != origin.get("repository_id"):
            continue
        run = api("repos/%s/actions/runs/%d" % (repo, origin["id"]))
        if (str(run.get("path", "")).split("@")[0] == WORKFLOW and run.get("event") in PROVING_EVENTS
                and run.get("conclusion") == "success" and (run.get("head_repository") or {}).get("full_name") == repo):
            return run["id"]
    return None


def always_full(event, ref):
    """The rounds that neither leave a key nor reuse one."""
    return event == "workflow_dispatch" or ref.startswith("refs/heads/engine/")


def may_reuse(event, ref):
    return event == "merge_group" or (event == "push" and ref == "refs/heads/main")


def route(env, root=ROOT, api=gh_api, resolve=resolve_today):
    """-> {mode, key, run} of the round described by the environment of the job."""
    event, ref = env["EVENT"], env["REF"]
    found = {"mode": "full", "key": "", "run": ""}
    if always_full(event, ref) or (Path(root) / POINTER).exists():
        return found
    try:
        given = json.loads(env.get("IMAGES") or "{}")
        # An output name holds no dot: ubuntu-24.04 reports as ubuntu-24_04.
        images = {label: given.get(label.replace(".", "_"), "") for label in LABELS}
        found["key"] = key_of(_git(root, "rev-parse", "HEAD^{tree}"), judge_of(env["BASE"], root), images, resolve(root))
        proof = prove(env["REPO"], found["key"], api) if found["key"] and may_reuse(event, ref) else None
    except (subprocess.SubprocessError, OSError, ValueError, KeyError) as exc:
        print("the key or its proof could not be computed, so the round runs: %s: %s" % (type(exc).__name__, exc))
        return found
    if proof:
        found.update(mode="reuse", run=str(proof))
    return found


def a_pull_request_judges(pulls):
    """Whether tests.yml runs for one of these open pull requests of a branch."""
    return any(fnmatch.fnmatchcase(pull["base"]["ref"], base) for pull in pulls for base in PR_BASES)


def branch_round(answer):
    """Whether a push to a branch has to run the short check: no open pull request of the branch is judged by tests.yml, or
    GitHub's answer cannot be read."""
    try:
        return not a_pull_request_judges(json.loads(answer))
    except (ValueError, KeyError, TypeError):
        return True


def append_to(variable, text):
    if os.environ.get(variable):
        with open(os.environ[variable], "a", encoding="utf-8") as fh:
            fh.write(text)


def main(argv=None):
    if (sys.argv[1:] if argv is None else argv) == ["branch"]:
        run = branch_round(sys.stdin.read())
        sys.stdout.write("run=%s\n" % ("true" if run else "false"))
        append_to("GITHUB_OUTPUT", "run=%s\n" % ("true" if run else "false"))
        if not run:
            append_to("GITHUB_STEP_SUMMARY", "an open pull request runs this commit: nothing to run here\n")
        return 0
    found = route(os.environ)
    lines = "".join("%s=%s\n" % item for item in found.items())
    sys.stdout.write(lines)
    append_to("GITHUB_OUTPUT", lines)
    said = ("reused: the verdict of run %s, which judged the same key" % found["run"]) if found["mode"] == "reuse" else (
        "executed: the whole round")
    append_to("GITHUB_STEP_SUMMARY", "%s\n\nkey `%s`\n" % (said, found["key"] or "none"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
