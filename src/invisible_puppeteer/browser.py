"""`Browser` and `BrowserContext`, with pyppeteer's methods and events."""
from __future__ import annotations

import asyncio
from typing import Dict, List, Optional

from . import _bridge, errors
from ._events import EventEmitter
from .page import Page
from .target import Target


class EngineProcess:
    """`browser.process`, as much of a `Popen` as pyppeteer's callers use.

    Ending it ends the launch's whole tree: on Windows the process the spawn
    returned may be the launcher stub of the browser, not the browser."""

    def __init__(self, process) -> None:
        self._process = process

    @property
    def pid(self) -> int:
        return self._process.pid

    @property
    def returncode(self) -> Optional[int]:
        return self._process.returncode

    def poll(self) -> Optional[int]:
        return self._process.poll()

    def wait(self, timeout: Optional[float] = None) -> int:
        return self._process.wait(timeout)

    def terminate(self) -> None:
        tree = getattr(self._process, "tree", None)
        if tree is None:
            self._process.terminate()
        else:
            tree.end()

    kill = terminate


class BrowserContext(EventEmitter):
    def __init__(self, browser: "Browser", engine_context, incognito: bool) -> None:
        super().__init__(browser._loop)
        self._browser = browser
        self._engine = engine_context
        self._incognito = incognito

    @property
    def browser(self) -> "Browser":
        return self._browser

    def isIncognito(self) -> bool:
        return self._incognito

    isIncognite = isIncognito

    def targets(self) -> List[Target]:
        return [t for t in self._browser.targets() if t.browserContext is self]

    async def pages(self) -> List[Page]:
        """Every open tab of this context, including those the site opened."""
        return [await self._browser._page_for(self, tid)
                for tid in self._engine.live_targets()]

    async def newPage(self) -> Page:
        await _bridge.run(self._browser._session._before_new_page)
        async with self._browser._new_page_lock:
            try:
                engine_page = await _bridge.run(self._engine.new_page)
            except errors.NetworkError as e:
                if "pipe closed" in str(e) or "pipe is closed" in str(e):
                    # pyppeteer's class for a browser that is gone.
                    raise ConnectionError(str(e)) from e
                raise
            page = self._browser._wrap(self, engine_page)
        # Said before `newPage` returns, as in pyppeteer.
        self._browser._created(page)
        return page

    async def close(self) -> None:
        if not self._incognito:
            # pyppeteer's words (`browser.py`); until 0.6.0 puppeteer's.
            raise errors.BrowserError("Non-incognito profile cannot be closed")
        for page in list(self._browser._pages.values()):
            if page._context is self:
                page._closed = True
        await _bridge.run(self._engine.close)
        if self in self._browser._contexts:
            self._browser._contexts.remove(self)


