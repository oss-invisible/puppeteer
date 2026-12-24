"""Replies reach the program in the order the browser answered them, as in pyppeteer (`_inorder`).

The known-bad input, measured on 2026-12-23 on GitHub's runners: a `waitForFunction` poll and an `evaluate` sent after it,
answered in the same write, ended in the other order in 185 of 200 rounds on Linux and 200 of 200 on Windows, two `evaluate`
calls in up to 191 of 200; pyppeteer 1.0.2 on the same replies, 0. Both calls waited for their reply on a thread of the pool.

Each client talks to a fake browser that holds two commands and answers both in a chosen order, in one write. Ours is the real
core reader over an OS pipe and the real Frame; stock is pyppeteer 1.0.2 over a websocket.

⛔ THE KNOWN LIMIT IS MEASURED HERE TOO: queries, `click` and `goto` still wait on a thread each (`_bridge.run`), so two of them
answered together may end in either order, where pyppeteer keeps the browser's. `querySelector` stands for them.
"""
from __future__ import annotations

import asyncio
import gc
import json
import os
import threading
from collections import Counter
from types import SimpleNamespace

import pytest
import websockets
from pyppeteer.connection import Connection as CDPConnection
from pyppeteer.element_handle import ElementHandle as StockElement
from pyppeteer.execution_context import ExecutionContext, JSHandle
from pyppeteer.frame_manager import Frame as StockFrame

from invisible_core.juggler.connection import Connection
from invisible_core.juggler.injected import InjectedScript
from invisible_puppeteer import _inorder, errors
from invisible_puppeteer._inorder import Writer
from invisible_puppeteer.browser import Browser
from invisible_puppeteer.element_handle import ElementHandle
from invisible_puppeteer.page import Frame

# the timeout bounds a hang: no outcome here is decided by seconds
pytestmark = [pytest.mark.integration, pytest.mark.timeout(60)]

ROUNDS = 200


def _our_reply(msg, held):
    """(the key this command is held under, the result of its reply)."""
    method, params = msg["method"], msg["params"]
    if method == "Runtime.evaluate":
        return params["expression"], {"result": {"type": "number", "value": 1}}
    if method == "Runtime.getObjectProperties":
        # the last round trip of a query: its list of matches
        return params["objectId"].split("-", 1)[1], {"properties": []}
    if method == "Runtime.callFunction" and len(params["args"]) == 3 and params["returnByValue"] is False \
            and "querySelectorAll" in params["functionDeclaration"]:
        return None, {"result": {"type": "object", "objectId": "array-" + params["args"][2]["value"]}}
    if method == "Runtime.callFunction":
        return "wait", {"result": {"type": "boolean", "value": True}}
    return None, None


class _OurPage(SimpleNamespace):
    """The attributes of a Page a Frame reads; its loop is the one of the test."""

    @property
    def _loop(self):
        return asyncio.get_running_loop()


class OurBrowser:
    """The browser's end of the pipe of our client, and a Frame that talks to it."""

    def __init__(self, order=()):
        cmd_r, cmd_w = os.pipe()
        rep_r, self.replies = os.pipe()
        self.order, self.held, self.seen = order, {}, []
        self.server = threading.Thread(target=self._serve, args=(cmd_r,), daemon=True)
        self.server.start()
        self.connection = Connection(cmd_w, rep_r)
        self.injected = InjectedScript(self.connection, "s")
        self.injected.caller_context = lambda frame_id, timeout=None: "c"
        self.injected.context_id = lambda frame_id, timeout=None: "u"
        engine = SimpleNamespace(injected=self.injected, lifecycle=SimpleNamespace(frame=lambda i: object()))
        self.page = _OurPage(_engine=engine, _timeout_s=30, _writer=Writer())
        self.frame = Frame(self.page, "f")
        self.frame.other = Frame(self.page, "g")

    def answer(self, *replies):
        os.write(self.replies, b"".join(json.dumps(r).encode() + b"\0" for r in replies))

    def _serve(self, commands):
        buffer = b""
        while True:
            chunk = os.read(commands, 65536)
            if not chunk:
                return
            buffer += chunk
            while b"\0" in buffer:
                raw, buffer = buffer.split(b"\0", 1)
                msg = json.loads(raw)
                self.seen.append(msg)
                key, result = _our_reply(msg, self.held)
                if result is None:
                    continue
                reply = {"id": msg["id"], "result": result}
                if key is None:
                    self.answer(reply)
                    continue
                self.held[key] = reply
                if self.order and all(k in self.held for k in self.order):
                    self.answer(*[self.held.pop(k) for k in self.order])

    def close(self):
        self.connection.close()


