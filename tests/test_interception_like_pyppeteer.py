"""`page.setRequestInterception` and the three answers of a held request, on a
page over a fake engine: what goes on the wire, and what the client is told."""
import asyncio
import base64
from types import SimpleNamespace

import pytest

from invisible_core.juggler.favicon import FaviconRequests
from invisible_puppeteer import errors
from invisible_puppeteer.page import Page


def _page(service_workers=True):
    sent, posted, seen = [], [], []
    favicons = FaviconRequests()
    page = object.__new__(Page)
    page._engine = SimpleNamespace(
        main_frame_id="main", session="s", lifecycle=SimpleNamespace(favicons=favicons),
        send=lambda method, params: sent.append((method, params)),
        conn=SimpleNamespace(post=lambda method, params, session=None: posted.append((method, params))))
    page._browser = SimpleNamespace(_session=SimpleNamespace(service_workers_enabled=service_workers))
    page._requests, page._navigations, page._redirected = {}, {}, {}
    page.emit_threadsafe = lambda name, value: seen.append((name, value))

    def event(name, /, **params):
        favicons.see(name, params)  # the lifecycle reads each event before the page does
        page._on_event(name, params)

    return page, event, sent, posted, seen


def _request(event, request_id, url="http://lab/", **more):
    event("Network.requestWillBeSent", requestId=request_id, url=url, method="GET",
          headers=[], frameId="main", **more)


def _held(page, event, request_id="1", **more):
    asyncio.run(page.setRequestInterception(True))
    _request(event, request_id, isIntercepted=True, **more)
    return page._requests[request_id]


def test_the_interception_is_asked_of_the_engine_and_the_cache_is_left_alone():
    page, _, sent, _, _ = _page()
    asyncio.run(page.setRequestInterception(True))
    asyncio.run(page.setRequestInterception(False))
    assert sent == [("Network.setRequestInterception", {"enabled": True}),
                    ("Network.setRequestInterception", {"enabled": False})]


def test_a_browser_that_would_hold_nothing_refuses_the_interception():
    page, _, sent, _, _ = _page(service_workers=False)
    with pytest.raises(errors.PyppeteerError) as e:
        asyncio.run(page.setRequestInterception(True))
    assert "dom.serviceWorkers.enabled=false" in str(e.value)
    assert sent == []


def test_continue_sends_the_request_on_and_only_once():
    page, event, sent, _, _ = _page()
    request = _held(page, event)
    asyncio.run(request.continue_())
    assert sent[-1] == ("Network.resumeInterceptedRequest", {"requestId": "1"})
    for answer in (request.continue_(), request.abort(), request.respond({})):
        with pytest.raises(errors.NetworkError) as e:
            asyncio.run(answer)
        assert str(e.value) == "Request is already handled."


def test_continue_with_overrides_sends_them_as_the_engine_takes_them():
    page, event, sent, _, _ = _page()
    request = _held(page, event)
    asyncio.run(request.continue_({"url": "http://lab/b", "method": "POST", "postData": "a=1",
                                   "headers": {"foo": "bar"}}))
    assert sent[-1] == ("Network.resumeInterceptedRequest", {
        "requestId": "1", "url": "http://lab/b", "method": "POST",
        "postData": base64.b64encode(b"a=1").decode(),
        "headers": [{"name": "foo", "value": "bar"}]})


def test_without_interception_no_request_is_answered():
    page, event, sent, _, _ = _page()
    _request(event, "1")
    request = page._requests["1"]
    for answer in (request.continue_(), request.abort(), request.respond({})):
        with pytest.raises(errors.NetworkError) as e:
            asyncio.run(answer)
        assert str(e.value) == "Request interception is not enabled."
    assert sent == []


def test_respond_fulfills_with_the_callers_status_headers_and_body():
    page, event, sent, _, _ = _page()
    request = _held(page, event)
    asyncio.run(request.respond({"status": 201, "headers": {"Foo": "bar"},
                                 "contentType": "text/plain", "body": "Yo, page!"}))
    method, params = sent[-1]
    assert method == "Network.fulfillInterceptedRequest"
    assert (params["status"], params["statusText"]) == (201, "Created")
    assert {h["name"]: h["value"] for h in params["headers"]} == {
        "foo": "bar", "content-type": "text/plain", "content-length": "9"}
    assert base64.b64decode(params["base64body"]) == b"Yo, page!"


def test_abort_carries_the_callers_error_code_and_refuses_an_unknown_one():
    page, event, sent, _, _ = _page()
    request = _held(page, event)
    with pytest.raises(errors.NetworkError) as e:
        asyncio.run(request.abort("nonsense"))
    assert str(e.value) == "Unknown error code: nonsense"
    asyncio.run(request.abort("internetdisconnected"))
    assert sent[-1] == ("Network.abortInterceptedRequest",
                        {"requestId": "1", "errorCode": "internetdisconnected"})


def test_a_redirect_joins_the_chain_and_cannot_be_answered():
    page, event, sent, _, seen = _page()
    _held(page, event, "1")
    for hop, before in (("1-redirect1", "1"), ("1-redirect2", "1-redirect1")):
        event("Network.responseReceived", requestId=before, status=302, headers=[])
        event("Network.requestFinished", requestId=before)
        _request(event, hop, redirectedFrom=before, isIntercepted=False)
    last = page._requests["1-redirect2"]
    assert [r._id for r in last.redirectChain] == ["1", "1-redirect1"]
    assert last.redirectChain[0].redirectChain == last.redirectChain
    assert [name for name, _ in seen] == ["request", "response", "requestfinished"] * 2 + ["request"]
    before = len(sent)
    for answer in (last.abort(), ):
        with pytest.raises(errors.NetworkError) as e:
            asyncio.run(answer)
        assert "redirected request" in str(e.value)
    assert len(sent) == before


def test_a_plain_continue_of_a_redirect_is_nothing_to_send():
    page, event, sent, _, _ = _page()
    _held(page, event, "1")
    _request(event, "1-redirect1", redirectedFrom="1", isIntercepted=False)
    before = len(sent)
    asyncio.run(page._requests["1-redirect1"].continue_())
    assert len(sent) == before


def test_a_held_favicon_goes_on_to_the_network_and_reaches_no_listener():
    page, event, _, posted, seen = _page()
    asyncio.run(page.setRequestInterception(True))
    _request(event, "9", url="http://lab/favicon.ico", isIntercepted=True)
    assert posted == [("Network.resumeInterceptedRequest", {"requestId": "9"})]
    assert seen == []


def test_a_cors_preflight_reaches_no_listener():
    page, event, _, _, seen = _page()
    event("Network.requestWillBeSent", requestId="1", url="http://lab/", method="OPTIONS",
          headers=[], frameId="main")
    assert seen == []


def test_post_data_is_the_body_the_page_sent():
    page, event, _, _, _ = _page()
    _request(event, "1", postData=base64.b64encode(b'{"foo":"bar"}').decode())
    assert page._requests["1"].postData == '{"foo":"bar"}'


def test_the_address_of_a_request_has_no_fragment():
    page, event, _, _, _ = _page()
    _request(event, "1", url="http://lab/a?b=1#hash")
    assert page._requests["1"].url == "http://lab/a?b=1"
