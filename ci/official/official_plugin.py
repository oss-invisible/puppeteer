"""Pytest plugin used to run an upstream test suite as it is.

It records one line per test into $OFFICIAL_OUT and, when $OFFICIAL_SIDE is
"ours", puts this repository's package in place of the upstream one before the
suite is imported. The suite's own files are never changed.
"""
from __future__ import annotations

import importlib
import importlib.abc
import importlib.util
import json
import os
import pkgutil
import socket
import sys
import types

import pytest

SIDE = os.environ.get("OFFICIAL_SIDE", "stock")
OUT = os.environ.get("OFFICIAL_OUT")
ONLY = os.environ.get("OFFICIAL_ONLY")
#: upstream name -> the package that takes its place on our side.
PACKAGES = {"selenium": "invisible_selenium", "pyppeteer": "invisible_puppeteer"}
#: Helpers of the test bench, not the client under test: taken from upstream.
HARNESS = {"selenium": ("selenium.webdriver.common.utils", "selenium.webdriver.remote.server"),
           "pyppeteer": ()}


def emit(record):
    if OUT:
        with open(OUT, "a", encoding="utf-8") as out:
            out.write(json.dumps(record) + "\n")


class _Refuse(importlib.abc.MetaPathFinder):
    """A module our package does not have is missing, never taken from upstream."""

    def __init__(self, upstream):
        self.upstream = upstream

    def find_spec(self, name, path=None, target=None):
        if name.startswith(self.upstream + "."):
            raise ModuleNotFoundError(
                "%s has no module %s" % (PACKAGES[self.upstream], name), name=name)
        return None


def _free_port():
    sock = socket.socket()
    sock.bind(("localhost", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def put_ours_in_place(upstream):
    harness = {name: importlib.import_module(name) for name in HARNESS[upstream]}
    for name in list(sys.modules):
        if name == upstream or name.startswith(upstream + "."):
            del sys.modules[name]
    ours = PACKAGES[upstream]
    package = importlib.import_module(ours)
    modules = {upstream: package}
    for info in pkgutil.walk_packages(package.__path__, ours + "."):
        if not info.name.endswith("__main__"):
            modules[upstream + info.name[len(ours):]] = importlib.import_module(info.name)
    sys.modules.update(modules)
    if upstream == "pyppeteer":
        # tests/base.py asks pyppeteer.util for a free port: a bench helper.
        util = types.ModuleType("pyppeteer.util")
        util.get_free_port = _free_port
        harness["pyppeteer.util"] = util
    for name, module in harness.items():
        sys.modules[name] = module
        parent, _, leaf = name.rpartition(".")
        setattr(sys.modules[parent], leaf, module)
    if SIDE == "probe":
        satisfy_internal_imports(upstream)
    if SIDE != "probe" or upstream != "selenium":
        sys.meta_path.insert(0, _Refuse(upstream))


def _placeholder(*args, **kwargs):
    raise NotImplementedError("probe placeholder: our package has no such name")


class _Missing(type):
    """A name our package does not have: it can be imported, not used."""

    def __getattr__(cls, name):
        if name.startswith(("_", "pytest")):
            raise AttributeError(name)
        return cls

    def __call__(cls, *args, **kwargs):
        raise NotImplementedError("probe placeholder: %s" % cls.__name__)


def _missing_name(name):
    if name.startswith(("_", "pytest")):
        raise AttributeError(name)
    return _Missing(name, (), {})


class _Placeholders(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, name, path=None, target=None):
        if name.startswith("selenium."):
            return importlib.util.spec_from_loader(name, self, is_package=True)
        return None

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        module.__getattr__ = _missing_name


def satisfy_internal_imports(upstream):
    """The diagnostic side: let the files load, to see what is behind an import.

    It is not part of the comparison: it gives the suite the internal names it
    imports, the real class where our package has one, a placeholder elsewhere.
    """
    if upstream == "selenium":
        sys.meta_path.insert(0, _Placeholders())
        for name, module in list(sys.modules.items()):
            if name == "selenium" or name.startswith("selenium."):
                if not hasattr(module, "__getattr__") and name not in HARNESS["selenium"]:
                    module.__getattr__ = _missing_name
        return
    if upstream != "pyppeteer":
        return
    page = sys.modules["pyppeteer.page"]
    names = {
        "pyppeteer.frame_manager": {"Frame": page.Frame},
        "pyppeteer.helper": {"debugError": _placeholder, "get_positive_int": _placeholder},
        "pyppeteer.chromium_downloader": {"current_platform": lambda: sys.platform,
                                          "chromium_executable": _placeholder},
    }
    for name, attributes in names.items():
        module = types.ModuleType(name)
        module.__dict__.update(attributes)
        sys.modules[name] = module
        setattr(sys.modules[upstream], name.rpartition(".")[2], module)
    if not hasattr(page, "convertPrintParameterToInches"):
        page.convertPrintParameterToInches = _placeholder


if SIDE in ("ours", "probe"):
    put_ours_in_place(os.environ["OFFICIAL_UPSTREAM"])


def _where(excinfo):
    """The deepest frame inside our packages, as path:line."""
    found = ""
    for entry in excinfo.traceback:
        path = str(entry.path).replace("\\", "/")
        for package in ("invisible_selenium", "invisible_puppeteer", "invisible_core"):
            if "/%s/" % package in path:
                found = "%s%s:%d" % (package, path.split("/" + package, 1)[1], entry.lineno + 1)
    return found


def _message(excinfo):
    text = "%s: %s" % (excinfo.typename, excinfo.value)
    return " ".join(text.split())[:400]


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if call.excinfo is not None:
        report.official_message = _message(call.excinfo)
        report.official_where = _where(call.excinfo)


def pytest_runtest_logstart(nodeid, location):
    emit({"start": nodeid})


_reports = {}


def pytest_runtest_logreport(report):
    _reports.setdefault(report.nodeid, []).append(report)


def verdict(reports):
    for report in reports:
        xfail = hasattr(report, "wasxfail")
        if report.failed:
            return "failed" if report.when == "call" else "error"
        if report.skipped:
            return "xfailed" if xfail else "skipped"
    if any(hasattr(r, "wasxfail") for r in reports):
        return "xpassed"
    return "passed"


def pytest_runtest_logfinish(nodeid, location):
    reports = _reports.pop(nodeid, [])
    record = {"test": nodeid, "outcome": verdict(reports)}
    for report in reports:
        if hasattr(report, "official_message"):
            record["message"] = report.official_message
            record["where"] = report.official_where
            break
    emit(record)


def pytest_collectreport(report):
    if report.failed:
        lines = [line.strip() for line in str(report.longrepr).splitlines() if line.strip()]
        errors = [line for line in lines if line.startswith("E ")]
        emit({"collect_error": report.nodeid,
              "message": " ".join(" ".join(errors or lines[-3:]).split())[:400]})


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(session, config, items):
    if ONLY:
        with open(ONLY, encoding="utf-8") as handle:
            wanted = set(json.load(handle))
        items[:] = [item for item in items if item.nodeid in wanted]
    emit({"collected": [item.nodeid for item in items]})
    # The suite retries a driver that does not start; off on both sides, so a
    # start that fails is a recorded fact.
    for module in list(sys.modules.values()):
        driver = getattr(module, "Driver", None)
        if driver is not None and hasattr(driver, "DRIVER_START_RETRIES"):
            driver.DRIVER_START_RETRIES = 1
