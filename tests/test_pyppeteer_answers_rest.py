"""Answers that pyppeteer's own suite reads and that need no browser."""
import asyncio
import logging
from types import SimpleNamespace

import pytest

import invisible_puppeteer
from invisible_puppeteer import _bridge, browser as browser_module, errors
from invisible_puppeteer import launcher, page as page_module
from invisible_puppeteer.element_handle import JSHandle, _box_of, _debug_error
from invisible_core.juggler.connection import TargetClosedError


def test_nan_is_none_and_keeps_its_name_as_an_argument():
    assert _bridge.value_of({"unserializableValue": "NaN"}) is None
    handle = JSHandle(None, "", {"unserializableValue": "NaN"})
    assert handle._as_argument() == {"unserializableValue": "NaN"}


def test_a_dead_pipe_is_a_network_error_and_is_logged(caplog):
    with caplog.at_level(logging.ERROR, logger="pyppeteer"):
        said = _bridge.translate(TargetClosedError("the pipe is closed: gone"))
    assert isinstance(said, errors.NetworkError)
    assert [r.name for r in caplog.records] == ["pyppeteer.connection"]


def test_a_closed_tab_is_not_logged_as_a_dead_browser(caplog):
    with caplog.at_level(logging.ERROR, logger="pyppeteer"):
        _bridge.translate(TargetClosedError("Target closed"))
    assert caplog.records == []


def test_the_box_model_grows_from_the_border_box():
    quad = [{"x": 8, "y": 7}, {"x": 14, "y": 7}, {"x": 14, "y": 14}, {"x": 8, "y": 14}]
    box = _box_of(quad, [0, 0, 0, 3, 0, 0, 0, 1, 0, 0, 0, 2])
    assert (box["width"], box["height"]) == (6, 7)
    assert [box[k][0] for k in ("margin", "border", "padding", "content")] == [
        {"x": 5, "y": 7}, {"x": 8, "y": 7}, {"x": 9, "y": 7}, {"x": 11, "y": 7}]
    assert box["border"][2] == {"x": 14, "y": 14}


def test_debug_decides_the_level_of_a_swallowed_error(caplog, monkeypatch):
    with caplog.at_level(logging.DEBUG, logger="pyppeteer.element_handle"):
        _debug_error("quiet")
        monkeypatch.setattr(invisible_puppeteer, "DEBUG", True)
        _debug_error("loud")
    assert [r.levelno for r in caplog.records] == [logging.DEBUG, logging.ERROR]


def test_a_date_handle_has_an_empty_json_value():
    handle = JSHandle(None, "o", {"objectId": "o", "subtype": "date"})
    assert asyncio.run(handle.jsonValue()) == {}


def _frame_that_fails(message):
    async def raising():
        raise errors.NetworkError(message)
    return SimpleNamespace(_evaluation=lambda *a, **k: raising())


def test_a_result_that_cannot_be_returned_is_none():
    frame = _frame_that_fails("Protocol error: x: Object is not serializable")
    assert asyncio.run(page_module.Frame.evaluate(frame, "() => window")) is None


def test_another_protocol_error_still_raises():
    with pytest.raises(errors.NetworkError):
        asyncio.run(page_module.Frame.evaluate(_frame_that_fails("other"), "1"))


def test_a_header_that_is_not_a_string_is_refused():
    with pytest.raises(TypeError, match='Expected value of header "foo" to be string'):
        asyncio.run(page_module.Page.setExtraHTTPHeaders(SimpleNamespace(), {"foo": 1}))


def test_ending_the_browser_process_ends_its_tree():
    ended = []
    process = SimpleNamespace(
        pid=7, returncode=None, terminate=lambda: ended.append("one process"),
        tree=SimpleNamespace(end=lambda: ended.append("tree")))
    handle = browser_module.EngineProcess(process)
    handle.terminate()
    handle.kill()
    assert (handle.pid, ended) == (7, ["tree", "tree"])


def test_new_page_of_a_dead_browser_is_a_connection_error():
    def new_page():
        raise TargetClosedError("the pipe is closed: gone")

    async def main():
        context = SimpleNamespace(
            _browser=SimpleNamespace(
                _session=SimpleNamespace(_before_new_page=lambda: None),
                _new_page_lock=asyncio.Lock()),
            _engine=SimpleNamespace(new_page=new_page))
        await browser_module.BrowserContext.newPage(context)

    with pytest.raises(ConnectionError):
        asyncio.run(main())


def test_dumpio_is_refused_by_name():
    with pytest.raises(errors.BrowserError,
                       match="dumpio is not supported by this browser"):
        asyncio.run(launcher.launch(dumpio=True))


def test_a_missing_executable_is_a_file_not_found(tmp_path):
    with pytest.raises(FileNotFoundError):
        asyncio.run(launcher.launch(executablePath=str(tmp_path / "none")))


def test_the_profile_directory_of_args_is_the_user_data_dir(monkeypatch):
    seen = {}

    class Stop(Exception):
        pass

    def session(**kwargs):
        seen.update(kwargs)
        raise Stop

    monkeypatch.setattr(launcher, "_Session", session)
    with pytest.raises(Stop):
        asyncio.run(launcher.launch(args=["--user-data-dir=/p", "--x"]))
    assert (seen["profile_dir"], seen["extra_args"]) == ("/p", ["--x"])


def test_tap_and_the_text_of_a_key_are_refused_by_name():
    page = object.__new__(page_module.Page)
    for call in (lambda: page_module.Touchscreen(page).tap(1, 2),
                 lambda: page_module.Keyboard(page).press("a", {"text": "f"}),
                 lambda: page_module.Keyboard(page).down("a", text="f")):
        with pytest.raises(errors.PyppeteerError, match="is not supported by this browser"):
            asyncio.run(call())


def test_the_switches_of_chromium_are_refused_by_name():
    with pytest.raises(errors.BrowserError,
                       match="defaultArgs is not supported by this browser"):
        launcher.defaultArgs()
