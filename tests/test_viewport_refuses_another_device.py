import asyncio
from types import SimpleNamespace

import pytest

from invisible_puppeteer import errors
from invisible_puppeteer.page import Page


def page(options, scale=1.25):
    sent = []
    engine = SimpleNamespace(
        injected=SimpleNamespace(evaluate=lambda frame, script: scale),
        main_frame_id="f", send=lambda method, params: sent.append((method, params)))
    fake = SimpleNamespace(_engine=engine, _viewport=None, _context=SimpleNamespace(
        _engine=SimpleNamespace(options=options)))
    fake._refuse_another_device = lambda v: Page._refuse_another_device(fake, v)
    return fake, sent


@pytest.mark.parametrize("name,value", [
    ("isMobile", True), ("hasTouch", True), ("deviceScaleFactor", 3)])
def test_another_device_is_refused_and_nothing_changes(name, value):
    fake, sent = page({})
    with pytest.raises(errors.PyppeteerError,
                       match="^this browser refuses %s: width and height can be set" % name):
        asyncio.run(Page.setViewport(fake, {"width": 375, "height": 667, name: value}))
    assert sent == [] and fake._viewport is None


def test_the_device_of_the_session_is_accepted():
    fake, sent = page({"hasTouch": True})
    viewport = {"width": 800, "height": 600, "isMobile": False, "hasTouch": True,
                "deviceScaleFactor": 1.25}
    asyncio.run(Page.setViewport(fake, viewport))
    assert sent == [("Page.setViewportSize",
                     {"viewportSize": {"width": 800, "height": 600}})]