def run_ours(scenario, order):
    browser = OurBrowser(order)

    async def main():
        seen = Counter()
        for _ in range(ROUNDS):
            seen[await scenario(browser.frame)] += 1
        return seen

    try:
        return asyncio.run(main())
    finally:
        browser.close()


def run_stock(scenario, order):
    held = {}

    async def browser(ws, path=None):
        async for raw in ws:
            msg = json.loads(raw)
            params = msg["params"]
            decl = params.get("functionDeclaration", "")

            def reply(remote, msg=msg):
                return json.dumps({"id": msg["id"], "result": {"result": remote}})

            if "waitForPredicatePageFunction" in decl:
                await ws.send(reply({"type": "boolean", "value": True}))
                continue
            if decl.startswith("s => !s"):
                held["wait"] = reply({"type": "boolean", "value": False})
            elif "element.querySelector" in decl:
                held[params["arguments"][1]["value"]] = reply({"type": "object", "subtype": "null", "value": None})
            else:
                held[params["expression"].split("\n")[0]] = reply({"type": "boolean", "value": True})
            if all(k in held for k in order):
                for message in [held.pop(k) for k in order]:
                    await ws.send(message)

    async def main():
        # the fake browser has its own thread and loop: the client's loop holds only the client
        ready, port, stop = threading.Event(), [], threading.Event()

        def serve():
            async def run():
                async with websockets.serve(browser, "127.0.0.1", 0) as srv:
                    port.append(srv.sockets[0].getsockname()[1])
                    ready.set()
                    while not stop.is_set():
                        await asyncio.sleep(0.02)
            asyncio.run(run())

        threading.Thread(target=serve, daemon=True).start()
        assert ready.wait()
        loop = asyncio.get_running_loop()
        conn = CDPConnection("ws://127.0.0.1:%d" % port[0], loop)
        context = ExecutionContext(conn, {"id": 1}, lambda o: JSHandle(context, conn, o))
        frame = StockFrame(conn, None, "f")
        frame._setDefaultContext(context)
        other = ExecutionContext(conn, {"id": 2}, lambda o: JSHandle(other, conn, o))
        frame.other = StockFrame(conn, None, "g")
        frame.other._setDefaultContext(other)
        frame._documentPromise = StockElement(context, conn, {"objectId": "document"}, None, None)
        while not conn._connected:
            await asyncio.sleep(0.01)
        seen = Counter()
        for _ in range(ROUNDS):
            seen[await scenario(frame)] += 1
        await conn.dispose()
        stop.set()
        return seen

    return asyncio.run(main())


async def wait_and_evaluate(frame):
    """The shape of upstream's test_wait_for_function_arg_element: did the wait's done callback run before the caller of
    `evaluate` went on?"""
    done = []
    fut = asyncio.ensure_future(frame.waitForFunction("() => true", {}))
    fut.add_done_callback(lambda f: done.append(1))
    await frame.evaluate("e")
    flag = bool(done)
    await fut
    return "wait" if flag else "e"


async def selector_wait_and_evaluate(frame):
    """The shape of upstream's `TestWaitForXPath::test_specified_frame`: is a selector wait done when the caller of a later
    `evaluate` goes on?"""
    done = []
    fut = asyncio.ensure_future(frame.waitForSelector("div"))
    fut.add_done_callback(lambda f: done.append(1))
    await frame.evaluate("e")
    flag = bool(done)
    await fut
    return "wait" if flag else "e"


async def _first_of_two(call):
    """Which of two awaiting coroutines goes on first."""
    woke = []

    async def one(name):
        await call(name)
        woke.append(name)

    await asyncio.gather(one("a"), one("b"))
    return woke[0]


