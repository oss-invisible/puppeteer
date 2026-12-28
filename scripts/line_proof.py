"""Is the tree of this commit proved on a line of the engine? publish.yml uploads only files that a green push of an
`engine/firefox-*` branch built from the same tree, so a run of publish.yml started without that proof is red.

    python scripts/line_proof.py [commit]     writes run=<id> (empty when there is none) to GITHUB_OUTPUT

It asks the runs of tests.yml, as publish.yml does. A question that cannot be asked is an error, not a "no".
"""
import json
import os
import subprocess
import sys

LINES = "engine/firefox-"


def gh_api(path):
    done = subprocess.run(["gh", "api", path], check=True, capture_output=True, text=True, encoding="utf-8", timeout=60)
    return json.loads(done.stdout)


def proving_run(repo, tree, api=gh_api):
    """The id of the newest green push run of a line whose head commit has `tree`, or None."""
    listed = api("repos/%s/actions/workflows/tests.yml/runs?event=push&status=success&per_page=100" % repo)
    for run in listed["workflow_runs"]:
        if run["head_branch"].startswith(LINES) and run["head_commit"]["tree_id"] == tree:
            return run["id"]
    return None


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    commit = argv[0] if argv else "HEAD"
    tree = subprocess.run(["git", "rev-parse", commit + "^{tree}"], check=True, capture_output=True, text=True).stdout.strip()
    run = proving_run(os.environ["GITHUB_REPOSITORY"], tree)
    print("run %s of tests.yml proved tree %s on a line of the engine" % (run, tree) if run else
          "::notice::no green run of tests.yml on a line of the engine has the tree %s: publish.yml is not started" % tree)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            fh.write("run=%s\n" % (run or ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
