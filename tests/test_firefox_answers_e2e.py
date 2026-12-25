"""What a person's Firefox answers where pyppeteer's suite expects Chromium.

official_suite/differences.tsv lists those tests under a group of its own case,
and each group names in official_suite/groups.tsv where the behaviour comes from:
a measure of Firefox without this package, or a test below. One browser serves
them all; a probe that fails is reported by its own test.
"""
from __future__ import annotations

import asyncio
import http.server
import struct
import threading

import pytest

pytestmark = pytest.mark.e2e

FLEX = ("<style>body{display:flex%s}body iframe{flex-grow:1;flex-shrink:1}"
        "</style>")

PAGES = {
    "/empty": "<!doctype html><title>e</title>",
    "/held": "<!doctype html><title>h</title>",
    "/other": "<!doctype html><title>o</title>",
    "/shown": "<!doctype html><script>addEventListener('pageshow',"
              "e => { window.persisted = e.persisted })</script>",
    "/quirks": "<script>addEventListener('beforeunload', e => {})</script>",
    "/nested": FLEX % "" + "<iframe src='/two'></iframe>"
               "<iframe src='/inner'></iframe>",
    "/two": FLEX % ";flex-direction:column" + "<iframe src='/inner'></iframe>"
            "<iframe src='/inner'></iframe>",
    "/inner": "<style>div{line-height:18px}</style><div>Hi, I'm frame</div>",
    "/text": "<!doctype html><textarea></textarea>",
    "/keys": "<!doctype html><textarea></textarea><script>window.log = [];"
             "for (const t of ['keydown', 'keyup']) addEventListener(t,"
             "e => log.push([t, e.key, e.keyCode, e.shiftKey, e.altKey]))"
             "</script>",
}


#: set when the evaluate that asked for a reload has returned: until then the
#: server holds the second request of /held, so the new page cannot come first
RELOADED = threading.Event()


