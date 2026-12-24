import asyncio
from types import SimpleNamespace

import pytest

from invisible_puppeteer import errors
from invisible_puppeteer.page import Page


def page(options):
    sent = []
    engine = SimpleNamespace(send=lambda method, params: sent.append((method, params)))
    fake = SimpleNamespace(_engine=engine, _viewport=None, _context=SimpleNamespace(
        _engine=SimpleNamespace(options=options)))
    fake._refuse_another_device = lambda v: Page._refuse_another_device(fake, v)
    return fake, sent


@pytest.mark.parametrize("name,value", [
    ("isMobile", True), ("hasTouch", True), ("deviceScaleFactor", 3)])
def test_another_device_is_refused_and_nothing_changes(name, value):
    fake, sent = page({})
    with pytest.raises(errors.PyppeteerError,
                       match="^this browser refuses %s: it is set at launch, in defaultViewport; "
                             "setViewport changes only width and height$" % name):
        asyncio.run(Page.setViewport(fake, {"width": 375, "height": 667, name: value}))
    assert sent == [] and fake._viewport is None


@pytest.mark.parametrize("scale", [1.0, 1.25])
def test_the_same_script_is_refused_on_profiles_of_any_scale(scale):
    # The answer never depends on the profile's own scale: 1 asks for a value
    # the launch did not give.
    fake, sent = page({"viewport": {"width": 1920, "height": 1080}})
    fake._engine.injected = SimpleNamespace(evaluate=lambda frame, script: scale)
    fake._engine.main_frame_id = "f"
    with pytest.raises(errors.PyppeteerError, match="^this browser refuses deviceScaleFactor: "):
        asyncio.run(Page.setViewport(fake, {"width": 800, "height": 600, "deviceScaleFactor": 1}))
    assert sent == []


SCREEN = {"screen": {"width": 1920, "height": 1080}}


def test_another_orientation_is_refused_and_nothing_changes():
    fake, sent = page(SCREEN)
    with pytest.raises(errors.PyppeteerError,
                       match="^this browser refuses isLandscape: the screen is the profile's and keeps its "
                             "orientation; setViewport changes only width and height$"):
        asyncio.run(Page.setViewport(fake, {"width": 375, "height": 667, "isLandscape": False}))
    assert sent == [] and fake._viewport is None


def test_the_orientation_of_the_screen_is_accepted():
    fake, sent = page(SCREEN)
    asyncio.run(Page.setViewport(fake, {"width": 800, "height": 600, "isLandscape": True}))
    assert sent == [("Page.setViewportSize", {"viewportSize": {"width": 800, "height": 600}})]


def test_the_device_of_the_launch_is_accepted():
    fake, sent = page({"hasTouch": True, "deviceScaleFactor": 1.25})
    viewport = {"width": 800, "height": 600, "isMobile": False, "hasTouch": True,
                "deviceScaleFactor": 1.25}
    asyncio.run(Page.setViewport(fake, viewport))
    assert sent == [("Page.setViewportSize",
                     {"viewportSize": {"width": 800, "height": 600}})]
