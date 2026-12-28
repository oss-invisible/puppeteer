"""What the index and GitHub judge on the day of a publication, asked for the dry run of publish.yml without publishing anything.

    python scripts/publish_rehearsal.py package dist --version 1.2.3 [--replay]
    python scripts/publish_rehearsal.py rules --repo owner/name --version 1.2.3 --sha <commit> [--replay]
    python scripts/publish_rehearsal.py outside

``package`` reads the two files as the index will: their names, their size, the metadata inside them, and whether the version is free.
``rules`` reads, with ``gh api`` and only reading, the rulesets that will judge the tag and the branches the ``pypi`` environment admits.
``outside`` prints what a dry run cannot try. ``--replay`` walks the road of a version that is already out: it must be on the index and tagged.

Standard library only, plus ``trove_classifiers`` (the list the index itself validates against) for ``package``. Exit 0, or 1 with every problem."""
from __future__ import annotations

import argparse
import email.parser
import fnmatch
import json
import os
import re
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

PROJECT = "invisible-puppeteer"
ENVIRONMENT = "pypi"
# The limit of the index for one file of a project that has not asked for more.
SIZE_LIMIT = 100 * 1024 * 1024

# What a dry run does not try, each with its reason and how long it usually takes. The test of the two roads holds every step that exists only in the
# publication to one of these.
NOT_REHEARSED: dict[str, tuple[str, str]] = {
    "upload": ("the index takes the files: the trusted publisher and the wait until the index serves the version run only after a real upload. An "
               "approval of the environment, if one is added, is also waited for only then",
               "under a minute; the job waits up to 10 minutes for a slow index"),
    "record": ("PUBLISHED.json takes the version: the commit of the record, its push to a branch of its own and the start of user-install run only then",
               "a few minutes"),
    "tag": ("GitHub creates the tag: its rules are read here, the creation is not tried", "seconds"),
    "release": ("GitHub creates the release with the signed files", "seconds"),
}

# Rules of a tag ruleset that cannot stop the creation of a new tag.
_HARMLESS = ("deletion", "update", "non_fast_forward")


# ----------------------------------------------------------------------------------------------- the package


def _metadata(path: Path) -> email.message.Message:
    """The metadata inside a wheel (`*.dist-info/METADATA`) or a source archive (`<name>-<version>/PKG-INFO`)."""
    if path.name.endswith(".whl"):
        with zipfile.ZipFile(path) as archive:
            member = next((n for n in archive.namelist() if n.count("/") == 1 and n.endswith(".dist-info/METADATA")), None)
            data = archive.read(member) if member else b""
    else:
        with tarfile.open(path, "r:gz") as archive:
            member = next((m for m in archive.getmembers() if m.name.count("/") == 1 and m.name.endswith("/PKG-INFO")), None)
            data = archive.extractfile(member).read() if member else b""
    return email.parser.BytesParser().parsebytes(data, headersonly=True)


def package_problems(dist: Path, version: str, classifiers: set[str]) -> list[str]:
    """Why the index would refuse the two files of `dist` as `version`; empty when nothing in them says so."""
    stem = PROJECT.replace("-", "_")
    wanted = {f"{stem}-{version}-py3-none-any.whl", f"{stem}-{version}.tar.gz"}
    found = {p.name for p in dist.iterdir() if p.is_file()}
    if found != wanted:
        return [f"the files to upload are {sorted(found)}, and the index takes {sorted(wanted)}"]
    out = []
    for name in sorted(wanted):
        path = dist / name
        if path.stat().st_size > SIZE_LIMIT:
            out.append(f"{name} is {path.stat().st_size} bytes, over the {SIZE_LIMIT} the index takes")
        meta = _metadata(path)
        declared = re.sub(r"[-_.]+", "-", meta.get("Name", "")).lower()
        if declared != PROJECT:
            out.append(f"{name}: the metadata names the project {meta.get('Name')!r}")
        if meta.get("Version") != version:
            out.append(f"{name}: the metadata declares version {meta.get('Version')!r}, not {version}")
        out += [f"{name}: the index refuses a dependency given by URL: {r}" for r in meta.get_all("Requires-Dist", []) if "@" in r.split(";")[0]]
        out += [f"{name}: the index does not know the classifier {c!r}" for c in meta.get_all("Classifier", []) if c not in classifiers]
    return out


