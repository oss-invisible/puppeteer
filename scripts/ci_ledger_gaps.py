"""Every version the index serves for this package is recorded in PUBLISHED.json.

The publish gate refuses a hole (`invisible_core.release check --verify-index`), but it runs after the merge and only for a
version not yet published: on 2026-12-25 the entry of 77.13.0 was missing and only the publish would have said so. This is the
same comparison on every run of the line, whatever version the tree declares, so a hole is red before the publish.

    python scripts/ci_ledger_gaps.py [--project-root DIR] [--index-json-url URL]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from invisible_core import release


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--project-root", default=".")
    parser.add_argument("--index-json-url")
    options = parser.parse_args(argv)
    root = Path(options.project_root).resolve()
    name = release.resolve_project_identity(root)[0].replace("_", "-")
    # The gate's own readers: an index that does not answer and a ledger that does not load both raise, never an empty list.
    published = release._index_versions(options.index_json_url or "https://pypi.org/pypi/%s/json" % name)
    recorded = {entry["version"] for entry in release.load_ledger(root / release.LEDGER_NAME)["released"]}
    holes = sorted(set(published) - recorded)
    if holes:
        print("::error::the index serves %s %s, which %s does not record: back-fill from the artifacts the index serves"
              % (name, ", ".join(holes), release.LEDGER_NAME), file=sys.stderr)
        return 1
    print("%s records all %d versions the index serves for %s" % (release.LEDGER_NAME, len(published), name))
    return 0


if __name__ == "__main__":
    sys.exit(main())
