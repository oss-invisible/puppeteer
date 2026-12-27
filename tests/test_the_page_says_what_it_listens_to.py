"""The engine tells nothing of a page's requests to a client that did not say it
listens to them, and what happened before it listened arrives marked `late`: on a
page over a fake engine, what is said to the lifecycle and what the program hears."""
import asyncio
from types import SimpleNamespace

import pytest

from invisible_core.juggler.favicon import FaviconRequests
from invisible_puppeteer import errors
from invisible_puppeteer.page import Page

pytestmark = pytest.mark.unit


def _page(loop=None):
    said = []
    lifecycle = SimpleNamespace(
        favicons=FaviconRequests(),
        listen=lambda holder, events: said.append((holder, set(events))))
    engine = SimpleNamespace(main_frame_id="main", session="s", lifecycle=lifecycle,
                             on_event=lambda handler: None)
    page = Page(SimpleNamespace(_slow_mo=0), SimpleNamespace(), engine, loop)
    return page, said


def _last(said):
    assert said, "the lifecycle was told nothing"
    holder, events = said[-1]
    assert holder == "client"
    return events


@pytest.mark.parametrize("event, name", [
    ("request", "request"), ("response", "response"),
    ("requestfinished", "requestFinished"), ("requestfailed", "requestFailed")])
def test_a_network_listener_is_said_and_its_removal_too(event, name):
    page, said = _page()
    handler = lambda value: None
    page.on(event, handler)
    assert _last(said) == {name}
    page.remove_listener(event, handler)
    assert _last(said) == set()


def test_the_whole_set_is_said_every_time():
    page, said = _page()
    first, second = (lambda v: None), (lambda v: None)
    page.on("request", first)
    page.on("request", second)
    page.on("response", first)
    page.on("requestfailed")(first)  # as a decorator
    assert _last(said) == {"request", "response", "requestFailed"}
    page.remove_listener("request", first)
    assert _last(said) == {"request", "response", "requestFailed"}
    page.remove_all_listeners("request")
    assert _last(said) == {"response", "requestFailed"}
    page.remove_all_listeners()
    assert _last(said) == set()


def test_an_event_that_is_not_of_the_network_says_nothing():
    page, said = _page()
    handler = lambda value: None
    for event in ("load", "console", "dialog", "popup", "close"):
        page.on(event, handler)
        page.once(event, handler)
        page.remove_listener(event, handler)
        page.remove_all_listeners(event)
    assert said == []


def test_a_handler_that_runs_once_is_gone_from_the_set_when_it_has_run():
    page, said = _page()
    page.once("response", lambda value: None)
    assert _last(said) == {"response"}
    page.emit("response", object())
    assert _last(said) == set()


@pytest.mark.parametrize("wait, event, name", [
    ("waitForRequest", "request", "request"), ("waitForResponse", "response", "response")])
def test_a_wait_listens_while_it_waits(wait, event, name):
    async def go():
        page, said = _page()
        value = SimpleNamespace(url="http://lab/x")
        waiting = asyncio.ensure_future(getattr(page, wait)("http://lab/x"))
        await asyncio.sleep(0)
        assert _last(said) == {name}
        page.emit(event, value)
        assert await waiting is value
        assert _last(said) == set()

        with pytest.raises(errors.TimeoutError):
            await getattr(page, wait)("http://lab/never", timeout=10)
        assert _last(said) == set()

    asyncio.run(go())


def _listening(page):
    heard = []
    for event in ("request", "response", "requestfinished", "requestfailed"):
        page.on(event, lambda value, event=event: heard.append((event, value.url)))
    return heard


def _sent(page, request_id, url, **more):
    page._on_event("Network.requestWillBeSent", dict(
        requestId=request_id, url=url, method="GET", headers=[], frameId="main", **more))


def _answered(page, request_id, status=200, **more):
    page._on_event("Network.responseReceived", dict(
        requestId=request_id, status=status, statusText="", headers=[], **more))


def test_a_late_record_is_kept_and_nobody_hears_of_it():
    async def go():
        page, _ = _page(asyncio.get_running_loop())
        heard = _listening(page)
        # a redirect that had ended, a request that failed, and one still on its way
        _sent(page, "1", "http://lab/old", late=True)
        _answered(page, "1", status=302, late=True)
        page._on_event("Network.requestFinished", {"requestId": "1", "late": True})
        _sent(page, "2", "http://lab/gone", late=True)
        page._on_event("Network.requestFailed", {"requestId": "2", "errorCode": "NS_ERROR", "late": True})
        _sent(page, "3", "http://lab/new", redirectedFrom="1", late=True)
        await asyncio.sleep(0)
        assert heard == []

        # what comes after for the request on its way is live
        kept = page._requests["3"]
        _answered(page, "3")
        page._on_event("Network.requestFinished", {"requestId": "3"})
        await asyncio.sleep(0)
        assert heard == [("response", "http://lab/new"), ("requestfinished", "http://lab/new")]
        assert kept.response.request is kept
        assert [r.url for r in kept.redirectChain] == ["http://lab/old"]
        assert kept.redirectChain[0].response.status == 302

    asyncio.run(go())


def test_a_live_event_is_heard():
    async def go():
        page, _ = _page(asyncio.get_running_loop())
        heard = _listening(page)
        _sent(page, "1", "http://lab/a")
        _answered(page, "1")
        page._on_event("Network.requestFinished", {"requestId": "1"})
        _sent(page, "2", "http://lab/b")
        page._on_event("Network.requestFailed", {"requestId": "2"})
        await asyncio.sleep(0)
        assert heard == [("request", "http://lab/a"), ("response", "http://lab/a"),
                         ("requestfinished", "http://lab/a"), ("request", "http://lab/b"),
                         ("requestfailed", "http://lab/b")]

    asyncio.run(go())
