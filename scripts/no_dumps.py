"""A run of a public repository never uploads a dump: a minidump holds the environment of its process, and with it the secrets of the job.

    python -I no_dumps.py <folder of the workflows>          prints the upload steps that could take a dump, exit 1 when there is one
    python -I no_dumps.py <folder of the workflows> --fix    adds the two exclusions to each of them

An entry of `path:` that names a folder, or a wildcard without an extension, needs `!<entry>/**/*.dmp` and `!<entry>/**/*.mdmp`.
An entry that names a `.dmp` is red. An upload step whose `path:` is not found is red.
"""
import pathlib
import re
import sys
from typing import List, Optional, Tuple

_FILE = re.compile(r"\.[A-Za-z0-9]+$")
_DUMP = re.compile(r"\.m?dmp$", re.IGNORECASE)


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _path_of(lines: List[str], uses: int) -> Optional[Tuple[int, int, List[str]]]:
    """(first line of `path:`, line after its value, entries) of the upload step whose `uses:` is at `uses`; None without one."""
    step = _indent(lines[uses]) - (0 if lines[uses].lstrip().startswith("- ") else 2)
    at = uses + 1
    while at < len(lines):
        line = lines[at]
        if line.strip() and not line.lstrip().startswith("#") and _indent(line) <= step:
            return None
        found = re.match(r"\s*path:\s*(.*?)\s*$", line)
        if found:
            value = found.group(1)
            if value not in ("|", "|-", ">", ">-"):
                return at, at + 1, [value.strip("'\"")]
            end, entries = at + 1, []
            while end < len(lines) and (not lines[end].strip() or _indent(lines[end]) > _indent(line)):
                if lines[end].strip():
                    entries.append(lines[end].strip())
                end += 1
            while not lines[end - 1].strip():
                end -= 1
            return at, end, entries
        at += 1
    return None


def _missing(entries: List[str]) -> List[str]:
    """The exclusions the entries of one upload step lack."""
    wanted = []
    for entry in entries:
        if entry.startswith("!"):
            continue
        base = entry.rstrip("/")
        name = base.rsplit("/", 1)[-1]
        if _FILE.search(name):
            continue
        wanted += ["!%s/**/*.%s" % (base, ext) for ext in ("dmp", "mdmp")]
    return [line for line in wanted if line not in entries]


def _uploads(lines: List[str]):
    return [at for at, line in enumerate(lines) if re.match(r"\s*(- )?uses:\s*actions/upload-artifact@", line)]


def problems(folder) -> List[str]:
    """One line for each upload step under `folder` that could take a dump."""
    said = []
    for file in sorted(pathlib.Path(folder).glob("*.y*ml")):
        lines = file.read_text(encoding="utf-8").split("\n")
        for uses in _uploads(lines):
            found = _path_of(lines, uses)
            if found is None:
                said.append("%s:%d: an upload step whose path is not found" % (file.name, uses + 1))
                continue
            first, _, entries = found
            named = [e for e in entries if not e.startswith("!") and _DUMP.search(e)]
            if named:
                said.append("%s:%d: uploads a dump: %s" % (file.name, first + 1, ", ".join(named)))
            if _missing(entries):
                said.append("%s:%d: a folder is uploaded without excluding the dumps: %s" % (file.name, first + 1, "  ".join(_missing(entries))))
    return said


def fix(folder) -> int:
    """Adds the exclusions that are missing; -> the number of upload steps rewritten."""
    rewritten = 0
    for file in sorted(pathlib.Path(folder).glob("*.y*ml")):
        raw = file.read_bytes().decode("utf-8")
        newline = "\r\n" if "\r\n" in raw else "\n"
        lines = raw.split(newline)
        for uses in reversed(_uploads(lines)):
            found = _path_of(lines, uses)
            if found is None or not _missing(found[2]):
                continue
            first, end, entries = found
            pad = " " * _indent(lines[first])
            lines[first:end] = [pad + "path: |"] + [pad + "  " + e for e in entries + _missing(entries)]
            rewritten += 1
        file.write_bytes(newline.join(lines).encode("utf-8"))
    return rewritten


if __name__ == "__main__":
    if "--fix" in sys.argv[2:]:
        print("rewritten: %d" % fix(sys.argv[1]))
    left = problems(sys.argv[1])
    print("\n".join(left) if left else "no upload step can take a dump")
    sys.exit(1 if left else 0)
