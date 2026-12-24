"""pyppeteer's contract, against the real patched Firefox.

One event loop and one browser for the module, a local HTTP server for the
pages. The assertions are on what a PAGE observes or on what pyppeteer's
contract returns.
"""
from __future__ import annotations

import asyncio
import http.server
import threading

import pytest

pytestmark = pytest.mark.e2e

PAGES = {
    "/opens": "<!doctype html><title>Opens</title><script>window.answer = window.open('/second')</script>",
    "/": """<!doctype html><html><head><title>Home page</title></head><body>
<h1 id="head" class="big title">Hello   world</h1>
<a id="next" href="/second">Go to second</a>
<a href="/second" target="_blank" id="blank">Open in new tab</a>
<input id="name" value="">
<button id="btn" onclick="window.clicks = (window.clicks||0)+1">Press</button>
<select id="pick"><option value="a">Alpha</option><option value="b">Beta</option>
<option value="c">Gamma</option></select>
<div id="hidden" style="display:none">secret</div>
<iframe id="frm" name="frm" src="/frame"></iframe>
<div id="late"></div>
<script>
window.events = []; window.moves = 0;
document.addEventListener('mousemove', () => { window.moves++; }, true);
for (const t of ['mousedown','mouseup','click','keydown','keyup','input','change'])
  document.addEventListener(t, e => window.events.push(t + ':' + e.isTrusted), true);
setTimeout(() => { const s = document.createElement('span'); s.id = 'appeared';
  s.textContent = 'here'; document.getElementById('late').appendChild(s); }, 1200);
console.log('hello', 42);
</script></body></html>""",
    "/second": """<!doctype html><html><head><title>Second page</title></head>
<body><p id="where">second</p></body></html>""",
    "/frame": """<!doctype html><html><body><p id="inner">inside the frame</p></body></html>""",
    "/alerts": """<!doctype html><html><head><title>Alerts</title></head><body>
<button id="a" onclick="window.answer = prompt('name?', 'x')">p</button></body></html>""",
    "/json": '{"ok": true, "n": 3}',
    "/sw/page.html": """<!doctype html><link rel="stylesheet" href="./style.css"><p>worker</p><script>
navigator.serviceWorker.register('sw.js');
window.active = new Promise(done => navigator.serviceWorker.oncontrollerchange = done);
</script>""",
    "/sw/sw.js": """self.addEventListener('fetch', e => e.respondWith(fetch(e.request)));
self.addEventListener('activate', e => e.waitUntil(clients.claim()));""",
    "/sw/style.css": "p { color: rgb(1, 2, 3); }",
}
TYPES = {"/json": "application/json", "/sw/sw.js": "text/javascript", "/sw/style.css": "text/css"}


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?")[0]
        body = PAGES.get(path)
        if body is None:
            self.send_response(404)
            self.end_headers()
            return
        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", TYPES.get(path, "text/html; charset=utf-8"))
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def site():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield "http://127.0.0.1:%d" % server.server_address[1]
    server.shutdown()


@pytest.fixture(scope="module")
def loop():
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture(scope="module")
def browser(loop, firefox_binary):
    from invisible_puppeteer import launch
    b = loop.run_until_complete(launch(seed=42, executablePath=firefox_binary,
                                       headless=True, locale="en-US",
                                       timezone="Europe/London"))
    yield b
    loop.run_until_complete(b.close())


@pytest.fixture
def run(loop):
    return loop.run_until_complete


@pytest.fixture
def page(browser, run, site):
    pages = run(browser.pages())
    p = pages[0]
    run(p.goto(site + "/"))
    return p


def test_launch_leaves_one_page_and_the_flag_is_off(browser, run, page):
    assert len(run(browser.pages())) >= 1
    assert run(page.evaluate("() => navigator.webdriver")) is False
    assert run(page.title()) == "Home page"
    assert run(browser.version()).startswith("Firefox/")


def test_goto_returns_the_documents_response(page, run, site):
    response = run(page.goto(site + "/json"))
    assert response is not None and response.status == 200 and response.ok
    assert run(response.json()) == {"ok": True, "n": 3}
    assert page.url == site + "/json"
    run(page.goto(site + "/second"))
    run(page.goBack())
    assert run(page.title()) != "Second page"


def test_selectors_and_evaluation(page, run):
    head = run(page.querySelector("#head"))
    assert run(page.evaluate("(el) => el.textContent", head)) == "Hello   world"
    assert len(run(page.querySelectorAll("option"))) == 3
    assert run(page.querySelector("#nothing")) is None
    assert len(run(page.xpath("//button"))) == 1
    assert run(page.querySelectorEval("#head", "el => el.id")) == "head"
    assert run(page.querySelectorAllEval("option", "els => els.length")) == 3
    assert run(page.evaluate("1 + 2")) == 3
    assert run(page.evaluate("(a, b) => a * b", 6, 7)) == 42
    assert run(page.evaluate("() => Promise.resolve('later')")) == "later"
    handle = run(page.evaluateHandle("() => ({a: 1, b: [2]})"))
    assert run(handle.jsonValue()) == {"a": 1, "b": [2]}
    props = run(handle.getProperties())
    assert set(props) == {"a", "b"}
    element = run(page.evaluateHandle("() => document.getElementById('btn')"))
    assert element.asElement() is not None
    assert run(element.boundingBox())["width"] > 0