class Browser(EventEmitter):
    """The launched patched Firefox. Same methods as pyppeteer's Browser."""

    Events = type("Events", (), {"TargetCreated": "targetcreated",
                                 "TargetDestroyed": "targetdestroyed",
                                 "TargetChanged": "targetchanged",
                                 "Disconnected": "disconnected"})

    def __init__(self, session, engine_browser, engine_context, loop,
                 *, slow_mo: float = 0.0, context_options: Optional[dict] = None) -> None:
        super().__init__(loop)
        self._session = session
        self._engine = engine_browser
        self._slow_mo = float(slow_mo or 0)
        self._context_options = dict(context_options or {})
        #: `launch(defaultViewport=None)`: `page.viewport` is None, the
        #: window keeps the size the profile declares.
        self._no_default_viewport = False
        self._pages: Dict[str, Page] = {}
        self._default_context = BrowserContext(self, engine_context, incognito=False)
        self._contexts: List[BrowserContext] = []
        self._closed = False
        self._targets: Dict[str, Target] = {}
        #: tabs the engine attached and this client has not announced yet
        self._pending: set = set()
        #: tabs being adopted, so that two callers build one `Page`
        self._adopting: Dict[str, asyncio.Future] = {}
        #: held while a tab of ours is being born, so that its announcement
        #: does not adopt it beside `newPage`
        self._new_page_lock = asyncio.Lock()
        self._browser_target = Target(self._default_context, "browser")
        self._browser_target._announced = True
        engine_browser.conn.add_listener(self._on_browser_event)

    # ── plumbing ────────────────────────────────────────────────────────────
    def _context_of(self, engine_context_id) -> Optional[BrowserContext]:
        for ctx in [self._default_context] + self._contexts:
            if ctx._engine.context_id == engine_context_id:
                return ctx
        return None

    def _wrap(self, context: BrowserContext, engine_page) -> Page:
        page = self._pages.get(engine_page.target_id)
        if page is None:
            page = Page(self, context, engine_page, self._loop)
            self._session._prepare_page(engine_page)
            self._pages[engine_page.target_id] = page
            self._target(context, engine_page.target_id)._page = page
        return page

    def _target(self, context: BrowserContext, target_id: str) -> Target:
        target = self._targets.get(target_id)
        if target is None:
            target = self._targets[target_id] = Target(context, "page", target_id)
            # A tab that was never announced as new was there before.
            target._announced = target_id not in self._pending
        return target

    async def _page_for(self, context: BrowserContext, target_id: str) -> Page:
        page = self._pages.get(target_id)
        if page is not None:
            return page
        adopting = self._adopting.get(target_id)
        if adopting is None:
            async def adopt() -> Page:
                try:
                    engine_page = await _bridge.run(context._engine.adopt, target_id)
                    return self._wrap(context, engine_page)
                finally:
                    self._adopting.pop(target_id, None)
            adopting = self._adopting[target_id] = asyncio.ensure_future(adopt())
        return await asyncio.shield(adopting)

    def _created(self, page: Page, opener_id: Optional[str] = None) -> None:
        """`targetcreated`, once for a tab, whoever saw it first."""
        target_id = page._engine.target_id
        self._pending.discard(target_id)
        target = self._target(page._context, target_id)
        target._page = page
        target._opener_id = target._opener_id or opener_id
        if target._announced or page._closed:
            return
        target._announced = True
        target._seen = page.url or "about:blank"
        self.emit("targetcreated", target)
        page._context.emit("targetcreated", target)

    def _url_changed(self, page: Page, url: str) -> None:
        """On the reader thread: the main frame of `page` is at `url`."""
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._changed, page, url)

    def _changed(self, page: Page, url: str) -> None:
        target = self._targets.get(page._engine.target_id)
        if target is None or url == target._seen:
            return
        target._seen = url
        if target._announced:
            self.emit("targetchanged", target)
            page._context.emit("targetchanged", target)

    def _destroyed(self, target: Target) -> None:
        self.emit("targetdestroyed", target)
        target.browserContext.emit("targetdestroyed", target)

    def _on_browser_event(self, method: str, params: dict, session) -> None:
        """On the reader thread. A new tab is announced as a target, and one
        a SITE opened as a `popup` on its opener; a closed tab emits `close`."""
        if method == "Browser.attachedToTarget":
            info = params.get("targetInfo") or {}
            if self._loop is not None and not self._loop.is_closed():
                self._pending.add(info.get("targetId"))
                self._loop.call_soon_threadsafe(
                    lambda: asyncio.ensure_future(self._announce(info)))
        elif method == "Browser.detachedFromTarget":
            page = self._pages.pop(params.get("targetId"), None)
            if page is not None:
                page._gone.set()
                page._writer.close()
                if not page._closed:
                    page._closed = True
                    page.emit_threadsafe("close")
            self._pending.discard(params.get("targetId"))
            target = self._targets.pop(params.get("targetId"), None)
            if (target is not None and target._announced
                    and self._loop is not None and not self._loop.is_closed()):
                self._loop.call_soon_threadsafe(self._destroyed, target)

    async def _announce(self, info: dict) -> None:
        target_id = info["targetId"]
        context = self._context_of(info.get("browserContextId") or None)
        opener = self._pages.get(info.get("openerId"))
        # A tab of `newPage` waits for `newPage` to have built it.
        async with self._new_page_lock:
            pass
        if context is None or target_id not in self._pending | set(self._pages):
            self._pending.discard(target_id)
            return
        try:
            page = await self._page_for(context, target_id)
        except Exception:
            self._pending.discard(target_id)
            return
        if opener is not None:
            opener.emit("popup", page)
        self._created(page, info.get("openerId"))

    # ── pyppeteer's surface ─────────────────────────────────────────────────
    @property
    def process(self) -> Optional[EngineProcess]:
        process = getattr(self._engine.conn, "_process", None)
        return None if process is None else EngineProcess(process)

    @property
    def wsEndpoint(self) -> str:
        raise errors.BrowserError(
            "there is no websocket endpoint: the browser is driven over a pipe")

    @property
    def browserContexts(self) -> List[BrowserContext]:
        return [self._default_context] + list(self._contexts)

    async def createIncognitoBrowserContext(self) -> BrowserContext:
        """A fresh container with its own cookies and storage, created with
        the same profile-derived options as the default one."""
        # After a change of the profile's persona file, a new context follows
        # it (empty before any change).
        engine_context = await _bridge.run(
            self._engine.new_context,
            {**self._context_options, **self._engine.live_defaults()})
        context = BrowserContext(self, engine_context, incognito=True)
        self._contexts.append(context)
        return context

    createIncogniteBrowserContext = createIncognitoBrowserContext

    async def newPage(self) -> Page:
        return await self._default_context.newPage()

    async def pages(self) -> List[Page]:
        out: List[Page] = []
        for context in self.browserContexts:
            out.extend(await context.pages())
        return out

    def targets(self) -> List[Target]:
        out = [self._browser_target]
        for context in self.browserContexts:
            out.extend(self._target(context, tid)
                       for tid in context._engine.live_targets()
                       if tid not in self._pending)
        return out

    def _target_of(self, page: Page) -> Target:
        return self._target(page._context, page._engine.target_id)

    async def version(self) -> str:
        """Product and version, as pyppeteer answers (`HeadlessChrome/71.0...`):
        here `Firefox/151.0`."""
        version = self._engine.version or ""
        return version if "/" in version else "Firefox/" + version

    async def userAgent(self) -> str:
        info = await _bridge.run(self._engine.conn.send, "Browser.getInfo", {})
        return (info or {}).get("userAgent") or ""

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for page in list(self._pages.values()):
            page._closed = True
            page._writer.close()
        await _bridge.run(self._session._teardown)
        self.emit("disconnected")

    async def disconnect(self) -> None:
        """There is no remote browser to leave running: disconnecting ends it."""
        await self.close()


__all__ = ["Browser", "BrowserContext"]
