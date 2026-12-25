"""Probe: tests/test_page.py::TestWaitForNavigation::test_subframe_issues, repeated, with the protocol events of every wait.

Variants: v0 is the body of the test; v1 holds style.css so that the frame commits and cannot load, then stops it;
v2 holds frame.html before its headers, then stops it. Prints counts per order of events, and the whole trace of a failure.
"""
import asyncio
import collections
import os
import pathlib
import sys
import time

SIDE = os.environ["SIDE"]
STATIC = pathlib.Path(os.environ["SUITE"]) / "tests" / "static"
BUDGET = float(os.environ.get("BUDGET", "120"))
WAIT_MS = 8000

if SIDE == "ours":
    sys.path.insert(0, str(pathlib.Path(os.environ["GITHUB_WORKSPACE"]) / "official_suite"))
    import plugin_ours  # noqa: F401  (installs invisible_puppeteer as pyppeteer, with the bench pins)

import pyppeteer  # noqa: E402
import tornado.web  # noqa: E402
from tornado.httpserver import HTTPServer  # noqa: E402
from tornado.testing import bind_unused_port  # noqa: E402

EVENTS = []
ZERO = [time.monotonic()]


def note(kind, **data):
    EVENTS.append((int((time.monotonic() - ZERO[0]) * 1000), kind, data))


if SIDE == "ours":
    from invisible_core.juggler import lifecycle as L

    ORIGINAL = L.Lifecycle._on_event

    def spy(self, method, p):
        if method.startswith("Page.") or method.startswith("Network.request"):
            note(method, **{k: p[k] for k in ("frameId", "parentFrameId", "name", "navigationId", "errorText", "url", "requestId")
                            if p.get(k)})
        return ORIGINAL(self, method, p)

    L.Lifecycle._on_event = spy

HOLD = {"name": None, "gate": None}


class Files(tornado.web.StaticFileHandler):
    async def get(self, path, include_body=True):
        note("server:request", url=path)
        if path == HOLD["name"]:
            await HOLD["gate"].wait()
        await super().get(path, include_body)


def frames_dump(page):
    if SIDE != "ours":
        return []
    return [{"id": f.id, "parent": f.parent, "states": sorted(f.states), "navigation": f.navigation,
             "aborted": dict(f.aborted), "started": f.started_loading, "url": getattr(f, "url", "")}
            for f in page._engine.lifecycle.frames.values()]


async def one(browser, url, variant):
    context = await browser.createIncognitoBrowserContext()
    page = await context.newPage()
    loop = asyncio.get_event_loop()
    HOLD["name"] = {"v1": "style.css", "v2": "frame.html"}.get(variant)
    HOLD["gate"] = asyncio.Event()
    EVENTS.clear()
    ZERO[0] = time.monotonic()
    attached, navigated = loop.create_future(), []
    page.on("frameattached", lambda f: attached.done() or (note("api:frameattached"), attached.set_result(f)))
    page.on("framenavigated", lambda f: navigated.append(f))
    navigation = asyncio.ensure_future(page.goto(url + "one-frame.html", {"timeout": WAIT_MS}))
    failure = None
    try:
        frame = await asyncio.wait_for(attached, 10)
        if variant == "v1":
            while frame not in navigated:
                await asyncio.sleep(0.01)
        if variant == "v2":
            while not any(k == "server:request" and d["url"] == "frame.html" for _, k, d in EVENTS):
                await asyncio.sleep(0.01)

        async def stop():
            note("api:stop-sent")
            try:
                await frame.evaluate("window.stop()")
                note("api:stop-done")
            except Exception as e:
                note("api:stop-error", text=str(e)[:200])

        stopping = asyncio.ensure_future(stop())
        try:
            await navigation
            note("api:goto-done")
        except Exception as e:
            failure = "%s: %s" % (type(e).__name__, str(e)[:200])
            note("api:goto-failed", text=failure)
        await asyncio.wait_for(asyncio.shield(stopping), 5)
    except Exception as e:
        failure = failure or "%s: %s" % (type(e).__name__, str(e)[:200])
    dump = frames_dump(page) if failure else []
    child = {d["frameId"] for _, k, d in EVENTS if k == "Page.frameAttached" and d.get("parentFrameId")}
    order = []
    for _, k, d in list(EVENTS):
        if k.startswith("Page.") and d.get("frameId") in child:
            order.append(k[5:] + (":" + d["name"] if d.get("name") else "") + (":" + d["errorText"] if d.get("errorText") else ""))
        elif k.startswith("api:stop"):
            order.append(k[4:])
        elif k == "server:request" and d["url"] == "frame.html":
            order.append("server-got-frame")
    trace = list(EVENTS)
    HOLD["gate"].set()
    try:
        await asyncio.wait_for(context.close(), 20)
    except Exception as e:
        print("close failed:", type(e).__name__, str(e)[:200], flush=True)
    return failure, " > ".join(order), trace, dump


async def main():
    sock, port = bind_unused_port()
    server = HTTPServer(tornado.web.Application([(r"/static/(.*)", Files, {"path": str(STATIC)})]))
    server.add_sockets([sock])
    url = "http://localhost:%d/static/" % port
    browser = await pyppeteer.launch({"args": ["--no-sandbox"]})
    print("browser:", await browser.version(), flush=True)
    shown = collections.Counter()
    for variant, limit in (("v0", None), ("v1", 3), ("v2", 3)):
        orders = collections.Counter()
        times = []
        total = failed = 0
        deadline = time.monotonic() + BUDGET
        while (limit and total < limit) or (not limit and time.monotonic() < deadline and failed < 5):
            failure, order, trace, dump = await one(browser, url, variant)
            total += 1
            times.append(next((t for t, k, _ in trace if k.startswith("api:goto-")), -1))
            failed += bool(failure)
            orders[("FAIL " if failure else "pass ") + order] += 1
            if failure and shown[variant] < 2:
                shown[variant] += 1
                print("--- trace of a %s failure: %s" % (variant, failure))
                for t, kind, data in trace:
                    print("  %6d %s %s" % (t, kind, data))
                for f in dump:
                    print("  frame", f)
                sys.stdout.flush()
        print("RESULT %s total=%d failed=%d goto_ms_max=%d" % (variant, total, failed, max(times)), flush=True)
        for order, count in orders.most_common(8):
            print("ORDER %s %d %s" % (variant, count, order), flush=True)
    await browser.close()
    server.stop()


asyncio.get_event_loop().run_until_complete(main())
