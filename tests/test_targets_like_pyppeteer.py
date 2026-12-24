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
        said = Said()
        for name in ("targetcreated", "targetchanged", "targetdestroyed"):
            browser.on(name, lambda t, name=name: said.add((name, t.url)))
        await scenario(browser, engine, said)

    asyncio.run(main())


class Said(list):
    """The target events, in the order they were said."""

    def __init__(self):
        super().__init__()
        self._more = asyncio.Event()

    def add(self, event):
        self.append(event)
        self._more.set()

    async def reach(self, count):
        """Until `count` events have been said; the limit only tells a hang."""
        async def wait():
            while len(self) < count:
                self._more.clear()
                await self._more.wait()

        await asyncio.wait_for(wait(), 30)


def test_a_new_page_is_announced_once_then_changed_then_destroyed(monkeypatch):
    async def scenario(browser, engine, said):
        page = await browser.newPage()
        await said.reach(1)
        assert said == [("targetcreated", "about:blank")]
        page.url = "http://localhost/a"
        browser._url_changed(page, page.url)
        browser._url_changed(page, page.url)
        await said.reach(2)
        engine.detach("new")
        await said.reach(3)
        assert said[1:] == [("targetchanged", "http://localhost/a"),
                            ("targetdestroyed", "http://localhost/a")]

    run(scenario, monkeypatch)


def test_a_tab_the_site_opens_is_a_target_with_its_opener(monkeypatch):
    async def scenario(browser, engine, said):
        created = []
        browser.on("targetcreated", created.append)
        engine.attach("popup", opener="first")
        await said.reach(1)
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