def version_on_index(version: str, tries: int = 5, pause: float = 15.0) -> bool:
    url = f"https://pypi.org/pypi/{PROJECT}/{version}/json"
    for left in range(tries - 1, -1, -1):
        try:
            with urllib.request.urlopen(url, timeout=60):
                return True
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return False
            failed = f"HTTP {error.code}"
        except (urllib.error.URLError, TimeoutError) as error:
            failed = str(error)
        if left:
            time.sleep(pause)
    raise RuntimeError(f"the index did not answer for {version} ({failed}): neither present nor absent")


def free_problems(on_index: bool, version: str, replay: bool) -> list[str]:
    if replay:
        return [] if on_index else [f"{version} is replayed as a version already out, and the index does not have it"]
    return [f"{version} is already on the index: a publication of this tree would upload nothing"] if on_index else []


# ----------------------------------------------------------------------------------------------- the rules of GitHub


def _ref_matches(ref: str, patterns: list[str]) -> bool:
    return any(p == "~ALL" or fnmatch.fnmatchcase(ref, p) for p in patterns)


def _pattern_holds(parameters: dict, value: str) -> bool:
    operator, pattern = parameters.get("operator"), parameters.get("pattern", "")
    match = {"starts_with": value.startswith(pattern), "ends_with": value.endswith(pattern), "contains": pattern in value}
    held = bool(re.search(pattern, value)) if operator == "regex" else match[operator]
    return held != bool(parameters.get("negate"))


def tag_rule_problems(rulesets: list[dict], tag: str, commit: dict) -> list[str]:
    """Why GitHub would refuse to create `tag` on `commit` (as `GET git/commits/<sha>` answers it)."""
    ref = f"refs/tags/{tag}"
    applying = []
    for ruleset in rulesets:
        names = (ruleset.get("conditions") or {}).get("ref_name") or {}
        if (ruleset.get("target") == "tag" and ruleset.get("enforcement") == "active"
                and _ref_matches(ref, names.get("include", [])) and not _ref_matches(ref, names.get("exclude", []))):
            applying.append(ruleset)
    if not applying:
        return [f"no active tag ruleset was read for {tag}: either this token cannot read them or the tags are not protected"]
    judged = {"tag_name_pattern": tag, "commit_author_email_pattern": (commit.get("author") or {}).get("email", ""),
              "committer_email_pattern": (commit.get("committer") or {}).get("email", ""), "commit_message_pattern": commit.get("message", "")}
    out = []
    for ruleset in applying:
        where = f"ruleset {ruleset.get('id')} ({ruleset.get('name')})"
        for rule in ruleset.get("rules", []):
            kind, parameters = rule.get("type"), rule.get("parameters") or {}
            if kind in _HARMLESS:
                continue
            if kind == "required_signatures":
                if not (commit.get("verification") or {}).get("verified"):
                    out.append(f"{where} asks for a signed commit")
            elif kind == "creation":
                out.append(f"{where} restricts who creates {tag}")
            elif kind in judged:
                if not _pattern_holds(parameters, judged[kind]):
                    out.append(f"{where}: {kind} {parameters.get('operator')} {parameters.get('pattern')!r} does not admit {judged[kind]!r}")
            else:
                out.append(f"{where} has a rule this dry run cannot judge: {kind}")
    return out