async def two_evaluates(frame):
    return await _first_of_two(frame.evaluate)


async def two_frames(frame):
    """One evaluate on each of two frames."""
    return await _first_of_two(lambda name: (frame if name == "a" else frame.other).evaluate(name))


async def two_queries(frame):
    return await _first_of_two(frame.querySelector)


@pytest.mark.parametrize("scenario,order", [
    (wait_and_evaluate, ("wait", "e")), (wait_and_evaluate, ("e", "wait")),
    (selector_wait_and_evaluate, ("wait", "e")), (selector_wait_and_evaluate, ("e", "wait")),
    (two_evaluates, ("a", "b")), (two_evaluates, ("b", "a")),
    (two_frames, ("a", "b")), (two_frames, ("b", "a"))])
def test_the_call_answered_first_goes_on_first_as_in_pyppeteer(scenario, order):
    stock = run_stock(scenario, order)
    assert stock == {order[0]: ROUNDS}, stock
    assert run_ours(scenario, order) == stock


def run_ours_with_the_first_answer_held(order):
    """Two queries of ours, the thread of the one answered first held until the other caller has gone on: the order a query
    waiting on its own thread cannot keep, forced instead of left to the scheduler."""
    browser = OurBrowser(order)
    other_went_on = threading.Event()
    properties = browser.injected.properties

    def held(context_id, object_id, *args, **kwargs):
        found = properties(context_id, object_id, *args, **kwargs)
        if object_id == "array-" + order[0]:
            other_went_on.wait()
        return found

    browser.injected.properties = held

    async def main():
        seen = Counter()
        for _ in range(ROUNDS):
            other_went_on.clear()
            woke = []

            async def one(name):
                await browser.frame.querySelector(name)
                woke.append(name)
                other_went_on.set()

            await asyncio.gather(one("a"), one("b"))
            seen[woke[0]] += 1
        return seen

    try:
        return asyncio.run(main())
    finally:
        other_went_on.set()
        browser.close()


def test_the_known_limit_two_queries_answered_together_may_end_in_either_order():
    """The declared difference: red when pyppeteer stops keeping the order, and red when ours starts to (the held caller then
    keeps the other one waiting, and the test ends at its timeout: the limit leaves the CHANGELOG and this becomes one more
    case of the test above)."""
    for order in (("a", "b"), ("b", "a")):
        stock = run_stock(two_queries, order)
        assert stock == {order[0]: ROUNDS}, stock
        assert run_ours_with_the_first_answer_held(order) == {order[1]: ROUNDS}


def test_a_call_whose_world_is_not_there_yet_is_not_overtaken_by_the_next():
    browser = OurBrowser()
    born = threading.Event()
    written, asked = [], []
    write = browser.connection._write

    def recorded(message, *args, **kwargs):
        written.append(message["params"].get("expression"))
        return write(message, *args, **kwargs)

    def caller_context(frame_id, timeout=None):
        if frame_id == "g":
            return "c"
        if timeout == 0:
            if not born.is_set():
                raise TimeoutError("not there yet")
            return "c"
        # (the thread that asks, what had been written by then)
        asked.append((threading.get_ident(), list(written)))
        if len(asked) == 1:
            born.wait()
        return "c"

    browser.connection._write = recorded
    browser.injected.caller_context = caller_context

    async def main():
        first = asyncio.ensure_future(browser.frame.evaluate("first"))
        second = asyncio.ensure_future(browser.frame.evaluate("second"))
        # a call of another frame, made last: once it is written the writer has placed the two before it
        other = asyncio.ensure_future(browser.frame.other.evaluate("other"))
        while not any(m["params"].get("expression") == "other" for m in browser.seen) or not asked:
            await asyncio.sleep(0.01)
        born.set()
        while len(browser.seen) < 3:
            await asyncio.sleep(0.01)
        assert [m["params"]["expression"] for m in browser.seen] == ["other", "first", "second"]
        assert asked[0][1] in ([], ["other"]) and asked[1][1] == ["other", "first"]
        assert asked[0][0] == asked[1][0]
        browser.answer(*[{"id": m["id"], "result": {"result": {"value": 1}}} for m in browser.seen])
        assert await asyncio.gather(first, second, other) == [1, 1, 1]

    try:
        asyncio.run(main())
    finally:
        born.set()
        browser.close()


