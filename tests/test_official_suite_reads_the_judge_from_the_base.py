"""The official suite judges a change with the judge and the lists of exceptions of the base, never with the ones the change carries."""
import importlib.util
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("from_base", ROOT / "official_suite" / "from_base.py")
from_base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(from_base)


def _commit(root, files):
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    who = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.autocrlf=false"]
    for args in (["add", "-A"], ["commit", "-q", "--allow-empty", "-m", "x"]):
        subprocess.run(["git", *who, *args], cwd=root, check=True)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def _repo(root):
    subprocess.run(["git", "init", "-q", str(root)], check=True)


def test_the_judge_of_the_base_replaces_the_one_of_the_change(tmp_path):
    _repo(tmp_path)
    base = _commit(tmp_path, {f"official_suite/{name}": "base\n" for name in from_base.READ})
    _commit(tmp_path, {f"official_suite/{name}": "change\n" for name in from_base.READ})
    assert from_base.take(base, tmp_path) == f"judge.py, rules.py, groups.tsv read from {base}"
    assert [(tmp_path / "official_suite" / name).read_text() for name in from_base.READ] == ["base\n"] * 3


def test_the_first_entry_is_said_in_clear(tmp_path):
    _repo(tmp_path)
    base = _commit(tmp_path, {"README.md": "no suite yet\n"})
    _commit(tmp_path, {f"official_suite/{name}": "change\n" for name in from_base.READ})
    assert from_base.take(base, tmp_path) == from_base.FIRST_ENTRY
    assert (tmp_path / "official_suite" / "judge.py").read_text() == "change\n"


def test_both_jobs_that_use_the_judge_take_it_from_the_base_first():
    workflow = (ROOT / ".github" / "workflows" / "official-suite.yml").read_text(encoding="utf-8")
    jobs = workflow[workflow.index("\n  part:"):]
    part, verdict = jobs.split("\n  verdict:")
    for job, use in ((part, "official_suite/run.py"), (verdict, "official_suite/judge.py judge")):
        assert job.index('python official_suite/from_base.py "$BASE"') < job.index(use)
