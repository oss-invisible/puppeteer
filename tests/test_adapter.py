"""The pyppeteer adapter's own logic, without a browser."""
from __future__ import annotations

import asyncio
import math
import threading
import time
from types import SimpleNamespace

import pytest
from invisible_core.juggler.favicon import FaviconRequests

from invisible_puppeteer import _bridge, errors
from invisible_puppeteer._events import EventEmitter
from invisible_puppeteer.page import Frame, Page, _state

pytestmark = pytest.mark.unit


def test_function_or_expression_is_decided_like_pyppeteer():
    assert _bridge.is_jsfunc("() => 1")
    assert _bridge.is_jsfunc("  function () { return 1 }")
    assert _bridge.is_jsfunc("async () => 1")
    assert _bridge.is_jsfunc("x => x * 2")
    assert not _bridge.is_jsfunc("1 + 2")
    assert not _bridge.is_jsfunc("document.title")


def test_wait_until_maps_to_the_latest_engine_state():
    assert _state({}) == "load"
    assert _state({"waitUntil": "domcontentloaded"}) == "domcontentloaded"
    assert _state({"waitUntil": "networkidle0"}) == "networkidle"
    assert _state({"waitUntil": ["domcontentloaded", "load"]}) == "load"
    with pytest.raises(ValueError, match="^Unknown value for options.waitUntil: whenever$"):
        _state({"waitUntil": "whenever"})


def test_wait_until_is_validated_as_pyppeteers_navigator_watcher(caplog):
    """pyppeteer 1.0.2 `NavigatorWatcher._validate_options`: the same errors,
    before anything is sent."""
    with pytest.raises(ValueError, match="^`networkIdleTimeout` option is no longer supported.$"):
        _state({"networkIdleTimeout": 500})
    with pytest.raises(ValueError, match="^`networkIdleInflight` option is no longer supported.$"):
        _state({"networkIdleInflight": 2})
    with pytest.raises(ValueError, match="no logner supported. Use `networkidle2` instead.$"):
        _state({"waitUntil": "networkidle"})
    with pytest.raises(TypeError, match="^`waitUntil` option should be str or list of str"):
        _state({"waitUntil": ("load",)})
    with pytest.raises(TypeError):
        _state({"waitUntil": None})
    with pytest.raises(ValueError, match="^Unknown value for options.waitUntil: commit$"):
        _state({"waitUntil": "commit"})
    assert _state({"waitUntil": "documentloaded"}) == "domcontentloaded"
    assert "`documentloaded` option is no longer supported" in caplog.text


def test_numbers_json_cannot_carry_travel_as_unserializable_values():
    assert _bridge.plain_argument(float("nan")) == {"unserializableValue": "NaN"}
    assert _bridge.plain_argument(float("-inf")) == {"unserializableValue": "-Infinity"}
    assert _bridge.plain_argument(-0.0) == {"unserializableValue": "-0"}
    assert _bridge.plain_argument(1.5) == {"value": 1.5}
    assert math.isnan(_bridge.value_of({"unserializableValue": "NaN"}))
    assert _bridge.value_of({"value": [1, 2]}) == [1, 2]


def test_buttons_and_timeouts():
    assert [_bridge.button(b) for b in (None, "left", "middle", "right")] == [0, 0, 1, 2]
    with pytest.raises(errors.PyppeteerError):
        _bridge.button("fourth")
    assert _bridge.ms({"timeout": 1500}) == 1.5
    # 0 means no timeout: None, which the core's waits read as no limit
    # (until 0.3.5 it was 24 hours).
    assert _bridge.ms({"timeout": 0}) is None


def test_engine_failures_become_pyppeteers_exceptions():
    from invisible_core.juggler.connection import ProtocolError, TargetClosedError
    from invisible_core.juggler.injected import EvaluationError
    assert isinstance(_bridge.translate(EvaluationError("x")), errors.ElementHandleError)
    assert isinstance(_bridge.translate(TargetClosedError("x")), errors.NetworkError)
    assert isinstance(_bridge.translate(ProtocolError("a: no response in 2s")),
                      errors.TimeoutError)
    # A vanished world comes typed from the core, and is pyppeteer's sentence
    # on pyppeteer's class: `_rewriteError` raises it as the NetworkError the
    # protocol error was.
    from invisible_core.juggler.injected import ContextDestroyed
    gone = _bridge.translate(ContextDestroyed("Execution context was destroyed"))
    assert isinstance(gone, errors.NetworkError)
    assert "most likely because of a navigation" in str(gone)
    assert issubclass(errors.TimeoutError, asyncio.TimeoutError)


def test_the_emitter_calls_plain_handlers_and_schedules_coroutines():
    async def main():
        emitter = EventEmitter(asyncio.get_running_loop())
        seen = []
        emitter.on("x", lambda v: seen.append(("plain", v)))

        async def coro(v):
            seen.append(("coro", v))
        emitter.on("x", coro)
        emitter.once("x", lambda v: seen.append(("once", v)))
        emitter.emit("x", 1)
        emitter.emit("x", 2)
        await asyncio.sleep(0)
        # From another thread, the way the pipe's reader delivers.
        t = threading.Thread(target=emitter.emit_threadsafe, args=("x", 3))
        t.start()
        t.join()
        await asyncio.sleep(0.05)
        return seen
    seen = asyncio.run(main())
    assert ("once", 1) in seen and ("once", 2) not in seen
    assert ("plain", 3) in seen and ("coro", 3) in seen