def test_a_cancelled_call_leaves_nothing_behind():
    browser = OurBrowser()
    complaints = []

    async def answered(expression):
        while not any(m["params"]["expression"] == expression for m in browser.seen):
            await asyncio.sleep(0.01)
        msg = next(m for m in browser.seen if m["params"]["expression"] == expression)
        browser.answer({"id": msg["id"], "error": {"message": "refused"}})

    async def main():
        asyncio.get_running_loop().set_exception_handler(lambda loop, context: complaints.append(context))
        cancelled = asyncio.ensure_future(browser.frame.evaluate("cancelled"))
        await asyncio.sleep(0)
        cancelled.cancel()
        # written as pyppeteer writes it: before its caller could cancel
        await answered("cancelled")
        after = asyncio.ensure_future(browser.frame.evaluate("after"))
        await answered("after")
        with pytest.raises(errors.NetworkError):
            await after
        assert cancelled.cancelled()
        # the replies are handed over one per turn, in order: "after" has ended, so the cancelled one has gone by
        gc.collect()
        loop_queue = _inorder._delivery(asyncio.get_running_loop())._queue
        assert not loop_queue and not browser.connection._callbacks

    try:
        asyncio.run(main())
    finally:
        browser.close()
    assert complaints == []


def test_ready_calls_on_two_frames_are_written_in_the_order_they_were_made():
    browser = OurBrowser()
    expressions = [str(i) for i in range(40)]

    async def main():
        calls = [asyncio.ensure_future((browser.frame if i % 2 else browser.frame.other).evaluate(e))
                 for i, e in enumerate(expressions)]
        while len(browser.seen) < len(calls):
            await asyncio.sleep(0.01)
        assert [m["params"]["expression"] for m in browser.seen] == expressions
        browser.answer(*[{"id": m["id"], "result": {"result": {"value": 1}}} for m in browser.seen])
        await asyncio.gather(*calls)

    try:
        asyncio.run(main())
    finally:
        browser.close()


@pytest.mark.parametrize("waits_for", ["world", "node"])
def test_a_call_that_has_to_wait_does_not_hold_the_other_frames(waits_for):
    """Frame "f" waits: its world is not there, or the node it is given is not carried yet. A later call of "f" follows it; a
    call of "g" goes on. Asked to wait on the writer's own thread, the stub refuses: that is the one that must stay free."""
    browser = OurBrowser()
    release = threading.Event()
    held_the_writer = []

    def waits():
        if threading.current_thread().name.startswith("pyppeteer-write_"):
            held_the_writer.append(True)
            raise errors.PyppeteerError("the writer of the page was held")
        release.wait()

    def caller_context(frame_id, timeout=None):
        if frame_id == "f" and waits_for == "world" and not release.is_set():
            if timeout == 0:
                raise TimeoutError("not there yet")
            waits()
        return "c"

    def node_to_caller(frame_id, element):
        waits()
        return "carried"

    browser.injected.caller_context = caller_context
    browser.injected.node_to_caller = node_to_caller
    element = ElementHandle(browser.frame, "node")

    def written():
        return [m["params"].get("expression") for m in browser.seen if m["method"] != "Runtime.disposeObject"]

    async def main():
        if waits_for == "world":
            first = asyncio.ensure_future(browser.frame.evaluate("first"))
        else:
            first = asyncio.ensure_future(browser.frame.evaluate("e => e", element))
        later = asyncio.ensure_future(browser.frame.evaluate("later"))
        other = asyncio.ensure_future(browser.frame.other.evaluate("other"))
        while "other" not in written() and not other.done():
            await asyncio.sleep(0.01)
        assert not held_the_writer and written() == ["other"]
        release.set()
        while len(written()) < 3:
            await asyncio.sleep(0.01)
        assert written()[2] == "later"
        browser.answer(*[{"id": m["id"], "result": {"result": {"value": 1}}}
                         for m in browser.seen if m["method"] != "Runtime.disposeObject"])
        assert await asyncio.gather(first, later, other) == [1, 1, 1]

    try:
        asyncio.run(main())
    finally:
        release.set()
        browser.close()


