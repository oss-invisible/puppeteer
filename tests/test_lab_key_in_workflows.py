"""The workflows that open the engine pass the laboratory secret, and no other job does.

A browser of this version starts only with a key. The rule is ``invisible_core.testing.workflows``; the lists are of the
jobs of this repository.
"""
from __future__ import annotations

import pathlib

from invisible_core.testing import workflows

ROOT = pathlib.Path(__file__).resolve().parents[1]
OPENS = {"e2e.yml": ["e2e", "job-object"], "official-suite.yml": ["part"]}
#: The test of this job makes the key of the browser it drives.
OWN_KEY = {"user-install.yml": ["install"]}
_TEXT = "reads the text of the tree: no engine"
#: The jobs whose text reads like a start and open no command channel: the key is not theirs.
CLOSED = {
    "core-on-index.yml": {"probe": "asks the index for the pinned core: no engine"},
    "tests.yml": {
        "english": _TEXT,
        "claims": _TEXT,
        "way-in": _TEXT,
        "install-job": _TEXT,
        "unit": "`-m 'not slow and not e2e'`, fake transports: no engine",
        "gate": "the verdict of the other jobs: no engine",
    },
}


def test_every_job_that_opens_the_engine_passes_the_key_and_no_other():
    assert workflows.problems(ROOT / ".github" / "workflows", opens=OPENS, own_key=OWN_KEY, closed=CLOSED) == []
