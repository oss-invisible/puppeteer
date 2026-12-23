"""Commands written in the order they were asked, and answered in the order they came.

⛔ WHY NOT `_bridge.run`. It waits for a reply on a thread of the pool, one thread per call: two replies that reach the pipe
together wake two threads, and the coroutine whose reply came second may resume first. pyppeteer reads its socket on the event
loop and lets the loop turn once after each message, so a program sees `evaluate` calls and `waitForFunction` polls end in the
order the browser answered them. Here the same order comes from the one place that has it, the connection's reader
(`on_done`), and the loop is handed one reply per turn.

⛔ AND WHY A THREAD STILL WRITES. Finding the caller's world and carrying a node into it wait for the browser, which must not
happen on the loop. One thread per page writes, in the order of the calls. A call that has to wait (its frame's world is not there
yet, or a node must be carried) does not hold that thread: it goes to the line of its frame, where the later calls of that frame
follow it, and the calls of the other frames go on, as in pyppeteer, where each frame waits for its own context.

⛔ AND NOTHING BLOCKS THE LOOP. When the pipe has closed, building the error reads the browser's last lines and can wait a second
for them: that reply is read on a thread, and keeps its place in the order.
"""
from __future__ import annotations

import asyncio
import threading
import weakref
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict

from . import errors


class _Delivery:
    """The replies of one event loop, handed to their callers one per turn of the loop."""

    def __init__(self) -> None:
        self._queue: deque = deque()

    def put(self, future: "asyncio.Future", take: Callable[[], Any], reading: "asyncio.Future" = None) -> None:
        """On the loop. `take()` gives the value of `future`, or raises its error. With `reading`, not before it has ended."""
        self._queue.append((future, take, reading))
        if len(self._queue) == 1:
            future.get_loop().call_soon(self._step)

    def put_blocking(self, future: "asyncio.Future", take: Callable[[], Any]) -> None:
        """On the loop, for a `take` that can wait: it runs on a thread now, and the place in the order is kept for it."""
        reading = future.get_loop().run_in_executor(None, take)
        self.put(future, reading.result, reading)

    def _step(self) -> None:
        future, take, reading = self._queue[0]
        if reading is not None and not reading.done():
            reading.add_done_callback(lambda _: self._step())
            return
        # ⛔ A CANCELLED CALL IS DROPPED HERE: nothing is set on its future, so nothing is left to be retrieved
        if not future.done():
            try:
                future.set_result(take())
            except Exception as error:
                future.set_exception(error)
        elif reading is not None:
            reading.exception()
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
    """The one thread that writes the commands of a page, and the lines of the frames whose call has to wait."""

    def __init__(self) -> None:
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pyppeteer-write")
        self._lock = threading.Lock()
        self._lines: Dict[str, deque] = {}
        self._closed = False

    def close(self) -> None:
        """The page has left: the writing thread ends, without being waited for, and a call made from now on fails as
        pyppeteer's does once its session is gone."""
        with self._lock:
            self._closed = True
            self._pool.shutdown(wait=False)

    def send(self, frame_id: str, where: str, ready: Callable[[], bool],
             write: Callable[[Callable], Any]) -> "asyncio.Future":
        """`write(on_done)` sends the command with that `on_done` (`send_async` of the core, which puts it in place before the
        command leaves: added after, a fast reply is announced out of its place). The future takes the reply. `ready()` says,
        without waiting, whether `write` can run without waiting for the browser. `where` opens the error of a closed page, as
        pyppeteer words it.

        ⛔ NOT A COROUTINE: the place in the writer's queue is taken at the call, and a call cancelled before its turn is still
        written, as pyppeteer's is (it writes before its caller can cancel)."""
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        delivery = _delivery(loop)

        def closed_page() -> "errors.NetworkError":
            return errors.NetworkError("%s: Session closed. Most likely the page has been closed." % where)

        def answered(pending) -> None:
            if pending.closed():
                loop.call_soon_threadsafe(delivery.put_blocking, future, pending.result)
            else:
                loop.call_soon_threadsafe(delivery.put, future, pending.result)

        def run() -> None:
            try:
                if self._closed:
                    raise closed_page()
                write(answered)
            except Exception as error:
                loop.call_soon_threadsafe(delivery.put, future, _raise(error))

        def job() -> None:
            with self._lock:
                line = self._lines.get(frame_id)
                if line is not None:
                    line.append(run)
                    return
            if self._closed or ready():
                run()
                return
            with self._lock:
                self._lines[frame_id] = deque([run])
            threading.Thread(target=self._drain, args=(frame_id,), name="pyppeteer-write-frame", daemon=True).start()

        # under the lock: `close` comes from another thread, and nothing may be submitted after it
        with self._lock:
            if self._closed:
                future.set_exception(closed_page())
            else:
                self._pool.submit(job)
        return future

    def _drain(self, frame_id: str) -> None:
        """The line of one frame, in order, until it is empty."""
        while True:
            with self._lock:
                run = self._lines[frame_id][0]
            try:
                run()
            except Exception:
                pass  # the loop of that call is closed, so nobody is left to tell: the line goes on
            finally:
                with self._lock:
                    line = self._lines[frame_id]
                    line.popleft()
                    if not line:
                        del self._lines[frame_id]
            if not line:
                return
