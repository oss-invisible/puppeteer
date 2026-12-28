"""The workflows that open the engine pass the laboratory secret, and no other job does.

A browser of this version starts only with a key. The rule is ``invisible_core.testing.workflows``; the lists are of the
jobs of this repository.
"""
from __future__ import annotations

import importlib.util
import pathlib
import re
import subprocess

from invisible_core.testing import workflows

ROOT = pathlib.Path(__file__).resolve().parents[1]
OPENS = {"e2e.yml": ["e2e", "job-object"], "official-suite.yml": ["part"]}
#: The test of this job makes the key of the browser it drives.
OWN_KEY = {"user-install.yml": ["install"]}
#: The jobs whose text reads like a start and open no command channel: the key is not theirs.
CLOSED = {
    "core-on-index.yml": {"probe": "asks the index for the pinned core: no engine"},
    "short.yml": {"short": "reads the text of the tree and runs the changed tests with the e2e ones deselected: no engine"},
    "tests.yml": {
        "unit": "`-m 'not slow and not e2e'`, fake transports: no engine",
        "gate": "the verdict of the other jobs: no engine",
    },
}


def test_every_job_that_opens_the_engine_passes_the_key_and_no_other():
    assert workflows.problems(ROOT / ".github" / "workflows", opens=OPENS, own_key=OWN_KEY, closed=CLOSED) == []


#: The one step that makes the key from the secret, and does nothing else: what installs, fetches or drives a browser
#: runs without the secret and finds the key in ``INVISIBLE_TRACKING_DIR``.
KEY_MAKER = [
    "env:",
    "TRACKING_LAB_KEY: ${{ secrets.TRACKING_LAB_KEY }}",
    'run: python -m invisible_core.testing.tracking "$RUNNER_TEMP/tracking-key" >> "$GITHUB_ENV"',
]
#: The one other step that sees it: it runs this test and nothing else, and the test takes the secret out of every
#: program it starts except the key maker.
THE_OWN_KEY_TEST = ("user-install.yml", "install")
ITS_COMMANDS = re.compile(
    r'set -o pipefail(\s+#.*)?|if \[ "\$\{\{ runner\.os \}\}" = "Linux" \]; then|else|fi'
    r'|(xvfb-run -a )?python -m pytest tests/test_user_install_e2e\.py [^;&|`$]*\| tee [\w.-]+')


def _runs_the_own_key_test_only(step):
    if "\n        run: |\n" not in step:
        return False
    commands = [line.strip() for line in step.split("\n        run: |\n", 1)[1].replace("\\\n", " ").splitlines()]
    commands = [line for line in commands if line]
    return (any("tests/test_user_install_e2e.py" in line for line in commands)
            and all(ITS_COMMANDS.fullmatch(line) for line in commands))


def also_seen(folder):
    """The workflows of ``folder`` where something besides the key maker can read the laboratory secret."""
    out = []
    for path in sorted(folder.glob("*.y*ml")):
        lines = [line for line in path.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#")]
        text = "\n".join(lines)
        accepted = 0
        for job, body in workflows.jobs(text).items():
            head, *steps = re.split(r"(?m)^(?=      - )", "\n".join(body) + "\n")
            if not steps:  # a call of another workflow: ``workflows.problems`` reads what it passes
                accepted += head.count("secrets.TRACKING_LAB_KEY")
            for step in steps:
                written = [line.strip() for line in step.splitlines()
                           if line.strip() and not line.strip().startswith(("- name:", "shell:", "if:"))]
                if written == KEY_MAKER or ((path.name, job) == THE_OWN_KEY_TEST and _runs_the_own_key_test_only(step)):
                    accepted += step.count("secrets.TRACKING_LAB_KEY")
        if text.count("secrets.TRACKING_LAB_KEY") != accepted:
            out.append("%s: the secret is in the reach of more than the key maker" % path.name)
        if re.search(r"toJSON\(\s*secrets\s*\)|secrets\[", text):
            out.append("%s: a secret is read by an expression nobody can follow" % path.name)
    return out


def test_only_the_key_maker_sees_the_secret():
    assert also_seen(ROOT / ".github" / "workflows") == []


def test_a_secret_somebody_else_can_read_is_found(tmp_path):
    name = "      - name: %s\n"
    env = "        env:\n          TRACKING_LAB_KEY: ${{ secrets.TRACKING_LAB_KEY }}\n"
    maker = name % "key" + env + "        run: python -m invisible_core.testing.tracking \"$RUNNER_TEMP/tracking-key\" >> \"$GITHUB_ENV\"\n"
    good = "jobs:\n  e2e:\n    steps:\n" + maker
    path = tmp_path / "ci.yml"
    path.write_text(good, encoding="utf-8")
    assert also_seen(tmp_path) == []
    for bad in (
        good + name % "install" + env + "        run: pip install -e .\n",
        good + name % "fetch and drive" + env + "        run: |\n          invisible-playwright fetch\n          pytest -m e2e\n",
        good.replace("        run: python -m", "        run: |\n          pip install cryptography\n          python -m"),
        good.replace("    steps:\n", "    env:\n      TRACKING_LAB_KEY: ${{ secrets.TRACKING_LAB_KEY }}\n    steps:\n"),
        "env:\n  OTHER: ${{ secrets.TRACKING_LAB_KEY }}\n" + good,
        good + name % "all of them" + "        env:\n          ALL: ${{ toJSON(secrets) }}\n        run: env\n",
    ):
        path.write_text(bad, encoding="utf-8")
        assert also_seen(tmp_path) != [], bad


def test_the_step_of_the_own_key_test_runs_nothing_else(tmp_path):
    head = ("jobs:\n  install:\n    steps:\n      - name: the user path\n        env:\n"
            "          TRACKING_LAB_KEY: ${{ secrets.TRACKING_LAB_KEY }}\n        run: |\n")
    run = "          python -m pytest tests/test_user_install_e2e.py -m e2e -v | tee report.txt\n"
    path = tmp_path / "user-install.yml"
    path.write_text(head + run, encoding="utf-8")
    assert also_seen(tmp_path) == []
    for bad in (
        head + "          pip install pytest\n" + run,
        head + run + "          invisible-selenium fetch\n",
        head + run.replace("| tee report.txt", "; env | tee report.txt"),
        head + "          python -m pytest tests -v | tee report.txt\n",
    ):
        path.write_text(bad, encoding="utf-8")
        assert also_seen(tmp_path) != [], bad


def _user_install_test():
    spec = importlib.util.spec_from_file_location("the_user_install_test", ROOT / "tests" / "test_user_install_e2e.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_user_install_test_hands_the_secret_to_the_key_maker_alone(monkeypatch):
    module = _user_install_test()
    seen = []

    def run(command, *, env, **_):
        seen.append((command, env.get("TRACKING_LAB_KEY")))
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setenv("TRACKING_LAB_KEY", "not-a-secret")
    monkeypatch.setattr(module.subprocess, "run", run)
    module._run(["uv", "add", "a-package"])
    module._run(["python", "-c", "pass"], env={"TRACKING_LAB_KEY": "not-a-secret"})
    module._make_key("python", "folder")
    assert [secret for _, secret in seen] == [None, None, "not-a-secret"]
    assert seen[-1][0][1:3] == ["-m", "invisible_core.testing.tracking"]
