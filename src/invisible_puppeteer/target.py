"""pyppeteer's `Target`: a tab of the browser, or the browser itself."""
from __future__ import annotations

from typing import TYPE_CHECKING, Optional

from . import errors

if TYPE_CHECKING:  # pragma: no cover
    from .browser import Browser, BrowserContext
    from .page import Page


class Target:
    def __init__(self, context: "BrowserContext", kind: str,
                 target_id: Optional[str] = None) -> None:
        self._context = context
        self._kind = kind
        self._id = target_id
        self._opener_id: Optional[str] = None
        self._page: Optional["Page"] = None
        #: whether `targetcreated` has been said, and the address said last
        self._announced = False
        self._seen = "" if kind == "browser" else "about:blank"

    @property
    def type(self) -> str:
        """`page` or `browser`. Firefox's protocol announces no worker of a
        site as a target."""
        return self._kind

    @property
    def url(self) -> str:
        return self._page.url if self._page is not None else self._seen

    @property
    def browser(self) -> "Browser":
        return self._context.browser

    @property
    def browserContext(self) -> "BrowserContext":
        return self._context

    @property
    def opener(self) -> Optional["Target"]:
        if self._opener_id is None:
            return None
        return self.browser._targets.get(self._opener_id)

    async def createCDPSession(self):
        """Refused: Firefox does not speak the Chrome DevTools Protocol."""
        raise errors.PyppeteerError("createCDPSession is not supported by this browser")

    async def page(self) -> Optional["Page"]:
        if self._kind == "page" and self._page is None:
            await self.browser._page_for(self._context, self._id)
        return self._page
