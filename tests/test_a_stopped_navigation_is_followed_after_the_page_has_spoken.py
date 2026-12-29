"""The engine says a navigation is stopped before the page's process says what
took its place, so the client asks that process once before it decides.

The double hands the stop to the wait first, and the replacing navigation only
when the client's barrier reaches the page: a client that decides at the stop
raises where pyppeteer follows. With nothing in the stopped navigation's place
(`window.stop()`) the error is the one it always was.
"""
from __future__ import annotations

import asyncio
import threading
import types
from unittest.mock import MagicMock

import pytest

from invisible_core.juggler.lifecycle import (Lifecycle, NavigationError,
                                              NavigationMark)
from invisible_puppeteer import errors
from invisible_puppeteer.page import Page


class _Lifecycle:
    """One main frame whose navigation "1" is stopped."""

    def __init__(self):
        self.navigation = "0"

    def mark(self, frame_id):
        return NavigationMark(self.navigation, 0, 0)

    def goto(self, url, **kwargs):
        self.navigation = "1"
        raise NavigationError("NS_BINDING_ABORTED", "1")

    def wait_for_new_navigation(self, frame_id, since, state, **kwargs):
        if since.navigation == "0":
            self.navigation = "1"
            raise NavigationError("NS_BINDING_ABORTED", "1")
        assert self.navigation != since.navigation, "nothing to wait for"
        return self.navigation


class _Injected:
    def __init__(self, lifecycle, replacement):
        self.lifecycle = lifecycle
        self.replacement = replacement
        self.barriers = 0

    def evaluate(self, frame_id, expression, *, timeout):
        self.barriers += 1
        if self.replacement is not None:
            self.lifecycle.navigation = self.replacement
        return 0


class _History:
    def __init__(self, replacement):
        self.lifecycle = _Lifecycle()
        self.injected = _Injected(self.lifecycle, replacement)
        self.main_frame_id = "main"

    def send(self, command, params):
        return {"success": True}


def _page(replacement):
    engine = _History(replacement)
    page = types.SimpleNamespace(
        _engine=engine, _navigation_timeout_s=5.0, _navigations={},
        _navigation_response=lambda navigation: navigation,
        _history=None)
    page._challenged = lambda before, error: Page._challenged(page, before, error)
    return page


def _call(page, name):
    if name == "goto":
        return Page.goto(page, "http://127.0.0.1/new")
    if name == "reload":
        page._history = lambda command, options: Page._history(page, command, options)
        return Page.reload(page)
    return Page.waitForNavigation(page)


CALLS = ("goto", "reload", "waitForNavigation")


@pytest.mark.parametrize("name", CALLS)
def test_the_navigation_that_took_the_place_is_the_answer(name):
    page = _page("2")
    assert asyncio.run(_call(page, name)) == "2"
    assert page._engine.injected.barriers == 1


@pytest.mark.parametrize("name", CALLS)
def test_a_stop_with_nothing_in_its_place_raises_as_before(name):
    page = _page(None)
    kind = errors.PageError if name == "goto" else errors.PyppeteerError
    with pytest.raises(kind, match="NS_BINDING_ABORTED"):
        asyncio.run(_call(page, name))
    assert page._engine.injected.barriers == 1


def _loaded_page(replaced):
    """The real Lifecycle of the core on a frame that has already committed
    and loaded the page being left, as every browser in use has."""
    connection = MagicMock()
    connection.delivered = 1
    connection.ends_waits.return_value = False
    life = Lifecycle(connection, "session")

    def say(method, **params):
        connection.delivered += 1
        life._on_event(method, dict(params, frameId="main"))

    def document(navigation, url):
        say("Page.navigationStarted", navigationId=navigation)
        say("Page.navigationCommitted", navigationId=navigation, url=url)
        say("Page.eventFired", name="load")

    document("left", "http://127.0.0.1/old")

    def send_placed(*a, **k):
        after = connection.delivered
        say("Page.navigationStarted", navigationId="ours")
        say("Page.navigationAborted", navigationId="ours",
            errorText="NS_BINDING_ABORTED")
        return {"navigationId": "ours"}, after

    connection.send_placed.side_effect = send_placed

    def round_trip(*a, **k):
        replaced(say, document)

    engine = types.SimpleNamespace(
        main_frame_id="main", lifecycle=life,
        injected=types.SimpleNamespace(evaluate=round_trip))
    page = types.SimpleNamespace(
        _engine=engine, _navigation_timeout_s=1.0, _navigations={},
        _navigation_response=lambda navigation: navigation)
    page._challenged = lambda before, error: Page._challenged(page, before, error)
    return page


def test_the_document_that_took_the_place_is_the_answer_once_loaded():
    page = _loaded_page(
        lambda say, document: document("theirs", "http://127.0.0.1/theirs"))
    assert asyncio.run(Page.goto(page, "http://127.0.0.1/new")) == "theirs"


def test_the_page_left_is_not_taken_for_the_document_after_ours():
    """The navigation in ours' place has started and never commits: the wait
    is for its document, not for the one the frame already had."""
    page = _loaded_page(lambda say, document: say(
        "Page.navigationStarted", navigationId="theirs"))
    with pytest.raises(errors.TimeoutError):
        asyncio.run(Page.goto(page, "http://127.0.0.1/new"))


def _two_stops(call, committed, load_later):
    """Three documents: ours, the second which takes its place and is stopped
    before its load, the third which the page starts after the core has judged
    that second stop. Returns the answer and whether the third had loaded."""
    heard = []
    loaded = threading.Event()

    def third(say):
        say("Page.navigationCommitted", navigationId="third",
            url="http://127.0.0.1/third")
        loaded.set()
        say("Page.eventFired", name="load")

    def replaced(say, document):
        heard.append(None)
        if len(heard) == 1:
            say("Page.navigationStarted", navigationId="second")
            if committed:
                say("Page.navigationCommitted", navigationId="second",
                    url="http://127.0.0.1/second")
            say("Page.navigationAborted", navigationId="second",
                errorText="NS_BINDING_ABORTED")
        elif len(heard) == 2:
            say("Page.navigationStarted", navigationId="third")
            if load_later:
                threading.Timer(0.2, third, [say]).start()
            else:
                third(say)

    page = _loaded_page(replaced)
    if call == "waitForNavigation":
        # The page's own navigation, started and stopped after the mark.
        life = page._engine.lifecycle
        mark = life.mark

        def mark_then_navigate(frame_id):
            life.mark = mark
            since = mark(frame_id)
            life.c.send_placed()
            return since

        life.mark = mark_then_navigate
    answer = asyncio.run(_call(page, call))
    assert len(heard) == 2
    return answer, loaded.is_set()


@pytest.mark.parametrize("load_later", (False, True))
@pytest.mark.parametrize("committed", (True, False))
@pytest.mark.parametrize("call", ("goto", "waitForNavigation"))
def test_a_second_stop_is_followed_to_the_third_document(call, committed,
                                                        load_later):
    assert _two_stops(call, committed, load_later) == ("third", True)
