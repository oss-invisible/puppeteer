"""Answers of the page that pyppeteer's suite reads, over a fake engine."""
import asyncio
from types import SimpleNamespace

import pytest

from invisible_puppeteer import errors, page as page_module


def response(status, tls=None):
    request = SimpleNamespace(_page=None, url="http://localhost/")
    params = {"status": status, "headers": []}
    if tls:
        params["securityDetails"] = tls
    return page_module.Response(request, params)


def test_security_details_are_an_empty_dict_without_tls():
    assert response(200).securityDetails == {}


def test_security_details_over_tls_read_as_pyppeteers():
    details = response(200, {
        "subjectName": "s", "issuer": "i", "validFrom": 1, "validTo": 2,
        "protocol": "TLS 1.3"}).securityDetails
    assert (details.subjectName, details.issuer, details.validFrom,
            details.validTo, details.protocol) == ("s", "i", 1, 2, "TLS 1.3")


def test_the_body_of_a_redirect_is_refused():
    with pytest.raises(errors.NetworkError,
                       match="Response body is unavailable for redirect response"):
        asyncio.run(response(302).buffer())


def test_an_unknown_media_type_is_a_value_error():
    with pytest.raises(ValueError) as refused:
        asyncio.run(page_module.Page.emulateMedia(SimpleNamespace(), "bad"))
    assert refused.value.args[0] == "Unsupported media type: bad"


def test_page_viewport_is_none_when_the_launch_asked_for_none():
    page = SimpleNamespace(
        _viewport=None, _browser=SimpleNamespace(_no_default_viewport=True),
        _context=SimpleNamespace(_engine=SimpleNamespace(
            options={"viewport": {"width": 1, "height": 1}})))
    assert page_module.Page.viewport.fget(page) is None


def test_wait_for_function_starts_at_the_call():
    async def main():
        started = []

        async def predicate(*args):
            started.append(args)

        frame = SimpleNamespace(
            _page=SimpleNamespace(_loop=asyncio.get_running_loop()),
            _wait_for_predicate=predicate)
        task = page_module.Frame.waitForFunction(frame, "() => 1", timeout=0)
        await asyncio.sleep(0)
        assert started == [("() => 1", {"timeout": 0}, ())]
        await task

    asyncio.run(main())


@pytest.mark.parametrize("error, status, asked", [
    ("NS_ERROR_NET_EMPTY_RESPONSE", 401, "n2"),
    ("NS_ERROR_NET_EMPTY_RESPONSE", 404, None),
    ("NS_ERROR_NET_RESET", 401, None),
])
def test_only_an_empty_401_of_the_new_navigation_is_answered(error, status, asked):
    def navigation(code):
        return SimpleNamespace(_frame_id="main", _response=response(code))

    page = SimpleNamespace(
        _engine=SimpleNamespace(main_frame_id="main"),
        _navigations={"n1": navigation(401), "n2": navigation(status)})
    assert page_module.Page._challenged(page, {"n1"}, error) == asked


@pytest.mark.parametrize("ask", [
    lambda page: page_module.Page.workers.fget(page),
    lambda page: page_module.Page.on(page, "workercreated", print),
    lambda page: page_module.Page.once(page, "workerdestroyed", print),
])
def test_workers_are_refused_by_name(ask):
    page = object.__new__(page_module.Page)
    with pytest.raises(errors.PyppeteerError, match="workers are not supported"):
        ask(page)
