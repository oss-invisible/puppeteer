"""`-p plugin_ours`: the suite imports invisible_puppeteer where it imports pyppeteer. No file of the suite is changed.

Every launch is at scale 1 (at_scale_one).

A module that this package does not have is missing: it is never taken from pyppeteer. The one thing added is the bench: the names of
pyppeteer's own modules that the files of the suite import at the top, so that a file can be imported. `current_platform` and
`get_free_port` are helpers of the bench and work; every other name is a stand-in that raises. A test whose body uses one of them does
not run at all (rules.py), and a stand-in that is reached anyway is red (judge.py).
"""
import importlib
import importlib.abc
import os
import pkgutil
import sys
import types

from plugin_port import free_port

UPSTREAM, OURS = "pyppeteer", "invisible_puppeteer"
STAND_IN = "bench stand-in"


class _Refuse(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.startswith(UPSTREAM + "."):
            raise ModuleNotFoundError(f"{OURS} has no module {name}", name=name)
        return None


def _stand_in(name):
    def refuse(*args, **kwargs):
        raise NotImplementedError(f"{STAND_IN}: {name}")
    return refuse


def bench(modules: dict) -> None:
    """Give `modules` the names the files of the suite import and this package does not have under that name."""
    page = modules[UPSTREAM + ".page"]
    names = {
        "util": {"get_free_port": free_port},
        "chromium_downloader": {"current_platform": lambda: sys.platform,
                                "chromium_executable": _stand_in("chromium_executable")},
        "helper": {"debugError": _stand_in("debugError"), "get_positive_int": _stand_in("get_positive_int")},
        "frame_manager": {"Frame": page.Frame},
        "launcher": {"Launcher": _stand_in("Launcher")},
        "page": {"convertPrintParameterToInches": _stand_in("convertPrintParameterToInches")},
    }
    for leaf, attributes in names.items():
        name = f"{UPSTREAM}.{leaf}"
        module = modules.get(name)
        if module is None:
            module = modules[name] = types.ModuleType(name)
            setattr(modules[UPSTREAM], leaf, module)
        for attribute, value in attributes.items():
            if not hasattr(module, attribute):
                setattr(module, attribute, value)


#: The one screen of our side of the bench, declared here and nowhere else: a seed of ours draws its screen, and a failure message
#: that holds a viewport's size would change from one seed to the next.
BENCH_PIN = {"screen.dpr": 1.0, "screen.width": 1920, "screen.height": 1080}


def at_scale_one(launch):
    """The stock side runs its headless browser at scale 1; a seed of ours may declare 1.25 or 1.5. Both sides run at
    scale 1. A scale shows in the results: Firefox writes a resized box in whole CSS pixels
    (dom/xul/XULResizerElement.cpp:211, 227-229), so with borders snapped to device pixels a resize by 104 ends off.
    The stock side is an American English Firefox; ours declares that language, or it takes the language and the
    keyboard of the country of the runner's address. What the caller declares stays."""
    async def launched(options=None, **kwargs):
        options = {**(options or {}), **kwargs}
        options["pin"] = {**BENCH_PIN, **(options.get("pin") or {})}
        options.setdefault("locale", "en-US")
        # The engine under test, when the job names one: an engine line runs on an archive no release serves yet.
        if os.environ.get("INVPW_BINARY_PATH"):
            options.setdefault("executablePath", os.environ["INVPW_BINARY_PATH"])
        return await launch(options)
    return launched


def install():
    for name in [n for n in sys.modules if n == UPSTREAM or n.startswith(UPSTREAM + ".")]:
        del sys.modules[name]
    package = importlib.import_module(OURS)
    modules = {UPSTREAM: package}
    for info in pkgutil.walk_packages(package.__path__, OURS + "."):
        if not info.name.endswith("__main__"):
            modules[UPSTREAM + info.name[len(OURS):]] = importlib.import_module(info.name)
    bench(modules)
    package.launch = at_scale_one(package.launch)
    sys.modules.update(modules)
    sys.meta_path.insert(0, _Refuse())


install()