def test_frames_are_the_lifecycles_and_their_events_its_announcements():
    """The case measured on firefox-34, and again on firefox-41 for a parent
    that moved to another process: the engine reports no detach for the old
    document's iframe. The rule that a new document drops the old one's frames
    is the core's now (`tests/test_a_frame_that_moves_keeps_its_state.py`
    there); this page lists what the lifecycle holds and reports what it
    announces, and the main frame re-announced by the move is not a new one."""
    from invisible_core.juggler.connection import EventListeners
    from invisible_core.juggler.lifecycle import Lifecycle

    conn = EventListeners()
    lifecycle = Lifecycle(conn, "S")
    page = Page.__new__(Page)
    page._engine = type("E", (), {"lifecycle": lifecycle, "main_frame_id": "main"})()
    page._frames = {}
    emitted = []
    page.emit_threadsafe = lambda name, frame: emitted.append((name, frame._id))
    # The page is built after its main frame was seen, as in the engine.
    conn.dispatch_event("Page.frameAttached", {"frameId": "main"}, "S")
    lifecycle.announce = page._on_lifecycle
    for method, params in [
        ("Page.frameAttached", {"frameId": "old-child", "parentFrameId": "main"}),
        ("Page.frameAttached", {"frameId": "main"}),
        ("Page.navigationCommitted", {"frameId": "main", "navigationId": "n2",
                                      "url": "http://b/"}),
        ("Page.frameAttached", {"frameId": "new-child", "parentFrameId": "main"}),
    ]:
        conn.dispatch_event(method, params, "S")
    assert [f._id for f in page.frames] == ["main", "new-child"]
    assert emitted == [("frameattached", "old-child"),
                       ("framedetached", "old-child"),
                       ("frameattached", "new-child")], emitted


def test_goto_words_an_abort_with_its_url():
    """An abort is the engine's error text, and goto adds the address as
    pyppeteer does ("net::ERR_... at <url>"). An interruption is not an
    error here at all: the wait follows the document that took the page
    (`tests/test_navigation_like_pyppeteer_e2e.py`)."""
    from invisible_core.juggler.lifecycle import NavigationError

    said = "NS_ERROR_UNKNOWN_HOST at http://a/next"

    def goto(url, **kwargs):
        raise NavigationError("NS_ERROR_UNKNOWN_HOST")

    page = Page.__new__(Page)
    page._engine = type("E", (), {"lifecycle": type("L", (), {
        "goto": staticmethod(goto)})(), "main_frame_id": "main"})()
    page._navigation_timeout_s = 5
    with pytest.raises(errors.PageError) as e:
        asyncio.run(page.goto("http://a/next"))
    assert str(e.value) == said


def test_the_browsers_own_favicon_request_reaches_no_listener():
    """pyppeteer on Chromium announces no favicon, and neither does Playwright: the request the browser makes on its own
    arrived as `request`, at times before `goto` returned, and a program that counted requests counted one more."""
    lifecycle = SimpleNamespace(favicons=FaviconRequests())
    page = object.__new__(Page)
    page._engine = SimpleNamespace(main_frame_id="main", lifecycle=lifecycle)
    page._requests, page._navigations, seen = {}, {}, []
    page.emit_threadsafe = lambda name, request: seen.append((name, request.url))
    for url, request_id in (("http://lab/", "1"), ("http://lab/favicon.ico", "2")):
        for method, params in (
                ("Network.requestWillBeSent", {"requestId": request_id, "url": url, "method": "GET", "headers": [],
                                               "frameId": "main"}),
                ("Network.responseReceived", {"requestId": request_id, "status": 200, "headers": []}),
                ("Network.requestFinished", {"requestId": request_id})):
            lifecycle.favicons.see(method, params)  # the lifecycle reads each event before the page does
            page._on_event(method, params)
    assert seen == [(name, "http://lab/") for name in ("request", "response", "requestfinished")]


def test_a_wait_for_a_selector_ends_after_a_command_sent_while_it_waited():
    """The engine answers the wait while it is still running the script that added the node, so the two answers are on
    their way together: pyppeteer's `WaitTask` asks the page once more (`s => !s`) before it resolves, and a caller that
    awaited its own `evaluate` still finds the wait pending."""
    appeared, answered = threading.Event(), threading.Event()

    def call_raw(context, declaration, arguments, **options):
        if declaration == "add":
            appeared.set()
            time.sleep(0.2)  # the wait's answer is out, this one is still on its way
            answered.set()
            return {"value": None}
        if declaration == "s => !s":
            assert answered.wait(5)
            time.sleep(0.05)
            return {"value": False}
        appeared.wait(5)
        return {"type": "object", "subtype": "node", "objectId": "node"}

    async def scenario():
        engine = SimpleNamespace(
            lifecycle=SimpleNamespace(frame=lambda frame_id: object()),
            injected=SimpleNamespace(context_id=lambda frame_id: "utility", call_raw=call_raw))
        loop = asyncio.get_running_loop()
        page = SimpleNamespace(_loop=loop, _engine=engine)
        frame = object.__new__(Frame)
        frame._page, frame._id = page, "main"
        wait, done = frame.waitForSelector("div"), []
        wait.add_done_callback(lambda _: done.append(True))
        await asyncio.sleep(0.05)
        await asyncio.to_thread(call_raw, "utility", "add", [])
        assert not done
        await wait

    asyncio.run(scenario())
