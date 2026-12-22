"""Join the records of every job into one table and group the differences.

    python merge.py <downloaded artifacts> <out dir>

Each artifact directory is named results-<os>-<side>-<run>-<part>.
"""
from __future__ import annotations

import collections
import json
import re
import sys
from pathlib import Path

from run import records


def load(directory):
    """(os, side, run) -> {test: (outcome, message, where)} and the files that failed to load."""
    tests, broken = collections.defaultdict(dict), collections.defaultdict(dict)
    for job in sorted(Path(directory).glob("results-*")):
        _, system, side, run, _part = job.name.split("-")
        key = (system, side, run)
        for path in sorted(job.glob("*.jsonl")):
            for record in records(path):
                if "test" in record:
                    tests[key][record["test"]] = (record["outcome"], record.get("message", ""),
                                                  record.get("where", ""))
                elif "collect_error" in record:
                    broken[key][record["collect_error"]] = record["message"]
    return tests, broken


def table(tests, broken):
    """One row per system and test, with the outcome of each side and run."""
    rows = []
    for system in sorted({key[0] for key in set(tests) | set(broken)}):
        keys = sorted(key for key in set(tests) | set(broken) if key[0] == system)
        names = sorted(set().union(*(tests.get(key, {}) for key in keys)))
        for name in names:
            row = {"os": system, "test": name}
            for key in keys:
                got = tests.get(key, {}).get(name)
                if got is None:
                    error = broken.get(key, {}).get(name.split("::")[0])
                    got = ("load-error", error, "") if error else ("not-run", "", "")
                column = "%s%s" % (key[1], key[2])
                row[column], row[column + "_message"], row[column + "_where"] = got
            rows.append(row)
    return rows


def signature(message, where):
    text = re.sub(r"0x[0-9a-f]+|\d+", "N", message or "")
    text = re.sub(r"http://\S+", "URL", text)
    return (text[:200], where or "")


def summary(rows):
    lines = []
    sides = [side for side in ("ours", "probe") if any(side + "1" in row for row in rows)]
    for side in sides:
        groups = collections.defaultdict(list)
        lines.append("== stock against " + side)
        for system in sorted({row["os"] for row in rows}):
            count = collections.Counter()
            for row in (row for row in rows if row["os"] == system):
                count["total"] += 1
                stock, got = row.get("stock1", "not-run"), row.get(side + "1", "not-run")
                for name in ("stock", side):
                    if name + "2" in row and row.get(name + "1") != row[name + "2"]:
                        count["changes between runs, " + name] += 1
                count["same" if stock == got else "different"] += 1
                if stock == "passed" and got != "passed":
                    count["pass stock, not " + side] += 1
                    groups[signature(row.get(side + "1_message"), row.get(side + "1_where"))].append(
                        (system, row["test"]))
                if got == "passed" and stock != "passed":
                    count["pass %s, not stock" % side] += 1
                count["stock " + stock] += 1
                count[side + " " + got] += 1
            lines.append("%s: %s" % (system, json.dumps(dict(sorted(count.items())))))
        lines.append("")
        lines.append("tests\tsystems\tmessage\twhere\texample")
        for (message, where), found in sorted(groups.items(), key=lambda item: -len(item[1])):
            lines.append("%d\t%s\t%s\t%s\t%s" % (
                len(found), ",".join(sorted({f[0] for f in found})), message, where, found[0][1]))
    return "\n".join(lines) + "\n"


def main():
    source, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    rows = table(*load(source))
    columns = ["os", "test"] + [s + r + suffix for s in ("stock", "ours", "probe") for r in "12"
                                for suffix in ("", "_message", "_where")]
    with open(out / "results.tsv", "w", encoding="utf-8", newline="\n") as handle:
        handle.write("\t".join(columns) + "\n")
        for row in rows:
            handle.write("\t".join(str(row.get(c, "")).replace("\t", " ") for c in columns) + "\n")
    text = summary(rows)
    (out / "summary.txt").write_text(text, encoding="utf-8")
    print("\n".join(text.splitlines()[:120]))


if __name__ == "__main__":
    main()