def environment_findings(environment: dict | None, policies: list[dict], branch: str) -> tuple[list[str], list[str]]:
    """(why the `pypi` environment would not admit a run on `branch`, what the upload will wait for there)."""
    if environment is None:
        return [f"the environment {ENVIRONMENT!r} could not be read"], []
    out, waits = [], []
    admitted = environment.get("deployment_branch_policy")
    if admitted and admitted.get("custom_branch_policies"):
        if not any(p.get("type", "branch") == "branch" and fnmatch.fnmatchcase(branch, p.get("name", "")) for p in policies):
            out.append(f"the environment {ENVIRONMENT!r} does not admit the branch {branch}: it admits {[p.get('name') for p in policies]}")
    elif admitted and admitted.get("protected_branches"):
        out.append(f"the environment {ENVIRONMENT!r} admits protected branches only, which this dry run cannot judge for {branch}")
    for rule in environment.get("protection_rules", []):
        if rule.get("type") == "required_reviewers":
            waits.append("the upload waits for a person to approve it")
        elif rule.get("type") == "wait_timer":
            waits.append(f"the upload waits {rule.get('wait_timer')} minutes before it starts")
    return out, waits


def gh(path: str):
    """The JSON GitHub answers to a GET, or None for a 404."""
    for left in (2, 1, 0):
        done = subprocess.run(["gh", "api", path], capture_output=True, text=True, encoding="utf-8", timeout=120)
        if done.returncode == 0:
            return json.loads(done.stdout)
        if "HTTP 404" in done.stderr:
            return None
        if left:
            time.sleep(15)
    raise RuntimeError(f"gh api {path}: {done.stderr.strip()}")


def rules_findings(repo: str, version: str, sha: str, replay: bool, api=gh) -> tuple[list[str], list[str]]:
    tag, branch = f"v{version}", f"release/{version.split('.')[0]}.x"
    listed = api(f"repos/{repo}/rulesets?includes_parents=true&targets=tag&per_page=100") or []
    rulesets = [r for r in (api(f"repos/{repo}/rulesets/{entry['id']}?includes_parents=true") for entry in listed) if r]
    commit = api(f"repos/{repo}/git/commits/{sha}")
    out = [f"the commit {sha} could not be read"] if commit is None else tag_rule_problems(rulesets, tag, commit)
    existing = [what for what, path in (("tag", f"repos/{repo}/git/ref/tags/{tag}"), ("release", f"repos/{repo}/releases/tags/{tag}"))
                if api(path) is not None]
    if replay and len(existing) != 2:
        out.append(f"{tag} is replayed as a version already out, and it has only {existing or 'neither a tag nor a release'}")
    elif not replay and existing:
        out.append(f"{tag} already exists ({', '.join(existing)}): it would not be created again")
    environment = api(f"repos/{repo}/environments/{ENVIRONMENT}")
    policies = []
    if environment and (environment.get("deployment_branch_policy") or {}).get("custom_branch_policies"):
        policies = (api(f"repos/{repo}/environments/{ENVIRONMENT}/deployment-branch-policies?per_page=100") or {}).get("branch_policies", [])
    refused, waits = environment_findings(environment, policies, branch)
    return out + refused, waits


# ----------------------------------------------------------------------------------------------- the command line


def outside() -> str:
    rows = [f"- **{what}**: {reason} (usually {usual})." for what, (reason, usual) in NOT_REHEARSED.items()]
    return "\n".join(["Not tried by this dry run:", *rows])


def _say(text: str) -> None:
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(text + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    package = commands.add_parser("package")
    package.add_argument("dist", type=Path)
    rules = commands.add_parser("rules")
    rules.add_argument("--repo", required=True)
    rules.add_argument("--sha", required=True)
    for command in (package, rules):
        command.add_argument("--version", required=True)
        command.add_argument("--replay", action="store_true")
    commands.add_parser("outside")
    args = parser.parse_args(argv)

    if args.command == "outside":
        _say(outside())
        return 0
    notes: list[str] = []
    if args.command == "package":
        from trove_classifiers import classifiers

        problems = package_problems(args.dist, args.version, set(classifiers))
        problems += free_problems(version_on_index(args.version), args.version, args.replay)
    else:
        problems, notes = rules_findings(args.repo, args.version, args.sha, args.replay)
    for note in notes:
        _say(f"::notice::{note}")
    for problem in problems:
        _say(f"::error::{problem}")
    if not problems:
        _say(f"{args.command}: nothing would refuse version {args.version}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
