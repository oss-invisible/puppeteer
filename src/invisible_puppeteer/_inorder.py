"""Commands written in the order they were asked, and answered in the order they came.

⛔ WHY NOT `_bridge.run`. It waits for a reply on a thread of the pool, one thread per call: two replies that reach the pipe
together wake two threads, and the coroutine whose reply came second may resume first. pyppeteer reads its socket on the event
loop and lets the loop turn once after each message, so a program sees `evaluate` calls and `waitForFunction` polls end in the
order the browser answered them. Here the same order comes from the one place that has it, the connection's reader
(`on_done`), and the loop is handed one reply per turn.

⛔ AND WHY A THREAD STILL WRITES. Finding the caller's world and carrying a node into it wait for the browser, which must not
happen on the loop. One thread per page does it, so a call whose world is not there yet holds the calls of that page made after
it, and none of them overtakes it.
"""
from __future__ import annotations

import asyncio
import weakref
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable


class _Delivery:
    """The replies of one event loop, handed to their callers one per turn of the loop."""

    def __init__(self) -> None:
        self._queue: deque = deque()

    def put(self, future: "asyncio.Future", take: Callable[[], Any]) -> None:
        """On the loop. `take()` gives the value of `future`, or raises its error."""
        self._queue.append((future, take))
        if len(self._queue) == 1:
            future.get_loop().call_soon(self._step)

    def _step(self) -> None:
        future, take = self._queue[0]
        # ⛔ A CANCELLED CALL IS DROPPED HERE: nothing is set on its future, so nothing is left to be retrieved
        if not future.done():
            try:
                future.set_result(take())
            except Exception as error:
                future.set_exception(error)
        self._queue.popleft()
        if self._queue:
            future.get_loop().call_soon(self._step)


_deliveries: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()


def _delivery(loop: "asyncio.AbstractEventLoop") -> _Delivery:
    found = _deliveries.get(loop)
    if found is None:
        found = _deliveries[loop] = _Delivery()
    return found


def _raise(error: BaseException) -> Callable[[], Any]:
    def take():
        raise error
    return take


class Writer:
    """The one thread that writes the commands of a page."""

    def __init__(self) -> None:
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pyppeteer-write")

    def send(self, write: Callable[[Callable], Any]) -> "asyncio.Future":
        """`write(on_done)` runs on the writer's thread and sends the command with that `on_done` (`send_async` of the core, which
        puts it in place before the command leaves: added after, a fast reply is announced out of its place). The future takes
        the reply.

        ⛔ NOT A COROUTINE: the place in the writer's queue is taken at the call, and a call cancelled before its turn is still
        written, as pyppeteer's is (it writes before its caller can cancel)."""
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        delivery = _delivery(loop)

        def answered(pending) -> None:
            loop.call_soon_threadsafe(delivery.put, future, pending.result)

        def job() -> None:
            try:
                write(answered)
            except Exception as error:
                loop.call_soon_threadsafe(delivery.put, future, _raise(error))

        self._pool.submit(job)
        return future
