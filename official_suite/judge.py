"""The one verdict of the official suite, and which sides a round has to run.

`plan <base>` prints `sides=[...]`: the stock side runs only when the version of this package, the commit of the suite or one of the lists
differs from <base>. `judge <reports> <out> [--stock] [--base <commit>] [--release]` reads `r-<side>-<os>-<part>/part.json` and is red when:

- a test of stock.tsv did not run on this package, or a test ran that stock.tsv does not hold;
- a test does not end here as it ends on the stock client and differences.tsv does not list it, or it is listed and now does (remove the line);
- a listed test of a group with a message fails with another message (groups.tsv);
- a bench stand-in of plugin_ours.py was reached: a test that needs one has to be matched by a rule of rules.py, never listed;
- with --stock, the fresh outcomes of stock are not those of stock.tsv;
- against <base>, on the same commit of the suite, differences.tsv gained a line or stock.tsv lost a test;
- the version of this package differs from <base> (or --release) and a line of differences.tsv belongs to a group still open.
"""
import csv
import json
import pathlib
import re
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
SYSTEMS = ("linux", "windows")
LISTS = ("SHA", "differences.tsv", "groups.tsv", "rules.py", "stock.tsv")
#: what a stand-in of plugin_ours.py raises
STAND_IN = "bench stand-in"


def table(text: str):
    lines = [line for line in text.splitlines() if line and not line.startswith("#")]
    return list(csv.DictReader(lines, delimiter="\t", quoting=csv.QUOTE_NONE))


def read_stock(text: str) -> dict:
    """{(system, test): outcome}"""
    return {(system, row["test"]): row[system] for row in table(text) for system in SYSTEMS if row[system] != "-"}


def read_differences(text: str) -> dict:
    """{(system, test): group}"""
    rows = table(text)
    out = {(row["system"], row["test"]): row["group"] for row in rows}
    if len(out) != len(rows):
        raise ValueError("differences.tsv lists a test twice for one system")
    return out


def read_reports(root) -> tuple:
    """({(side, system): {test: (outcome, message)}}, the files that are broken)"""
    results, broken = {}, []
    for folder in sorted(pathlib.Path(root).glob("r-*")):
        _, side, system, _part = folder.name.split("-")
        report = folder / "part.json"
        if not report.exists():
            broken.append(f"{folder.name}: no part.json")
            continue
        data = json.loads(report.read_text(encoding="utf-8"))
        results.setdefault((side, system), {}).update({test: tuple(value) for test, value in data["tests"].items()})
        broken += [f"{folder.name}: {name}: {why}" for name, why in sorted(data["broken"].items())]
    return results, broken


def read_inapplicable(root) -> dict:
    """{test: rule} of the tests that ran on neither side (rules.py)."""
    found = {}
    for report in sorted(pathlib.Path(root).glob("r-*/part.json")):
        found.update(json.loads(report.read_text(encoding="utf-8")).get("inapplicable", {}))
    return found


def judge(stock, differences, groups, results, broken, fresh_stock=False, release=False) -> list:
    reds = [f"broken: {line}" for line in broken]
    for key, group in sorted(differences.items()):
        if group not in groups:
            reds.append(f"{key}: group {group} is not in groups.tsv")
        elif release and groups[group]["open"] == "yes":
            reds.append(f"{key}: group {group} is still open, a release cannot carry it")
        if key not in stock:
            reds.append(f"{key}: listed in differences.tsv and not in stock.tsv")
    for system in SYSTEMS:
        ours = results.get(("ours", system), {})
        for (name_system, test), expected in sorted(stock.items()):
            if name_system != system:
                continue
            if test not in ours:
                reds.append(f"{system} {test}: did not run on this package")
                continue
            outcome, message = ours[test]
            if STAND_IN in message:
                reds.append(f"{system} {test}: reached a bench stand-in, a rule of rules.py has to match it: {message}")
            group = differences.get((system, test))
            if group is None:
                if outcome != expected:
                    reds.append(f"{system} {test}: {outcome}, stock {expected}, not listed: {message}")
            elif outcome == expected:
                reds.append(f"{system} {test}: {outcome} as stock: remove its line from differences.tsv")
            elif group in groups and groups[group]["message"] != "-" and not re.search(groups[group]["message"], message):
                reds.append(f"{system} {test}: listed as {group} and the message is not the one of the group: {message}")
        reds += [f"{system} {test}: ran and is not in stock.tsv" for test in sorted(ours) if (system, test) not in stock]
        if fresh_stock:
            fresh = results.get(("stock", system), {})
            for test in sorted({t for s, t in stock if s == system} | set(fresh)):
                was, now = stock.get((system, test)), fresh.get(test, ("missing",))[0]
                if was != now:
                    reds.append(f"{system} {test}: stock.tsv says {was}, stock gave {now}")
    return reds


