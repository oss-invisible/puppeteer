"""`waitForFunction(polling='mutation')` asks the predicate again when the
document mutates, and not on a timer."""
import asyncio
import threading
from types import SimpleNamespace

import pytest

from invisible_puppeteer import errors
from invisible_puppeteer import page as page_module
from invisible_puppeteer._inorder import Writer


class Reply:
    def __init__(self, value):
        self.value = value

    def closed(self):
        return False

    def result(self):
        return self.value


class Document:
    """The observers of the utility world and the calls made on them."""

    def __init__(self):
        self.watches = []
        self.held = None  # a list when the answers to the arming are withheld

    def context_id(self, frame_id, *, timeout=None):
        return "utility"

    def call_raw_async(self, context_id, declaration, args, *, on_done=None, **kwargs):
        if not args:
            self.watches.append({"mutated": False, "waiting": [], "disconnected": False, "released": False})
            reply = Reply({"objectId": len(self.watches) - 1})
            if self.held is None:
                on_done(reply)
            else:
                self.held.append(lambda: on_done(reply))
            return
        watch = self.watches[args[0]["objectId"]]
        if "disconnect" in declaration:
            watch["disconnected"] = True
            self._answer(watch)
        elif watch["mutated"]:
            on_done(None)
        else:
            watch["waiting"].append(on_done)

    def release(self, context_id, object_id):
        self.watches[object_id]["released"] = True

    def mutate(self):
        for watch in self.watches:
            if not watch["disconnected"]:
                self._answer(watch)

    def _answer(self, watch):
        watch["mutated"] = True
        waiting, watch["waiting"] = watch["waiting"], []
        for on_done in waiting:
            on_done(None)


def frame_of(document, predicate):
    """A frame whose predicate is `predicate()`, in the caller's world."""
    frame = page_module.Frame.__new__(page_module.Frame)
    frame._id = "main"
    frame._page = SimpleNamespace(_engine=SimpleNamespace(
        injected=document, lifecycle=SimpleNamespace(frame=lambda fid: object())),
        _writer=Writer(), _timeout_s=30)

    def evaluation(*args, **kwargs):  # written in the frame's line, as the real one
        def write(on_done):
            on_done(Reply({"type": "boolean", "value": predicate()}))

        return frame._page._writer.send("main", "evaluate", lambda: True, write)

    async def handle(remote):
        return remote

    frame._evaluation = evaluation
    frame._handle = handle
    return frame


def wait(frame, timeout):
    return asyncio.run(frame._wait_for_predicate("() => x", {"polling": "mutation", "timeout": timeout}, ()))


def assert_all_taken_down(document):
    assert all(watch["disconnected"] and watch["released"] for watch in document.watches)


def test_a_mutation_between_the_answer_and_the_wait_is_not_lost():
    document = Document()
    asked = []

    def predicate():
        asked.append(None)
        if len(asked) == 1:
            document.mutate()  # after the predicate was read, before the wait begins
            return False
        return True

    assert wait(frame_of(document, predicate), 5000) == {"type": "boolean", "value": True}
    assert len(asked) == 2
    assert_all_taken_down(document)


def test_without_a_mutation_the_predicate_is_asked_once():
    document = Document()
    asked = []

    def predicate():
        asked.append(None)
        return False

    with pytest.raises(errors.TimeoutError, match="Waiting for function failed: timeout 300ms exceeds."):
        wait(frame_of(document, predicate), 300)
    assert len(asked) == 1
    assert_all_taken_down(document)


def test_the_predicate_leaves_before_the_observer_has_answered():
    """What the program sends after the call reaches the page after the predicate, as in pyppeteer."""
    document = Document()
    document.held = []
    asked = threading.Event()

    def predicate():
        asked.set()
        return False

    async def main():
        task = asyncio.ensure_future(frame_of(document, predicate)._wait_for_predicate(
            "() => x", {"polling": "mutation", "timeout": 500}, ()))
        assert await asyncio.to_thread(asked.wait, 10)
        for answer in document.held:
            answer()
        with pytest.raises(errors.TimeoutError):
            await task

    asyncio.run(main())
    assert len(document.watches) == 1
    assert_all_taken_down(document)
