"""`ci/engine-candidate.json` points an engine line at the files of runs that expire: it leaves with the publication."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
POINTER = ROOT / "ci" / "engine-candidate.json"


def test_the_engine_pointer_is_gone_once_the_version_is_published():
    project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    version = re.search(r'(?m)^version = "([^"]+)"', project).group(1)
    published = {e["version"] for e in json.loads((ROOT / "PUBLISHED.json").read_text(encoding="utf-8"))["released"]}
    assert not (POINTER.exists() and version in published), (
        f"{version} is published and {POINTER.name} is still here: the next change removes it")