def test_the_loop_turns_while_the_error_of_a_closed_pipe_is_built():
    """A browser whose output does not end: building the error waits for its last lines (`ProcessOutput.settle`). The stub
    of that wait holds any thread but the loop's, and records a call from the loop."""
    browser = OurBrowser()
    entered, release = threading.Event(), threading.Event()
    on_the_loop, complaints = [], []

    async def main():
        loop_thread = threading.get_ident()
        asyncio.get_running_loop().set_exception_handler(lambda loop, context: complaints.append(context))

        def settle():
            if threading.get_ident() == loop_thread:
                on_the_loop.append(True)
                return
            entered.set()
            release.wait()

        browser.connection.output = SimpleNamespace(settle=settle, tail=lambda n=15: [])
        calls = [asyncio.ensure_future(browser.frame.evaluate(str(i))) for i in range(8)]
        while len(browser.seen) < len(calls):
            await asyncio.sleep(0.01)
        os.close(browser.replies)
        while not entered.is_set() and not on_the_loop:
            await asyncio.sleep(0.01)
        assert not on_the_loop, "the error was built on the event loop"
        assert not any(call.done() for call in calls)
        calls[1].cancel()
        release.set()
        ends = await asyncio.gather(*calls, return_exceptions=True)
        assert [type(e) for e in ends[2:]] == [errors.NetworkError] * 6 and "the pipe closed" in str(ends[0])
        gc.collect()

    try:
        asyncio.run(main())
    finally:
        release.set()
        browser.close()
    assert complaints == []


def test_the_writing_thread_leaves_with_the_page_and_a_later_call_says_so():
    def writers():
        return {t for t in threading.enumerate() if t.name.startswith("pyppeteer-write_")}

    for leaves in ("the tab is detached", "the browser is closed"):
        before = writers()
        browser = OurBrowser(("a",))
        page = browser.page
        page._gone, page._closed, page.emit_threadsafe = threading.Event(), False, lambda *a: None

        async def main():
            assert await browser.frame.evaluate("a") == 1
            own = writers() - before
            assert own
            if leaves == "the tab is detached":
                Browser._on_browser_event(SimpleNamespace(_pages={"t": page}, _pending=set(), _targets={}),
                                          "Browser.detachedFromTarget",
                                          {"targetId": "t"}, None)
            else:
                async def teardown():
                    pass
                await Browser.close(SimpleNamespace(_closed=False, _pages={"t": page}, emit=lambda *a: None,
                                                    _session=SimpleNamespace(_teardown=lambda: None)))
            for thread in own:
                thread.join(30)  # only a bound on a hang
                assert not thread.is_alive()
            for function, method in (("1", "Runtime.evaluate"), ("() => 1", "Runtime.callFunctionOn")):
                with pytest.raises(errors.NetworkError) as raised:
                    await browser.frame.evaluate(function)
                assert str(raised.value) == (
                    "Protocol Error (%s): Session closed. Most likely the page has been closed." % method)

        try:
            asyncio.run(main())
        finally:
            browser.close()


def test_a_call_whose_loop_has_closed_does_not_leave_its_frame_waiting():
    """A call that waits is written after its loop has closed, and its error has nobody to go to: the calls behind it and the
    ones made later on the same frame are still written."""
    writer = Writer()
    release = threading.Event()
    written = []

    def refuses(on_done):
        release.wait()
        raise errors.PyppeteerError("refused")

    async def first_loop():
        writer.send("f", "where", lambda: False, refuses)
        writer.send("f", "where", lambda: True, lambda on_done: written.append("behind"))
        writer._pool.submit(lambda: None).result()  # both are in the line of the frame

    async def second_loop():
        writer.send("f", "where", lambda: True, lambda on_done: written.append("later"))
        writer._pool.submit(lambda: None).result()

    try:
        asyncio.run(first_loop())
        lines = [t for t in threading.enumerate() if t.name == "pyppeteer-write-frame"]
        release.set()
        for thread in lines:
            thread.join(30)  # only a bound on a hang
        asyncio.run(second_loop())
        assert written == ["behind", "later"]
    finally:
        release.set()
        writer.close()