def test_evaluation_errors(page, run):
    from invisible_puppeteer.errors import ElementHandleError
    with pytest.raises(ElementHandleError):
        run(page.evaluate("() => { throw new Error('boom') }"))


def test_click_is_a_trusted_pointer_that_travels(page, run):
    run(page.evaluate("() => { window.events = []; window.moves = 0; window.clicks = 0; }"))
    run(page.click("#btn"))
    assert run(page.evaluate("() => window.clicks")) == 1
    events = run(page.evaluate("() => window.events"))
    assert "click:true" in events and not any(e.endswith(":false") for e in events)
    assert run(page.evaluate("() => window.moves")) > 3
    run(page.mouse.move(10, 10))
    run(page.click("#btn", {"clickCount": 2}))
    assert run(page.evaluate("() => window.clicks")) == 3


def test_typing_keys_and_select(page, run):
    run(page.evaluate("() => { window.events = []; }"))
    run(page.type("#name", "hello"))
    assert run(page.evaluate("() => document.getElementById('name').value")) == "hello"
    run(page.keyboard.press("Backspace"))
    assert run(page.evaluate("() => document.getElementById('name').value")) == "hell"
    events = run(page.evaluate("() => window.events"))
    assert "keydown:true" in events and not any(e.endswith(":false") for e in events)
    assert run(page.select("#pick", "c")) == ["c"]
    assert "change:true" in run(page.evaluate("() => window.events"))


def test_select_and_upload_fire_what_a_user_fires(page, run, tmp_path):
    """`select` and `uploadFile` hand the choice to Firefox's own user paths
    (the dropdown's, the file picker's), so the page gets what a user's pick
    makes Firefox fire: `input` composed and `change` not, neither cancelable,
    and nothing at all for an option that was already selected. The known-bad
    input is the pair this used to request from the engine after selecting in
    the page: cancelable and composed, and fired for an unchanged choice too.
    A `change` handler must also be able to read the file it was given."""
    sample = tmp_path / "upload.txt"
    sample.write_bytes(b"data")
    run(page.evaluate("""() => {
        const f = document.createElement('input');
        f.type = 'file'; f.id = 'up'; document.body.prepend(f);
        window.seen = [];
        for (const t of ['input', 'change'])
          document.addEventListener(t, e => {
            const files = e.target.files ? [...e.target.files].map(x => x.name) : null;
            seen.push([e.target.id, e.type, e.constructor.name, e.isTrusted,
                       e.cancelable, e.composed, files]);
          }, true);
    }"""))
    assert run(page.select("#pick", "b")) == ["b"]
    assert run(page.evaluate("() => window.seen")) == [
        ["pick", "input", "Event", True, False, True, None],
        ["pick", "change", "Event", True, False, False, None]]
    run(page.evaluate("() => { window.seen = []; }"))
    assert run(page.select("#pick", "b")) == ["b"]
    assert run(page.evaluate("() => window.seen")) == []
    element = run(page.querySelector("#up"))
    run(element.uploadFile(str(sample)))
    assert run(page.evaluate("() => window.seen")) == [
        ["up", "input", "Event", True, False, True, ["upload.txt"]],
        ["up", "change", "Event", True, False, False, ["upload.txt"]]]


def test_waiting(page, run):
    el = run(page.waitForSelector("#appeared", {"visible": True, "timeout": 5000}))
    assert run(page.evaluate("(e) => e.textContent", el)) == "here"
    # pyppeteer's WaitTask answers the hidden element itself (its predicate
    # returns the node); until 0.4.0 this answered None.
    hidden = run(page.waitForSelector("#hidden", {"hidden": True}))
    assert run(page.evaluate("(e) => e.id", hidden)) == "hidden"
    handle = run(page.waitForFunction("() => window.clicks !== undefined || true"))
    assert handle is not None
    from invisible_puppeteer.errors import TimeoutError
    with pytest.raises(TimeoutError):
        run(page.waitForSelector("#never", {"timeout": 500}))


def test_frames(page, run):
    frames = page.frames
    assert len(frames) >= 2
    child = [f for f in frames if f is not page.mainFrame][0]
    el = run(child.waitForSelector("#inner"))
    assert run(child.evaluate("(e) => e.textContent", el)) == "inside the frame"
    frame_el = run(page.querySelector("#frm"))
    assert run(frame_el.contentFrame()) is not None


