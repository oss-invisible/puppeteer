"""`browser.targets()` and the `target*` events, over a fake engine."""
import asyncio
from types import SimpleNamespace

from invisible_puppeteer import browser as browser_module
from invisible_puppeteer.browser import Browser


class FakePage:
    def __init__(self, browser, context, engine, loop):
        self._browser, self._context, self._engine = browser, context, engine
        self._closed = False
        self._gone = SimpleNamespace(set=lambda: None)
        self._writer = SimpleNamespace(close=lambda: None)
        self.url = "about:blank"
        self.emitted = []

    def emit(self, *args):
        self.emitted.append(args)

    def emit_threadsafe(self, *args):
        self.emitted.append(args)


class FakeContext:
    context_id = None

    def __init__(self):
        self.tabs = []
        self.browser = None

    def live_targets(self):
        return list(self.tabs)

    def _engine_page(self, target_id):
        return SimpleNamespace(target_id=target_id, conn=None)

    def attach(self, target_id, opener=None):
        self.tabs.append(target_id)
        self.browser._on_browser_event("Browser.attachedToTarget", {
            "targetInfo": {"targetId": target_id, "openerId": opener}}, None)

    def detach(self, target_id):
        self.tabs.remove(target_id)
        self.browser._on_browser_event(
            "Browser.detachedFromTarget", {"targetId": target_id}, None)

    def new_page(self):
        self.attach("new")
        return self._engine_page("new")

    def adopt(self, target_id):
        return self._engine_page(target_id)


def run(scenario, monkeypatch):
    monkeypatch.setattr(browser_module, "Page", FakePage)

    async def main():
        engine = FakeContext()
        engine.tabs.append("first")
        browser = Browser(
            SimpleNamespace(_before_new_page=lambda: None, _prepare_page=lambda p: None),
            SimpleNamespace(conn=SimpleNamespace(add_listener=lambda fn: None)),
            engine, asyncio.get_running_loop())
        engine.browser = browser
        browser._wrap(browser._default_context, engine._engine_page("first"))
        said = []
        for name in ("targetcreated", "targetchanged", "targetdestroyed"):
            browser.on(name, lambda t, name=name: said.append((name, t.url)))
        await scenario(browser, engine, said)

    asyncio.run(main())


async def settle():
    for _ in range(20):
        await asyncio.sleep(0.01)


def test_a_new_page_is_announced_once_then_changed_then_destroyed(monkeypatch):
    async def scenario(browser, engine, said):
        page = await browser.newPage()
        await settle()
        assert said == [("targetcreated", "about:blank")]
        page.url = "http://localhost/a"
        browser._url_changed(page, page.url)
        browser._url_changed(page, page.url)
        await settle()
        engine.detach("new")
        await settle()
        assert said[1:] == [("targetchanged", "http://localhost/a"),
                            ("targetdestroyed", "http://localhost/a")]

    run(scenario, monkeypatch)


def test_a_tab_the_site_opens_is_a_target_with_its_opener(monkeypatch):
    async def scenario(browser, engine, said):
        created = []
        browser.on("targetcreated", created.append)
        engine.attach("popup", opener="first")
        await settle()
        first = browser._pages["first"]
        [target] = created
        assert target.opener is browser._target_of(first)
        assert [a[0] for a in first.emitted] == ["popup"]
        assert await target.page() is browser._pages["popup"]

    run(scenario, monkeypatch)


def test_targets_lists_the_browser_and_every_tab(monkeypatch):
    async def scenario(browser, engine, said):
        assert [(t.type, t.url) for t in browser.targets()] == [
            ("browser", ""), ("page", "about:blank")]
        assert len(browser.browserContexts[0].targets()) == 2
        assert said == []

    run(scenario, monkeypatch)