def _server(hits: list):
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            if self.path == "/held" and hits.count("/held") > 1:
                RELOADED.wait(30)
            body = PAGES.get(self.path, "").encode()
            self.send_response(200 if self.path in PAGES else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


async def _crash(page, base, hits):
    errors = []
    page.on("error", errors.append)
    try:
        await page.goto("chrome://crash")
        refused = False
    except Exception:  # noqa: BLE001 - any refusal of the address
        refused = True
    return refused, errors, await page.evaluate("1 + 1")


async def _version(page, base, hits):
    return (await page.browser.version(),
            await page.evaluate("navigator.userAgent"))


async def _gesture(page, base, hits):
    try:
        await page.evaluate(
            "() => new Audio('data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAA"
            "AABAAEARKwAAIhYAQACABAAZGF0YQAAAAA=').play()")
        said = None
    except Exception as e:  # noqa: BLE001 - its text is asserted
        said = str(e)
    return said, await page.evaluate("navigator.userActivation.hasBeenActive")


async def _reload(page, base, hits):
    await page.goto(base + "/held")
    try:
        said = await page.evaluate(
            "() => { location.reload(); return new Promise(r => setTimeout("
            "() => { sessionStorage.fired = 'before the reload'; r(1) }, 0)) }")
    finally:
        RELOADED.set()
    await page.waitForFunction(
        "performance.getEntriesByType('navigation')[0].type === 'reload'"
        " && document.readyState === 'complete'")
    return said, await page.evaluate("sessionStorage.fired")


async def _selector_hook(page, base, hits):
    await page.goto(base + "/empty")
    await page.evaluate(
        "() => { window.hits = 0; document.querySelector ="
        " () => { window.hits++; return null } }")
    found = await page.waitForSelector("*") is not None
    return found, await page.evaluate("window.hits")


async def _xpath_hook(page, base, hits):
    await page.evaluateOnNewDocument("() => { document.evaluate = null }")
    await page.goto(base + "/empty")
    return (await page.waitForXPath("*") is not None,
            await page.evaluate("document.evaluate"))


async def _nested(page, base, hits):
    await page.setViewport({"width": 500, "height": 500})
    await page.goto(base + "/nested")
    box = await (await page.frames[1].childFrames[1].J("div")).boundingBox()
    said = await page.evaluate("""() => {
        let x = 0, y = 0, node = document.querySelector('iframe');
        for (const pick of [d => d.querySelectorAll('iframe')[1],
                            d => d.querySelector('div')]) {
            const r = node.getBoundingClientRect();
            x += r.x + node.clientLeft; y += r.y + node.clientTop;
            node = pick(node.contentDocument);
        }
        const r = node.getBoundingClientRect();
        return [x + r.x, y + r.y];
    }""")
    return [box["x"], box["y"]], said


async def _back(page, base, hits):
    await page.goto(base + "/shown")
    await page.goto(base + "/other")
    asked = hits.count("/shown")
    response = await page.goBack()
    return (response, await page.evaluate("window.persisted"),
            hits.count("/shown") - asked)


async def _data(page, base, hits):
    requests = []
    page.on("request", requests.append)
    response = await page.goto("data:text/html,<div>yo</div>")
    return response, len(requests), await page.evaluate("document.body.innerText")


async def _cookie(page, base, hits):
    other = base.replace("localhost", "127.0.0.1")
    await page.goto(base + "/empty")
    await page.evaluate(
        "src => new Promise(done => { const f = document.createElement("
        "'iframe'); f.onload = done; f.src = src;"
        " document.body.appendChild(f) })", other + "/empty")
    await page.setCookie({"name": "c", "value": "1", "url": other})
    framed = await page.frames[1].evaluate("document.cookie")
    await page.goto(other + "/empty")
    return framed, await page.evaluate("document.cookie")


async def _quirks(page, base, hits):
    await page.goto(base + "/quirks")
    return await page.evaluate(
        "[document.compatMode, document.body.getBoundingClientRect().height]")


async def _screenshot(page, base, hits):
    await page.setViewport({"width": 800, "height": 600})
    await page.goto("about:blank")
    ratio = await page.evaluate("devicePixelRatio")
    return await page.screenshot(), ratio


async def _semicolon(page, base, hits):
    await page.goto(base + "/keys")
    await page.keyboard.down("Control")
    await page.keyboard.down(";")
    code = await page.evaluate("log[log.length - 1]")
    await page.keyboard.up(";")
    await page.keyboard.up("Control")
    return code


async def _shift(page, base, hits):
    await page.goto(base + "/keys")
    await page.focus("textarea")
    await page.keyboard.type("!")
    typed = await page.evaluate("[log, document.querySelector('textarea').value]")
    await page.evaluate("log.length = 0")
    await page.keyboard.down("Alt")
    await page.keyboard.down("!")
    held = await page.evaluate("log")
    await page.keyboard.up("!")
    await page.keyboard.up("Alt")
    return typed, held


async def _cors(page, base, hits):
    await page.goto(base + "/empty")
    messages = []
    page.on("console", messages.append)
    await page.evaluate("url => fetch(url).catch(e => {})",
                        base.replace("localhost", "127.0.0.1") + "/empty")
    for _ in range(200):
        if messages:
            break
        await asyncio.sleep(0.05)
    return [(m.type, m.text) for m in messages]


PROBES = (_crash, _version, _gesture, _reload, _selector_hook,
          _xpath_hook, _nested, _back, _data, _cookie, _quirks, _screenshot,
          _semicolon, _shift, _cors)


@pytest.fixture(scope="module")
def said(firefox_binary):
    from invisible_puppeteer import launch

    hits: list = []
    server = _server(hits)
    base = "http://localhost:%d" % server.server_address[1]

    async def run():
        # The language of the American English Firefox, whose keyboard the key codes and the messages below are
        # those of. Without it the language and the keyboard are those of the country of the runner's address.
        browser = await launch(seed=4313, executablePath=firefox_binary,
                               headless=True, locale="en-US")
        answers = {}
        try:
            for probe in PROBES:
                page = await browser.newPage()
                try:
                    answers[probe] = (True, await asyncio.wait_for(
                        probe(page, base, hits), 60))
                except Exception as e:  # noqa: BLE001 - raised by its own test
                    answers[probe] = (False, e)
                await page.close()
        finally:
            await browser.close()
        return answers

    try:
        answers = asyncio.run(run())
    finally:
        server.shutdown()

    def answer(probe):
        ok, value = answers[probe]
        if not ok:
            raise value
        return value

    return answer


def test_an_address_of_chromium_crashes_nothing(said):
    refused, errors, alive = said(_crash)
    assert refused and errors == [] and alive == 2


def test_the_version_is_firefox_and_not_headless(said):
    version, agent = said(_version)
    assert version.startswith("Firefox/")
    assert "Firefox/" in agent and "Headless" not in agent


def test_evaluate_is_no_gesture_of_the_user(said):
    refusal, active = said(_gesture)
    assert "play method is not allowed" in refusal and active is False


def test_a_promise_set_to_resolve_wins_over_its_reload(said):
    assert said(_reload) == (1, "before the reload")


def test_waiting_for_a_selector_calls_nothing_of_the_page(said):
    assert said(_selector_hook) == (True, 0)


def test_waiting_for_an_xpath_calls_nothing_of_the_page(said):
    assert said(_xpath_hook) == (True, None)


def test_a_box_in_nested_frames_is_where_the_page_puts_it(said):
    box, page = said(_nested)
    assert box == pytest.approx(page, abs=1) and round(box[1]) not in (28, 260)


def test_back_takes_the_page_from_the_cache_with_no_response(said):
    assert said(_back) == (None, True, 0)


def test_a_data_address_has_no_request_and_no_response(said):
    assert said(_data) == (None, 0, "yo")


def test_a_frame_of_another_site_has_its_own_cookies(said):
    assert said(_cookie) == ("", "c=1")


def test_an_empty_body_of_a_quirks_page_has_no_height(said):
    assert said(_quirks) == ["BackCompat", 0]


def test_a_screenshot_has_the_size_of_the_viewport_and_is_whole(said):
    png, ratio = said(_screenshot)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert png.endswith(b"IEND\xaeB`\x82")
    assert struct.unpack(">II", png[16:24]) == pytest.approx(
        (800 * ratio, 600 * ratio), abs=1)


def test_the_semicolon_key_has_the_code_of_firefox(said):
    assert said(_semicolon)[1:3] == [";", 59]


def test_an_exclamation_mark_is_typed_with_shift(said):
    (log, value), held = said(_shift)
    assert value == "!"
    assert [e[1] for e in log if e[0] == "keydown"] == ["Shift", "!"]
    assert [(e[1], e[3], e[4]) for e in held if e[0] == "keydown"] == [
        ("Alt", False, True), ("Shift", True, True), ("!", True, True)]


def test_a_refused_cross_origin_fetch_is_firefox_s_message(said):
    [(kind, text)] = said(_cors)
    assert kind == "error" and "Cross-Origin Request Blocked" in text