def test_a_wait_ends_when_the_page_changes_after_it_started(browser, run, site):
    """What two tests of class `clock` of the official suite ask within a tight
    window, asked here with none: a selector met by a change of class, and an
    animation-frame predicate, end after the change and not before it."""
    page = run(browser.newPage())
    run(page.setContent('<div class="noCls"></div>'))

    async def body():
        by_class = asyncio.ensure_future(page.waitForSelector(".cls"))
        by_frame = asyncio.ensure_future(page.waitForFunction(
            '() => window.__FOO === "hit"', polling="raf"))
        await asyncio.sleep(1)
        assert not by_class.done() and not by_frame.done()
        await page.evaluate('() => { window.__FOO = "hit";'
                            ' document.querySelector("div").className = "cls" }')
        await asyncio.wait_for(asyncio.gather(by_class, by_frame), 30)

    run(body())
    run(page.close())


def test_dialogs_and_console(browser, run, site):
    p = run(browser.newPage())
    seen = []

    async def on_dialog(dialog):
        seen.append((dialog.type, dialog.message, dialog.defaultValue))
        await dialog.accept("Ada")

    p.on("dialog", on_dialog)
    run(p.goto(site + "/alerts"))
    run(p.click("#a"))
    run(asyncio.sleep(0.5))
    assert seen == [("prompt", "name?", "x")]
    assert run(p.evaluate("() => window.answer")) == "Ada"
    messages = []
    p.on("console", lambda m: messages.append((m.type, m.text)))
    run(p.goto(site + "/"))
    run(asyncio.sleep(0.5))
    assert ("log", "hello 42") in messages
    run(p.close())
    assert p.isClosed()


def test_window_open_without_a_gesture_is_blocked_as_in_firefox(browser, run, site):
    """A script that no click started opens no window: the popup blocker of
    Firefox is on, and the call answers null. pyppeteer's Chromium opens it
    (its evaluate passes a user gesture), so its tests wait for a popup that
    never comes. Here in a new tab of a new context, as two of them do."""
    context = run(browser.createIncognitoBrowserContext())
    page = run(context.newPage())
    run(page.goto(site + "/"))
    created = []
    context.on("targetcreated", created.append)
    browser.on("targetcreated", created.append)
    assert run(page.evaluate("url => window.open(url) === null", site + "/second")) is True
    run(asyncio.sleep(1))
    assert created == []
    browser.remove_listener("targetcreated", created.append)
    run(context.close())


def test_window_open_of_about_blank_from_a_new_page_is_blocked(browser, run):
    """The same from a page nothing navigated, watched for changed targets."""
    context = run(browser.createIncognitoBrowserContext())
    changed, created = [], []
    context.on("targetchanged", changed.append)
    page = run(context.newPage())
    assert page.url == "about:blank"
    context.on("targetcreated", created.append)
    assert run(page.evaluate("() => window.open('about:blank') === null")) is True
    run(asyncio.sleep(1))
    assert created == [] and changed == []
    run(context.close())


def test_a_script_of_the_page_opens_no_window_as_it_loads(browser, run, site):
    """An inline script that calls window.open while the page loads: blocked.
    pyppeteer starts Chromium with --disable-popup-blocking for this."""
    context = run(browser.createIncognitoBrowserContext())
    page = run(context.newPage())
    run(page.goto(site + "/"))
    created = []
    context.on("targetcreated", created.append)
    run(page.goto(site + "/opens"))
    run(asyncio.sleep(1))
    assert run(page.evaluate("() => window.answer === null")) is True
    assert created == []
    run(context.close())


def test_the_viewport_is_the_profile_screen_not_800x600(page, run):
    """The README promises it: a page is as wide as the screen the profile
    declares, not the 800x600 Puppeteer sets on Chromium."""
    inner, screen = run(page.evaluate("() => [window.innerWidth, screen.width]"))
    assert page.viewport["width"] == inner == screen != 800
    other = run(page.browser.newPage())
    for width in (375, 400):
        run(other.setViewport({"width": width, "height": 700}))
        assert run(other.evaluate("() => window.innerWidth")) == width
    run(other.close())


