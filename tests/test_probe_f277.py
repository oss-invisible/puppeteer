"""PROBE (branch only): who resumes first when two replies are read together.

Each client talks to a fake browser that holds two commands and answers both
in a chosen order, in one write (or 5 ms apart). Ours is the real core reader
over an OS pipe and the real Frame; stock is pyppeteer 1.0.2 over a websocket.
"""
import asyncio
import json
import os
import threading
import time
from collections import Counter
from types import SimpleNamespace

from invisible_core.juggler.connection import Connection
from invisible_core.juggler.injected import InjectedScript
from invisible_puppeteer.page import Frame

ROUNDS = 200


class Held:
    """Which commands are held back, and in what order to answer them."""

    def __init__(self):
        self.order = ()
        self.apart = 0.0
        self.got = {}


def run_ours(scenario, order, apart):
    cmd_r, cmd_w = os.pipe()
    rep_r, rep_w = os.pipe()
    held = Held()
    held.order, held.apart = order, apart

    def reply(msg, result):
        return json.dumps({"id": msg["id"], "result": result}).encode() + b"\0"

    def browser():
        buffer = b""
        while True:
            chunk = os.read(cmd_r, 65536)
            if not chunk:
                return
            buffer += chunk
            while b"\0" in buffer:
                raw, buffer = buffer.split(b"\0", 1)
                msg = json.loads(raw)
                if msg["method"] == "Runtime.callFunction":
                    held.got["wait"] = reply(msg, {"result": {"type": "boolean", "value": True}})
                elif msg["method"] == "Runtime.evaluate":
                    held.got[msg["params"]["expression"]] = reply(
                        msg, {"result": {"type": "number", "value": 1}})
                if all(k in held.got for k in held.order):
                    replies = [held.got.pop(k) for k in held.order]
                    if held.apart:
                        os.write(rep_w, replies[0])
                        time.sleep(held.apart)
                        os.write(rep_w, replies[1])
                    else:
                        os.write(rep_w, b"".join(replies))

    server = threading.Thread(target=browser, daemon=True)
    server.start()
    conn = Connection(cmd_w, rep_r)
    inj = InjectedScript(conn, "s")
    inj.caller_context = lambda frame_id, timeout=None: "c"
    engine = SimpleNamespace(injected=inj, lifecycle=SimpleNamespace(frame=lambda i: object()))
    frame = Frame(SimpleNamespace(_engine=engine, _timeout_s=30), "f")

    async def main():
        seen = Counter()
        for _ in range(ROUNDS):
            seen[await scenario(frame)] += 1
        return seen

    try:
        return asyncio.run(main())
    finally:
        conn.close()


def run_stock(scenario, order, apart):
    import websockets
    from pyppeteer.connection import Connection as CDPConnection
    from pyppeteer.execution_context import ExecutionContext, JSHandle
    from pyppeteer.frame_manager import Frame as StockFrame

    held = Held()
    held.order, held.apart = order, apart

    async def browser(ws, path=None):
        async for raw in ws:
            msg = json.loads(raw)
            params = msg["params"]
            decl = params.get("functionDeclaration", "")

            def reply(value, msg=msg):
                return json.dumps({"id": msg["id"], "result": {
                    "result": {"type": "boolean", "value": value}}})

            if "waitForPredicatePageFunction" in decl:
                await ws.send(reply(True))
                continue
            if decl.startswith("s => !s"):
                held.got["wait"] = reply(False)
            else:
                held.got[params["expression"].split("\n")[0]] = reply(True)
            if all(k in held.got for k in held.order):
                first, second = [held.got.pop(k) for k in held.order]
                await ws.send(first)
                if held.apart:
                    await asyncio.sleep(held.apart)
                await ws.send(second)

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

        server = threading.Thread(target=serve, daemon=True)
        server.start()
        assert ready.wait(10)
        loop = asyncio.get_running_loop()
        conn = CDPConnection("ws://127.0.0.1:%d" % port[0], loop)
        context = ExecutionContext(conn, {"id": 1}, lambda o: JSHandle(context, conn, o))
        frame = StockFrame(conn, None, "f")
        frame._setDefaultContext(context)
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
    """The shape of test_wait_for_function_arg_element: did the wait's done
    callback run before the caller of `evaluate` went on?"""
    done = []
    fut = asyncio.ensure_future(frame.waitForFunction("() => true", {}))
    fut.add_done_callback(lambda f: done.append(1))
    await frame.evaluate("e")
    flag = bool(done)
    await fut
    return "wait first" if flag else "evaluate first"


async def two_evaluates(frame):
    """Which of two awaiting coroutines goes on first."""
    woke = []

    async def one(name):
        await frame.evaluate(name)
        woke.append(name)

    await asyncio.gather(one("a"), one("b"))
    return "%s first" % woke[0]


def test_probe():
    rows = []
    for label, scenario, orders in (
            ("wait+evaluate", wait_and_evaluate, (("wait", "e"), ("e", "wait"))),
            ("evaluate a+b", two_evaluates, (("a", "b"), ("b", "a")))):
        for order in orders:
            for apart in (0.0, 0.005):
                for side, run in (("ours", run_ours), ("stock", run_stock)):
                    seen = run(scenario, order, apart)
                    rows.append("%-14s answered %-9s then %-5s %-9s %-6s %s" % (
                        label, order[0], order[1], "together" if not apart else "5ms apart",
                        side, dict(seen)))
                    print(rows[-1], flush=True)
    assert len(rows) == 16
