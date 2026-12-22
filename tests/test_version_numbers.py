"""The first number of this package is the Firefox engine it drives.

Every part of invisible publishes `<engine>.<number of the part>.<fix>`, so one
glance says which engine a release is for and no part can move to the next
engine before the engine does. The engine number is read from the seal of the
installed invisible-core, never written here.
"""
from __future__ import annotations

import pathlib
import re
import tomllib

import pytest

from invisible_core import active_seal

_PYPROJECT = pathlib.Path(__file__).resolve().parent.parent / "pyproject.toml"
_CORE = re.compile(r"^invisible[-_.]core(?![-_.A-Za-z0-9])\s*(?P<spec>[^;]*)", re.I)


def _major(number: str) -> int:
    return int(number.split(".")[0])


def _core_majors(spec: str) -> set[int] | None:
    """The first numbers the requirement can resolve to, or None when the spec
    does not hold it to a closed set: `==N.x.y`, or `>=N.x` together with `<M`."""
    clauses = [c.strip().replace(" ", "") for c in spec.split(",") if c.strip()]
    exact = [c[2:] for c in clauses if c.startswith("==") and not c.startswith("===")]
    if exact:
        return {_major(v) for v in exact if re.fullmatch(r"\d+(\.\d+)*", v)} or None
    low = [_major(c[2:]) for c in clauses if c.startswith(">=")]
    high = [c[1:] for c in clauses if c.startswith("<") and not c.startswith("<=")]
    if not low or not high:
        return None
    # `<M` and `<M.0` stop before M; `<M.1` still lets M in.
    top = min(_major(v) - (1 if re.fullmatch(r"\d+(\.0)*", v) else 0) for v in high)
    return set(range(max(low), top + 1))


def problems(version: str, engine_tag: str, dependencies: list[str]) -> list[str]:
    """Every way the numbers disagree, as the message the failure shows."""
    engine = int(engine_tag.rsplit("-", 1)[1])
    why = ("the first number of a package names the Firefox engine it drives, "
           "and the installed invisible-core drives %s" % engine_tag)
    out = []
    if _major(version) != engine:
        out.append("the package version %s is wrong: it must be %d.x.y, because %s"
                   % (version, engine, why))
    found = [m for m in (_CORE.match(d.strip()) for d in dependencies) if m]
    if not found:
        out.append("no invisible-core dependency is declared: it must be "
                   "invisible-core==%d.x.y, because %s" % (engine, why))
    for match in found:
        majors = _core_majors(match.group("spec"))
        if majors != {engine}:
            out.append("the dependency %r is wrong: it must be ==%d.x.y or "
                       ">=%d.x,<%d, so it cannot resolve to another first "
                       "number, because %s"
                       % (match.group(0).strip(), engine, engine, engine + 1, why))
    return out


@pytest.mark.unit
def test_the_version_and_the_core_pin_name_the_engine():
    project = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))["project"]
    found = problems(project["version"], active_seal().tag, project["dependencies"])
    assert not found, "\n".join(found)


@pytest.mark.unit
@pytest.mark.parametrize("version, spec, wrong", [
    ("77.13.0", "==77.91.0", 0),
    ("77.13.0", ">=77.91,<78", 0),
    ("0.12.0", "==77.91.0", 1),       # the number this package had
    ("77.13.0", "==51.48.0", 1),      # the pin it had
    ("77.13.0", ">=77.91", 1),        # open upwards
    ("77.13.0", ">=77.91,<79", 1),
    ("77.13.0", ">=77.91,<=78", 1),
    ("77.13.0", "~=77.91", 1),
    ("78.0.0", "==77.91.0", 1),
])
def test_a_wrong_number_is_reported(version, spec, wrong):
    found = problems(version, "firefox-77", ["invisible_core" + spec])
    assert len(found) == wrong, found