def test_a_humanized_click_and_move_fire_one_click_and_end_on_the_target(page, run):
    """The pointer travels along a path, so a page counts more `mousemove` than on Chromium, and nothing else: one click still
    fires each of its events once and in order, and a move ends on the point it was asked for."""
    run(page.mouse.move(1, 1))
    run(page.evaluate("""() => {
        const box = document.createElement('input');
        box.type = 'checkbox'; box.id = 'box';
        box.style.cssText = 'position:fixed;left:300px;top:200px;width:60px;height:60px;margin:0';
        document.body.append(box);
        window.seen = [];
        for (const t of ['mouseover', 'mouseenter', 'mousemove', 'mousedown', 'mouseup', 'click', 'input', 'change',
                         'mouseout', 'mouseleave'])
          box.addEventListener(t, () => window.seen.push(t));
    }"""))
    run(page.click("#box"))
    seen = run(page.evaluate("() => window.seen"))
    collapsed = [t for i, t in enumerate(seen) if i == 0 or t != "mousemove" or seen[i - 1] != "mousemove"]
    assert collapsed == ["mouseover", "mouseenter", "mousemove", "mousedown", "mouseup", "click", "input", "change"]
    run(page.mouse.move(100, 100))
    run(page.evaluate("""() => {
        window.path = [];
        document.addEventListener('mousemove', e => window.path.push([e.clientX, e.clientY]));
    }"""))
    run(page.mouse.move(200, 300, steps=5))
    path = run(page.evaluate("() => window.path"))
    assert len(path) > 5 and path[-1] == [200, 300]


def test_the_screen_keeps_the_profile_orientation_whatever_the_viewport(page, run):
    """The screen is the one the profile declares: a viewport taller than wide does not turn it."""
    read = "() => [screen.orientation.type, screen.width > screen.height]"
    assert run(page.evaluate(read)) == ["landscape-primary", True]
    other = run(page.browser.newPage())
    run(other.setViewport({"width": 375, "height": 700}))
    assert run(other.evaluate(read)) == ["landscape-primary", True]
    run(other.close())


def test_an_evaluate_is_one_round_trip(page, run, site):
    """The README says it: a function that returns a node is one call to the browser, where pyppeteer makes three, so
    a waiter that the same call satisfies may not have resolved when the call returns."""
    run(page.goto(site + "/"))
    frame = page.frames[1]
    send, sent = page._writer.send, []

    def counted(*args):
        sent.append(args[1])
        return send(*args)

    page._writer.send = counted
    try:
        run(frame.evaluate("tag => document.body.appendChild(document.createElement(tag))", "div"))
    finally:
        page._writer.send = send
    assert sent == ["Protocol Error (Runtime.callFunctionOn)"]


def test_a_stylesheet_a_service_worker_answers_after_a_reload_has_no_response_event(page, run, site):
    """The README says it: after a reload the page has the stylesheet its service worker answered, and the client
    hears of the document and not of the stylesheet. Red on the day the client is told."""
    run(page.goto(site + "/sw/page.html"))
    run(page.evaluate("async () => await window.active"))
    responses = {}
    page.on("response", lambda r: responses.__setitem__(r.url.rsplit("/", 1)[-1], r))
    run(page.reload())
    assert run(page.evaluate("() => getComputedStyle(document.querySelector('p')).color")) == "rgb(1, 2, 3)"
    assert responses["page.html"].fromServiceWorker
    assert "style.css" not in responses
    run(page.evaluate("async () => (await navigator.serviceWorker.getRegistration()).unregister()"))


def test_popups(page, run):
    popups = []
    page.on("popup", lambda p: popups.append(p))
    run(page.click("#blank"))
    for _ in range(50):
        if popups:
            break
        run(asyncio.sleep(0.1))
    assert popups, "no popup event"
    popup = popups[0]
    run(popup.waitForSelector("#where"))
    assert run(popup.title()) == "Second page"
    run(popup.close())


def test_cookies(page, run, site):
    run(page.setCookie({"name": "k", "value": "v"}))
    cookies = run(page.cookies())
    assert any(c["name"] == "k" and c["value"] == "v" for c in cookies)
    assert "k=v" in run(page.evaluate("() => document.cookie"))
    run(page.deleteCookie({"name": "k"}))
    assert not any(c["name"] == "k" for c in run(page.cookies()))


def test_screenshots(page, run, tmp_path):
    png = run(page.screenshot())
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    target = tmp_path / "shot.png"
    run(page.screenshot({"path": str(target)}))
    assert target.stat().st_size > 0
    el = run(page.querySelector("#btn"))
    assert run(el.screenshot())[:4] == b"\x89PNG"


def test_incognito_context_has_its_own_cookies(browser, run, site):
    ctx = run(browser.createIncognitoBrowserContext())
    p = run(ctx.newPage())
    run(p.goto(site + "/second"))
    run(p.setCookie({"name": "only_here", "value": "1"}))
    main = run(browser.pages())[0]
    run(main.goto(site + "/second"))
    assert not any(c["name"] == "only_here" for c in run(main.cookies()))
    run(ctx.close())


def test_the_profile_reaches_the_page(page, run):
    assert run(page.evaluate("() => navigator.language")) == "en-US"
    assert run(page.evaluate(
        "() => Intl.DateTimeFormat().resolvedOptions().timeZone")) == "Europe/London"
    assert run(page.evaluate("() => screen.width")) >= run(
        page.evaluate("() => window.innerWidth")) > 0