def applicable(stock, differences, inapplicable) -> tuple:
    """The two lists without the tests a rule matches: they run on neither side. The rules are those of the base (from_base.py), so a
    new rule takes its tests out from the first round after it is in, with their lines still in the lists."""
    return tuple({key: value for key, value in rows.items() if key[1] not in inapplicable} for rows in (stock, differences))


def shortened(base_stock, stock, base_differences, differences, inapplicable=()) -> list:
    reds = [f"{key}: a new line of differences.tsv: the list may only shorten" for key in sorted(set(differences) - set(base_differences))]
    reds += [f"{key}: stock.tsv lost this test" for key in sorted(set(base_stock) - set(stock)) if key[1] not in inapplicable]
    return reds


def proposed(out: pathlib.Path, stock, differences, results, fresh_stock) -> None:
    """The two lists as this round would write them: what to copy when a line has to go or stock has to be read again."""
    if fresh_stock:
        stock = {(system, test): value[0] for (side, system), tests in results.items() if side == "stock" for test, value in tests.items()}
    now = {}
    for (system, test), expected in stock.items():
        value = results.get(("ours", system), {}).get(test)
        if value is not None and value[0] != expected:
            now[(system, test)] = differences.get((system, test), "F204-rest")
    out.mkdir(parents=True, exist_ok=True)
    head = (HERE / "stock.tsv").read_text(encoding="utf-8").splitlines()[0]
    names = sorted({test for _, test in stock})
    rows = [head, "test\tlinux\twindows"] + ["\t".join([t, stock.get(("linux", t), "-"), stock.get(("windows", t), "-")]) for t in names]
    (out / "stock.tsv").write_bytes(("\n".join(rows) + "\n").encode())
    rows = ["test\tsystem\tgroup"] + [f"{test}\t{system}\t{now[(system, test)]}" for system, test in sorted(now, key=lambda k: (k[1], k[0]))]
    (out / "differences.tsv").write_bytes(("\n".join(rows) + "\n").encode())


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")


def at(base: str, path: str):
    """The file at <base>, None when <base> does not hold it. A <base> that cannot be read is an error, never "no file"."""
    if git("cat-file", "-e", base + "^{commit}").returncode:
        raise SystemExit(f"the base commit {base} is not in this checkout")
    got = git("show", f"{base}:{path}")
    return got.stdout if got.returncode == 0 else None


def version_of(pyproject: str) -> str:
    return re.search(r'(?m)^version = "([^"]+)"', pyproject).group(1)


def stock_needed(base: str) -> bool:
    for name in LISTS:
        if at(base, f"official_suite/{name}") != (HERE / name).read_text(encoding="utf-8"):
            return True
    return raises_the_version(base)


def raises_the_version(base: str) -> bool:
    """A change that raises the number of the package is a release: no open group may stay."""
    return version_of(at(base, "pyproject.toml")) != version_of((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def main(argv) -> int:
    if argv[0] == "plan":
        print("sides=" + json.dumps(["ours", "stock"] if stock_needed(argv[1]) else ["ours"]))
        return 0
    reports, out = argv[1], pathlib.Path(argv[2])
    flags = argv[3:]
    fresh = "--stock" in flags
    release = "--release" in flags or ("--base" in flags and raises_the_version(flags[flags.index("--base") + 1]))
    stock = read_stock((HERE / "stock.tsv").read_text(encoding="utf-8"))
    differences = read_differences((HERE / "differences.tsv").read_text(encoding="utf-8"))
    groups = {row["group"]: row for row in table((HERE / "groups.tsv").read_text(encoding="utf-8"))}
    results, broken = read_reports(reports)
    inapplicable = read_inapplicable(reports)
    stock, differences = applicable(stock, differences, inapplicable)
    reds = judge(stock, differences, groups, results, broken, fresh, release)
    print(f"{len(inapplicable)} tests run on neither side, a rule of rules.py matches them:")
    for test, rule in sorted(inapplicable.items()):
        print(f"  {test}: {rule}")
    if "--base" in flags:
        base = flags[flags.index("--base") + 1]
        if at(base, "official_suite/SHA") == (HERE / "SHA").read_text(encoding="utf-8"):
            reds += shortened(read_stock(at(base, "official_suite/stock.tsv")), stock,
                              read_differences(at(base, "official_suite/differences.tsv")), differences, inapplicable)
    proposed(out, stock, differences, results, fresh)
    (out / "red.txt").write_text("".join(line + "\n" for line in reds), encoding="utf-8")
    print(f"{len(stock)} tests expected, {len(differences)} listed differences, {len(reds)} red")
    print("\n".join(reds[:200]))
    return 1 if reds else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
