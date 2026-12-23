"""The judge and its lists of exceptions are read from the commit a change is compared with, not from the change.

`from_base.py <base>` writes those files of <base> over the checkout, before a part runs and before the verdict. A change to one of
them therefore counts from the round after it is merged. The one exception is the first entry: a <base> without the judge has nothing
to read, and the round says so.
"""
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
READ = ("judge.py", "rules.py", "groups.tsv")
FIRST_ENTRY = "first entry: " + ", ".join(READ) + " read from the pull request, the base has no judge"


def git(root, *args):
    return subprocess.run(["git", *args], cwd=root, capture_output=True)


def take(base: str, root: pathlib.Path) -> str:
    """Write the files of <base> into <root>/official_suite; what was done, in one line."""
    if git(root, "cat-file", "-e", base + "^{commit}").returncode:
        raise SystemExit(f"the base commit {base} is not in this checkout")
    if git(root, "cat-file", "-e", f"{base}:official_suite/judge.py").returncode:
        return FIRST_ENTRY
    for name in READ:
        got = git(root, "show", f"{base}:official_suite/{name}")
        if got.returncode:
            raise SystemExit(f"{base} has the judge and no official_suite/{name}")
        (root / "official_suite" / name).write_bytes(got.stdout)
    return f"{', '.join(READ)} read from {base}"


if __name__ == "__main__":
    print(take(sys.argv[1], HERE.parent))
