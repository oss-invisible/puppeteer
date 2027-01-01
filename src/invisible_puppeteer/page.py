"""`Page`, `Frame` and the objects around them, with pyppeteer's methods.

Every method is a coroutine, as in pyppeteer, and every engine call it makes
runs off the event loop (`_bridge.run`). The engine page underneath is the one
invisible_playwright drives: the same lifecycle, the same injected script in
the same utility world, the same `Actions`.
"""
from __future__ import annotations

import asyncio
import base64
import http
import json
import logging
import mimetypes
import threading
import time
import urllib.parse
from typing import Any, Awaitable, Callable, Dict, List, Optional, Union

from . import _bridge, errors
from ._events import EventEmitter
from ._inorder import Writer
from invisible_core.juggler.deadline import Deadline
from invisible_core.juggler.injected import ContextDestroyed, FrameDetached, js_truthy
from invisible_core.juggler.keyboard import UnknownKey
from invisible_core.juggler.lifecycle import NavigationError, NavigationMark
from .element_handle import ElementHandle, JSHandle

#: How every navigation wait here is decided: pyppeteer's `NavigatorWatcher`
#: completes when the frame carries a document other than the one it had when
#: the wait began and that document and every child frame have the expected
#: events (`_checkLifecycleComplete`, `_checkLifecycle`). It never says
#: interrupted. The core counts only the children that have started loading,
#: puppeteer's own later rule: a lazy iframe out of view never starts.
_FOLLOW = {"replaced": "follow", "children": True}


def _through_stops(engine, frame_id, state, deadline, before, wait):
    """`wait()`, one wait of `_FOLLOW`, and on through a stop that another
    navigation caused.

    The engine says `NS_BINDING_ABORTED` from the browser's own process, when
    the document request is cut; what the page did to cut it (the navigation
    that takes its place) comes from the page's process, afterwards. So at the
    stop it is not yet known whether anything took the frame. One round trip
    with the page's process answers that: its reply arrives after everything
    that process had already said. It is a barrier, not a wait for a time,
    and it runs in this client's isolated world, which the page does not see.
    Nothing in the navigation's place: the stop is the answer. Else the
    replacing navigation is waited for, within the caller's one `deadline`.

    `before` is the frame's mark from before the command: the replacing
    document is the first one committed after its count. A count of zero
    would name the page the frame already had."""
    while True:
        try:
            return wait()
        except NavigationError as e:
            if str(e) != "NS_BINDING_ABORTED":
                raise
            try:
                engine.injected.evaluate(frame_id, "0", timeout=deadline.left())
            except ContextDestroyed:
                raise TimeoutError("the page did not answer after a stopped "
                                   "navigation") from None
            now = engine.lifecycle.mark(frame_id)
            if now.navigation == e.navigation:
                raise
            since = NavigationMark(e.navigation, now.same_document,
                                   now.interruptions, before.commits)

            def wait(since=since):
                return engine.lifecycle.wait_for_new_navigation(
                    frame_id, since, state, timeout=deadline.left(), **_FOLLOW)

#: pyppeteer's `waitUntil` values (`pyppeteerToProtocolLifecycle`), as the
#: engine's load states. `documentloaded` is pyppeteer's old name, accepted
#: with a warning. `networkidle2` is the engine's own networkidle2, "at most
#: two requests for 500 ms" as in pyppeteer; until 0.5.0 it was networkidle,
#: none in flight, and a page that keeps two requests open never reached it.
_WAIT_UNTIL = {"load": "load", "domcontentloaded": "domcontentloaded",
               "documentloaded": "domcontentloaded",
               "networkidle0": "networkidle", "networkidle2": "networkidle2"}
#: networkidle implies networkidle2 (none in flight is at most two), so it is
#: the later of the two.
_ORDER = ["commit", "domcontentloaded", "load", "networkidle2", "networkidle"]


def _state(options: dict) -> str:
    """One engine state for a navigation's options, validated as pyppeteer's
    `NavigatorWatcher._validate_options` does, before anything is sent: the
    same errors in the same order, and the latest of the states asked for,
    since waiting for it waits for the others too."""
    if "networkIdleTimeout" in options:
        raise ValueError("`networkIdleTimeout` option is no longer supported.")
    if "networkIdleInflight" in options:
        raise ValueError("`networkIdleInflight` option is no longer supported.")
    if options.get("waitUntil") == "networkidle":
        # pyppeteer's words, its spelling included.
        raise ValueError("`networkidle` option is no logner supported. "
                         "Use `networkidle2` instead.")
    if options.get("waitUntil") == "documentloaded":
        logging.getLogger("pyppeteer.navigator_watcher").warning(
            "`documentloaded` option is no longer supported. "
            "Use `domcontentloaded` instead.")
    wait_until = options.get("waitUntil", "load")
    if isinstance(wait_until, list):
        names = wait_until
    elif isinstance(wait_until, str):
        names = [wait_until]
    else:
        raise TypeError("`waitUntil` option should be str or list of str, "
                        "but got type %s" % type(wait_until))
    states = []
    for name in names:
        if name not in _WAIT_UNTIL:
            raise ValueError("Unknown value for options.waitUntil: %s" % name)
        states.append(_WAIT_UNTIL[name])
    return max(states, key=_ORDER.index)


def _sent_to(cookie: dict, url: str) -> bool:
    """Would this cookie be sent to `url`? RFC 6265 section 5.4, which is how
    Chrome's `Network.getCookies` and `Network.deleteCookies` read a URL for
    pyppeteer: a host-only cookie on its host alone and a domain cookie
    (leading dot) on it and its subdomains; the path equal or a prefix that
    ends at a '/'; a `secure` cookie only to https."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    path = parts.path or "/"
    domain = (cookie.get("domain") or "").lower()
    if domain.startswith("."):
        if host != domain[1:] and not host.endswith(domain):
            return False
    elif host != domain:
        return False
    cpath = cookie.get("path") or "/"
    if path != cpath and not (path.startswith(cpath) and
                              (cpath.endswith("/") or path[len(cpath)] == "/")):
        return False
    return not (cookie.get("secure") and parts.scheme != "https")


#: why a parameter of the device is refused after launch
SET_AT_LAUNCH = ("it is set at launch, in defaultViewport; setViewport changes "
                 "only width and height")


class ExecutionContext:
    """What `frame.executionContext()` hands back: evaluation in the page."""

    def __init__(self, frame: "Frame") -> None:
        self._frame = frame

    @property
    def frame(self) -> "Frame":
        return self._frame

    async def evaluate(self, pageFunction: str, *args: Any, force_expr: bool = False) -> Any:
        return await self._frame.evaluate(pageFunction, *args, force_expr=force_expr)

    async def evaluateHandle(self, pageFunction: str, *args: Any,
                             force_expr: bool = False) -> JSHandle:
        return await self._frame.evaluateHandle(pageFunction, *args,
                                                force_expr=force_expr)

    async def queryObjects(self, prototypeHandle: JSHandle) -> JSHandle:
        raise errors.PyppeteerError("queryObjects is not supported: the engine "
                                    "has no heap walk")


async def _sleep_at_least(seconds: float) -> None:
    """Sleeps until `seconds` have passed on `time.perf_counter`. asyncio runs a timer up to one resolution of its clock
    early (15.6 ms on Windows), so one sleep can end before its time."""
    end = time.perf_counter() + seconds
    await asyncio.sleep(seconds)
    while True:
        left = end - time.perf_counter()
        if left <= 0:
            return
        await asyncio.sleep(max(left, time.get_clock_info("monotonic").resolution))


class Frame:
    def __init__(self, page: "Page", frame_id: str) -> None:
        self._page = page
        self._id = frame_id
        self._execution_context = ExecutionContext(self)
        #: The lifecycle's frame, held: it outlives the frame's detachment,
        #: so a detached frame still says its url and name, as pyppeteer's.
        self._known = page._engine.lifecycle.frame(frame_id)

    def _current(self):
        """The lifecycle's frame while it is attached, else the last one."""
        frame = self._engine.lifecycle.frame(self._id)
        if frame is not None:
            self._known = frame
        return self._known

    # ── identity ────────────────────────────────────────────────────────────
    @property
    def _engine(self):
        return self._page._engine

    @property
    def name(self) -> str:
        return getattr(self._current(), "name", "") or ""

    @property
    def url(self) -> str:
        return getattr(self._current(), "url", "") or ""

    @property
    def parentFrame(self) -> Optional["Frame"]:
        frame = self._engine.lifecycle.frame(self._id)
        parent = getattr(frame, "parent", None)
        return self._page._frame(parent) if parent else None

    @property
    def childFrames(self) -> List["Frame"]:
        return [self._page._frame(fid) for fid, f in
                list(self._engine.lifecycle.frames.items())
                if getattr(f, "parent", None) == self._id]

    def isDetached(self) -> bool:
        return self._id not in self._engine.lifecycle.frames

    async def executionContext(self) -> ExecutionContext:
        return self._execution_context

    # ── evaluation ──────────────────────────────────────────────────────────
    def _evaluation(self, page_function: str, args, *, by_value: bool,
                    force_expr: bool) -> "asyncio.Future":
        """Run a page function in the caller's world; the future takes the raw result, in the order the browser answered
        (`_inorder`).

        ⛔ THE CALLER'S FUNCTION IS THE ONLY CODE THAT RUNS OUTSIDE THE UTILITY
        WORLD, and it runs in the caller's world ([B322]): the page's own
        additions are visible there, its replacements of standard APIs are
        not. The
        arguments go in as protocol values; an ElementHandle, which lives in
        the utility world, crosses with `Page.adoptNode`; the result is either
        serialized by the engine's sandbox (by value) or kept as a handle.

        ⛔ AND IT IS SENT ONCE. A world that went under it does not say whether
        it ran (a function waiting on a promise when its page navigated is
        refused by the new page in the same words as one that never ran), and
        until 0.3.7 it was sent again into the new page, which ran it twice
        ([B285]). pyppeteer raises NetworkError at once, and so does this."""
        engine = self._engine
        inj = engine.injected

        expression = force_expr or not _bridge.is_jsfunc(page_function)

        def ready() -> bool:
            # an ElementHandle is carried with a round trip; a world not there yet is waited for
            if not expression and any(isinstance(a, ElementHandle) for a in args):
                return False
            try:
                inj.caller_context(self._id, timeout=0)
            except TimeoutError:
                return False
            except Exception:
                pass  # `write` meets it again and the call gets it
            return True

        def write(on_done):
            ctx = inj.caller_context(self._id)
            owned: List[str] = []
            try:
                if expression:
                    inj.evaluate_raw_async(ctx, page_function, by_value=by_value, on_done=on_done,
                                           timeout=self._page._timeout_s)
                    return
                protocol_args = []
                for a in args:
                    if isinstance(a, JSHandle) and a._disposed:
                        raise errors.ElementHandleError("JSHandle is disposed!")
                    if isinstance(a, ElementHandle):
                        if a._frame._page is not self._page or a._frame._id != self._id:
                            raise errors.ElementHandleError(
                                "JSHandles can be evaluated only in the context "
                                "they were created!")
                        oid = inj.node_to_caller(self._id, a._oid)
                        if not oid:
                            raise errors.ElementHandleError(
                                "Node is detached from document")
                        owned.append(oid)
                        protocol_args.append({"objectId": oid})
                    elif isinstance(a, JSHandle):
                        protocol_args.append(a._as_argument())
                    else:
                        protocol_args.append(_bridge.plain_argument(a))
                inj.call_raw_async(ctx, page_function, protocol_args, by_value=by_value, on_done=on_done,
                                   timeout=self._page._timeout_s)
            finally:
                # after the write of the call: the engine takes the two in order, so the arguments are read before they go
                for oid in owned:
                    inj.release(ctx, oid)
        # the words of pyppeteer's error, which name its own protocol
        where = "Protocol Error (Runtime.%s)" % ("evaluate" if expression else "callFunctionOn")
        return self._page._writer.send(self._id, where, ready, write)

    async def evaluate(self, pageFunction: str, *args: Any, force_expr: bool = False) -> Any:
        """Evaluates a function (called with ``args``) or an expression in the
        page, and returns its JSON value. A returned promise is awaited."""
        try:
            remote = await _bridge.translated(self._evaluation(pageFunction, args, by_value=True,
                                                               force_expr=force_expr))
        except errors.NetworkError as e:
            # pyppeteer's `ExecutionContext.evaluate`: a result that cannot be
            # returned by value (a window, a circular object) is None.
            if "Object is not serializable" in str(e):
                return None
            raise
        return _bridge.value_of(remote)

    async def evaluateHandle(self, pageFunction: str, *args: Any,
                             force_expr: bool = False) -> JSHandle:
        """Like evaluate, but returns a handle; a node comes back as an
        ElementHandle."""
        remote = await _bridge.translated(self._evaluation(pageFunction, args, by_value=False,
                                                           force_expr=force_expr))
        return await self._handle(remote)

    async def _handle(self, remote: dict) -> JSHandle:
        """`_handle_from_remote` from the loop: only a node needs the browser, and a thread to wait for it."""
        if remote.get("subtype") == "node" and remote.get("objectId"):
            return await _bridge.run(self._handle_from_remote, remote)
        return self._handle_from_remote(remote)

    def _handle_from_remote(self, remote: dict) -> JSHandle:
        """A handle for a caller-world RemoteObject. Blocking for a node, which is
        carried into the utility world; call it off the loop."""
        if remote.get("subtype") == "node" and remote.get("objectId"):
            inj = self._engine.injected
            adopted = inj.adopt(self._id, remote["objectId"])
            inj.release(inj.caller_context(self._id), remote["objectId"])
            if adopted:
                return ElementHandle(self, adopted)
        return JSHandle(self, remote.get("objectId") or "", remote)

    # ── finding ─────────────────────────────────────────────────────────────
    async def _query(self, root: Optional[str], by: str, value: str) -> List[ElementHandle]:
        def run():
            return self._engine.injected.in_current_world(
                lambda _: _bridge.query(self._engine, self._id, root, by, value),
                timeout=30.0)
        oids = await _bridge.run(run)
        return [ElementHandle(self, oid) for oid in oids]

    async def querySelector(self, selector: str) -> Optional[ElementHandle]:
        found = await self._query(None, "css", selector)
        return found[0] if found else None

    async def querySelectorAll(self, selector: str) -> List[ElementHandle]:
        return await self._query(None, "css", selector)

    async def xpath(self, expression: str) -> List[ElementHandle]:
        return await self._query(None, "xpath", expression)

    async def querySelectorEval(self, selector: str, pageFunction: str, *args: Any) -> Any:
        element = await self.querySelector(selector)
        if element is None:
            raise errors.ElementHandleError(
                'Error: failed to find element matching selector "%s"' % selector)
        return await self.evaluate(pageFunction, element, *args)

    async def querySelectorAllEval(self, selector: str, pageFunction: str, *args: Any) -> Any:
        elements = await self.querySelectorAll(selector)
        array = await self.evaluateHandle("(...els) => els", *elements)
        return await self.evaluate(pageFunction, array, *args)

    J = querySelector
    Jx = xpath
    Jeval = querySelectorEval
    JJ = querySelectorAll
    JJeval = querySelectorAllEval

    async def _element(self, selector: str) -> ElementHandle:
        element = await self.querySelector(selector)
        if element is None:
            raise errors.PageError("No node found for selector: " + selector)
        return element

    # ── the document ────────────────────────────────────────────────────────
    async def content(self) -> str:
        return await _bridge.run(lambda: self._engine.injected.content(self._id))

    async def setContent(self, html: str) -> None:
        """Replaces the document with ``html``, and returns: pyppeteer's
        `setContent` is the evaluation alone, and does not wait for the
        document's `load` (until 0.3.7 this did).

        ⛔ Through `document.open/write/close` in the caller's world, which has
        the page's principal: Gecko wants `document.open()` under the
        document's own principal, and the utility world's extended principal
        is refused with "The operation is insecure".

        With `setBypassCSP`, a document whose policy limits scripts or styles
        is refused: the content is written with the page's own permissions, so
        the policy would still block it, and switching the policy off is
        something a page can tell."""
        if self._page._bypass_csp and await _bridge.run(self._policy_limits):
            raise errors.PageError(
                "setContent is not served with setBypassCSP(True) on a document "
                "whose Content-Security-Policy limits scripts or styles: call it "
                "on a page without such a policy (about:blank has none), or add "
                "what the policy blocks with addScriptTag or addStyleTag.")
        await _bridge.run(
            self._engine.injected.evaluate_in_caller,
            self._id, "(() => { document.open(); document.write(%s);"
            " document.close(); })()" % json.dumps(html), by_value=True)

    async def title(self) -> str:
        return await _bridge.run(lambda: self._engine.injected.title(self._id)) or ""

    # pyppeteer's page functions for the two tags (frame_manager.py), as they
    # are: a tag by `url` resolves once it has loaded and rejects when it does
    # not; a script by content throws when the element failed or the page's CSP
    # refused it. Firefox reports that refusal in a task it queues while the
    # element is appended, so one task queued after it comes later.
    _ADD_SCRIPT_URL = """async function addScriptUrl(url, type) {
    const script = document.createElement('script');
    script.src = url;
    if (type)
        script.type = type;
    const promise = new Promise((res, rej) => {
        script.onload = res;
        script.onerror = rej;
    });
    document.head.appendChild(script);
    await promise;
    return script;
}"""
    _ADD_SCRIPT_CONTENT = """async function addScriptContent(content, type = 'text/javascript') {
    const script = document.createElement('script');
    script.type = type;
    script.text = content;
    let error = null;
    script.onerror = e => error = e;
    const refused = e => {
        if (e.blockedURI === 'inline' && e.disposition === 'enforce'
                && e.effectiveDirective.startsWith('script-src'))
            error = new Error('Loading script failed: refused by the page');
    };
    window.addEventListener('securitypolicyviolation', refused, true);
    document.head.appendChild(script);
    await new Promise(done => {
        const channel = new MessageChannel();
        channel.port1.onmessage = done;
        channel.port2.postMessage(null);
    });
    window.removeEventListener('securitypolicyviolation', refused, true);
    if (error)
        throw error;
    return script;
}"""
    _ADD_STYLE_URL = """async function (url) {
    const link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = url;
    const promise = new Promise((res, rej) => {
        link.onload = res;
        link.onerror = rej;
    });
    document.head.appendChild(link);
    await promise;
    return link;
}"""
    _ADD_STYLE_CONTENT = """async function (content) {
    const style = document.createElement('style');
    style.type = 'text/css';
    style.appendChild(document.createTextNode(content));
    const promise = new Promise((res, rej) => {
        style.onload = res;
        style.onerror = rej;
    });
    document.head.appendChild(style);
    // a style the page's CSP refused has no sheet, and loads never
    if (!style.sheet)
        throw new Error('Loading style failed: refused by the page');
    await promise;
    return style;
}"""

    #: the directives a written document's scripts and styles answer to
    _LIMITING = ("default-src", "script-src", "script-src-elem", "script-src-attr",
                 "style-src", "style-src-elem", "style-src-attr")

    def _policy_limits(self) -> bool:
        """An enforced policy of this document limits scripts or styles.
        Blocking."""
        answer = self._engine.send("Page.getContentSecurityPolicy",
                                   {"frameId": self._id}) or {}
        policies = json.loads(answer.get("policy") or "{}").get("csp-policies", [])
        return any(not p.get("report-only") and any(n in p for n in self._LIMITING)
                   for p in policies)

    # The element of `setBypassCSP`: written from the utility world, which the
    # page's policy does not stop, as a browser extension's content script.
    # The policy stays in force for everything the page itself does.
    _ADD_PAST_POLICY = """async (injected, tag, address, text, kind, shown) => {
    const el = document.createElement(tag);
    if (tag === 'script')
        el.type = kind;
    else if (tag === 'style')
        el.type = 'text/css';
    else
        el.rel = 'stylesheet';
    let done = null;
    if (address === null) {
        el.textContent = text;
    } else {
        done = new Promise((ok, no) => {
            el.addEventListener('load', () => ok());
            el.addEventListener('error', () => no(new Error('failed to load ' + shown)));
        });
        if (tag === 'link')
            el.href = address;
        else
            el.src = address;
    }
    (document.head || document.documentElement).appendChild(el);
    await done;
    return el;
}"""

    def _add_past_policy(self, tag: str, url: Optional[str], content: Optional[str],
                         kind: str) -> ElementHandle:
        """A script or stylesheet of the caller's that the page's policy does
        not refuse. A script by content goes in by a `blob:` address, revoked
        when it has run. Blocking."""
        injected = self._engine.injected
        blob = None
        if tag == "script" and url is None:
            blob = injected.evaluate_in_caller(
                self._id, "URL.createObjectURL(new Blob([%s], "
                "{type: 'text/javascript;charset=utf-8'}))" % json.dumps(content),
                by_value=True)
        element = "link" if tag == "style" and url is not None else tag
        try:
            return ElementHandle(self, injected.call(
                self._id, self._ADD_PAST_POLICY, element, blob or url, content,
                kind, url or "the script content", by_value=False,
                repeatable=False))
        finally:
            if blob is not None:
                injected.evaluate_in_caller(
                    self._id, "URL.revokeObjectURL(%s)" % json.dumps(blob),
                    by_value=True)

    async def _add_tag(self, tag: str, url: Optional[str], content: Optional[str],
                       kind: str, template: str, args: list) -> ElementHandle:
        """pyppeteer's `template` in the caller's world, or with `setBypassCSP`
        the same element written past the page's policy."""
        if self._page._bypass_csp:
            return await _bridge.run(self._add_past_policy, tag, url, content, kind)
        return await self.evaluateHandle(template, *args)

    async def addScriptTag(self, options: Dict = None, **kwargs: str) -> ElementHandle:
        """pyppeteer's `addScriptTag`: by `url` it waits for the script to
        load and raises PageError when it does not; by `path` or `content`
        the tag is `text/javascript` unless `type` says otherwise."""
        options = _bridge.merge(options, kwargs)
        kind = options.get("type") or ""
        if isinstance(options.get("url"), str):
            url = options["url"]
            args = [url] + ([options["type"]] if "type" in options else [])
            try:
                return await self._add_tag("script", url, None, kind,
                                           self._ADD_SCRIPT_URL, args)
            except errors.ElementHandleError as e:
                raise errors.PageError("Loading script from %s failed" % url) from e
        if isinstance(options.get("path"), str):
            with open(options["path"], encoding="utf-8") as f:
                contents = f.read()
            contents += "//# sourceURL=%s" % options["path"].replace("\n", "")
            args = [contents] + ([options["type"]] if "type" in options else [])
            return await self._add_tag("script", None, contents,
                                       options.get("type", "text/javascript"),
                                       self._ADD_SCRIPT_CONTENT, args)
        if isinstance(options.get("content"), str):
            args = [options["content"]] + ([options["type"]] if "type" in options else [])
            return await self._add_tag("script", None, options["content"],
                                       options.get("type", "text/javascript"),
                                       self._ADD_SCRIPT_CONTENT, args)
        raise ValueError(
            "Provide an object with a `url`, `path` or `content` property")

    async def addStyleTag(self, options: Dict = None, **kwargs: str) -> ElementHandle:
        """pyppeteer's `addStyleTag`: the tag resolves once its stylesheet has
        loaded, and by `url` a stylesheet that does not load is PageError."""
        options = _bridge.merge(options, kwargs)
        if isinstance(options.get("url"), str):
            url = options["url"]
            try:
                return await self._add_tag("style", url, None, "",
                                           self._ADD_STYLE_URL, [url])
            except errors.ElementHandleError as e:
                raise errors.PageError("Loading style from %s failed" % url) from e
        if isinstance(options.get("path"), str):
            with open(options["path"], encoding="utf-8") as f:
                contents = f.read()
            contents += "/*# sourceURL=%s*/" % options["path"].replace("\n", "")
            return await self._add_tag("style", None, contents, "",
                                       self._ADD_STYLE_CONTENT, [contents])
        if isinstance(options.get("content"), str):
            return await self._add_tag("style", None, options["content"], "",
                                       self._ADD_STYLE_CONTENT, [options["content"]])
        raise ValueError(
            "Provide an object with a `url`, `path` or `content` property")

    async def injectFile(self, filePath: str) -> Any:
        """[Deprecated] pyppeteer's `injectFile`: evaluates the file's text."""
        logging.getLogger("pyppeteer.frame_manager").warning(
            "`injectFile` method is deprecated. Use `addScriptTag` method instead.")
        with open(filePath, encoding="utf-8") as f:
            contents = f.read()
        contents += "/* # sourceURL= %s */" % filePath.replace("\n", "")
        return await self.evaluate(contents)

    # ── acting through a selector ───────────────────────────────────────────
    async def click(self, selector: str, options: dict = None, **kwargs: Any) -> None:
        element = await self._element(selector)
        await element.click(options, **kwargs)

    async def focus(self, selector: str) -> None:
        await (await self._element(selector)).focus()

    async def hover(self, selector: str) -> None:
        await (await self._element(selector)).hover()

    async def tap(self, selector: str) -> None:
        await (await self._element(selector)).tap()

    async def type(self, selector: str, text: str, options: dict = None, **kwargs: Any) -> None:
        # pyppeteer's `Frame.type` has its own sentence; click, hover and tap
        # say "No node found for selector" (`_element`).
        element = await self.querySelector(selector)
        if element is None:
            raise errors.PageError("Cannot find %s on this page" % selector)
        await element.type(text, options, **kwargs)

    async def select(self, selector: str, *values: str) -> List[str]:
        """Chooses the options with these values and returns the values now
        selected, as pyppeteer's `select`: every value must be a string, an
        unknown value is ignored, the first match only unless the select is
        `multiple`, and nothing matching leaves nothing selected. No check
        that the select is visible or enabled: a hidden native select behind
        a styled widget is the ordinary case.

        ⛔ ONE DEPARTURE: the engine selects through the dropdown's own path,
        so `input` and `change` are trusted and fire when the selection
        changed. pyppeteer dispatches both from the page, untrusted, every
        time - the signal [B175] removed."""
        for value in values:
            if not isinstance(value, str):
                raise TypeError("Values must be string. Found %s of type %s"
                                % (value, type(value)))
        element = await self.querySelector(selector)
        if element is None:
            raise errors.ElementHandleError(
                'Error: failed to find element matching selector "%s"' % selector)
        indices = await element._read(
            "(el, values) => { if (el.nodeName.toLowerCase() !== 'select') return null;"
            " const out = []; const options = Array.from(el.options);"
            " for (let i = 0; i < options.length; i++) {"
            "  if (values.includes(options[i].value)) {"
            "   out.push(i); if (!el.multiple) break; } }"
            " return out; }", list(values))
        if indices is None:
            raise errors.ElementHandleError(
                "Evaluation failed: Error: Element is not a <select> element.")
        await _bridge.run(lambda: self._engine.send(
            "Page.selectOptions", {"frameId": self._id, "objectId": element._oid,
                                   "indices": indices}))
        return await element._read(
            "(el) => Array.from(el.options).filter(o => o.selected).map(o => o.value)")

    # ── waiting ─────────────────────────────────────────────────────────────────────
    #: pyppeteer's selector predicate inside its polling page function
    #: (frame_manager.py, `_waitForSelectorOrXPath` and
    #: `waitForPredicatePageFunction`), as one function the UTILITY world
    #: runs: polling on animation frames when visibility is asked, on DOM
    #: mutations otherwise, and resolving undefined when its own timer runs
    #: out. In the utility world the page sees no MutationObserver and no
    #: requestAnimationFrame of its own being called.
    _WAIT_FOR_SELECTOR = """async (selectorOrXPath, isXPath, waitForVisible, waitForHidden, polling, timeout) => {
  const predicate = () => {
    const node = isXPath
        ? document.evaluate(selectorOrXPath, document, null, XPathResult.FIRST_ORDERED_NODE_TYPE, null).singleNodeValue
        : document.querySelector(selectorOrXPath);
    if (!node)
      return waitForHidden;
    if (!waitForVisible && !waitForHidden)
      return node;
    const element = node.nodeType === Node.TEXT_NODE ? node.parentElement : node;
    const style = window.getComputedStyle(element);
    const rect = element.getBoundingClientRect();
    const isVisible = style && style.visibility !== 'hidden' &&
        !!(rect.top || rect.bottom || rect.width || rect.height);
    const success = (waitForVisible === isVisible || waitForHidden === !isVisible);
    return success ? node : null;
  };
  let timedOut = false;
  if (timeout)
    setTimeout(() => timedOut = true, timeout);
  const first = predicate();
  if (first)
    return first;
  return await new Promise(fulfill => {
    if (polling === 'raf') {
      const onRaf = () => {
        if (timedOut)
          return fulfill();
        const success = predicate();
        if (success)
          return fulfill(success);
        requestAnimationFrame(onRaf);
      };
      requestAnimationFrame(onRaf);
      return;
    }
    const observer = new MutationObserver(() => {
      if (timedOut) {
        observer.disconnect();
        return fulfill();
      }
      const success = predicate();
      if (success) {
        observer.disconnect();
        fulfill(success);
      }
    });
    observer.observe(document, {childList: true, subtree: true, attributes: true});
    if (timeout)
      setTimeout(() => { observer.disconnect(); fulfill(); }, timeout);
  });
}"""

    # ⛔ NOT `async def`, AS IN PYPPETEER: the wait starts when it is CALLED,
    # so `w = frame.waitForSelector(...)` sees an element that comes and goes
    # before `await w`. Until 0.4.0 nothing ran until the await.
    #
    # ⛔ AND ON THE BROWSER'S LOOP, as pyppeteer's `WaitTask` creates its task
    # on its connection's loop: a call made with no loop running (the
    # `loop.run_until_complete(page.waitForSelector(...))` of a synchronous
    # caller) belongs to the loop the browser was launched on, not to a new
    # one `asyncio` would make up.
    def waitForSelector(self, selector: str, options: dict = None, **kwargs: Any) -> Awaitable:
        return self._page._loop.create_task(
            self._wait_for_element("css", selector, _bridge.merge(options, kwargs)))

    def waitForXPath(self, xpath: str, options: dict = None, **kwargs: Any) -> Awaitable:
        return self._page._loop.create_task(
            self._wait_for_element("xpath", xpath, _bridge.merge(options, kwargs)))

    async def _wait_for_element(self, by: str, value: str, options: dict):
        """pyppeteer's `WaitTask` for a selector or an XPath: the element, or
        with `hidden` the element still there but hidden, or a handle to
        `true` when it is gone; again in the new document when the frame
        navigates; PageError when the frame is detached."""
        timeout = options.get("timeout", 30000)
        visible = bool(options.get("visible"))
        hidden = bool(options.get("hidden"))
        polling = "raf" if visible or hidden else "mutation"
        title = '%s "%s"%s' % ("XPath" if by == "xpath" else "selector", value,
                               " to be hidden" if hidden else "")
        deadline = Deadline(timeout / 1000.0 if timeout else None)
        engine = self._engine

        def run():
            while True:
                if engine.lifecycle.frame(self._id) is None:
                    raise errors.PageError("waitForFunction failed: frame got detached.")
                left = deadline.left()
                if left is not None and left <= 0:
                    return None
                try:
                    ctx = engine.injected.context_id(self._id)
                    remote = engine.injected.call_raw(
                        ctx, self._WAIT_FOR_SELECTOR,
                        [{"value": value}, {"value": by == "xpath"},
                         {"value": visible}, {"value": hidden},
                         {"value": polling},
                         {"value": 0 if left is None else max(1, int(left * 1000))}],
                        by_value=False, timeout=None)
                    if remote and remote.get("type") != "undefined":
                        # pyppeteer's WaitTask asks the page once more (`s => !s`) before it resolves: the
                        # script that added the node has answered its own caller by then
                        engine.injected.call_raw(
                            ctx, "s => !s", [{"objectId": remote["objectId"]} if remote.get("objectId")
                                             else {"value": remote.get("value")}])
                    return remote
                except ContextDestroyed:
                    continue  # the document went: ask the next one
        remote = await _bridge.run(run)
        if not remote or remote.get("type") == "undefined":
            raise errors.TimeoutError(
                "Waiting for %s failed: timeout %sms exceeds." % (title, timeout))
        if remote.get("subtype") == "node" and remote.get("objectId"):
            return ElementHandle(self, remote["objectId"])
        return JSHandle(self, remote.get("objectId") or "", remote)

    def waitForFunction(self, pageFunction: str, options: dict = None,
                        *args: Any, **kwargs: Any) -> Awaitable:
        # Started at the call, as pyppeteer's `WaitTask` is: a program may
        # await something the predicate feeds before it awaits this.
        return self._page._loop.create_task(self._wait_for_predicate(
            pageFunction, _bridge.merge(options, kwargs), args))

    #: What `polling='mutation'` waits on: armed in the UTILITY world, so
    #: the page sees no MutationObserver of its own being used. It answers to
    #: the next mutation, or to `disconnect`.
    _WATCH_MUTATIONS = """() => {
  let fulfill;
  const mutated = new Promise(resolve => fulfill = resolve);
  const observer = new MutationObserver(() => { observer.disconnect(); fulfill(); });
  observer.observe(document, {childList: true, subtree: true, attributes: true, characterData: true});
  return {mutated, disconnect: () => { observer.disconnect(); fulfill(); }};
}"""

    def _watch_mutations(self) -> tuple:
        """Write the observer now, in the frame's line of the page's writer:
        what is written after it runs after it is armed. The future takes its
        handle; the list, the context it was written to."""
        inj = self._engine.injected
        context: list = []

        def ready() -> bool:
            try:
                inj.context_id(self._id, timeout=0)
            except TimeoutError:
                return False
            except Exception:
                pass  # `write` meets it again and the call gets it
            return True

        def write(on_done):
            context.append(inj.context_id(self._id))
            inj.call_raw_async(context[0], self._WATCH_MUTATIONS, [], on_done=on_done, timeout=self._page._timeout_s)

        return self._page._writer.send(self._id, "Protocol Error (Runtime.callFunctionOn)", ready, write), context

    async def _next_mutation(self, context: str, handle: str, deadline: Deadline) -> None:
        """Until the watched document mutates or goes, or the time is up. No
        thread waits: the browser's answer wakes the loop."""
        loop = asyncio.get_running_loop()
        answered = loop.create_future()

        def on_done(_remote) -> None:  # on the reader thread
            if not loop.is_closed():
                loop.call_soon_threadsafe(lambda: answered.done() or answered.set_result(None))

        self._engine.injected.call_raw_async(context, "watch => watch.mutated", [{"objectId": handle}],
                                             on_done=on_done)
        while not answered.done() and not deadline.passed():
            await asyncio.wait([answered], timeout=deadline.left())

    def _drop_watch(self, watch: tuple) -> None:
        """Disconnect an observer and release its handle, when it is there.
        Written, not waited for, so a cancelled wait does it too."""
        armed, context = watch
        inj = self._engine.injected

        def drop(done) -> None:
            if done.cancelled() or done.exception() is not None:
                return
            handle = done.result()["objectId"]
            try:
                inj.call_raw_async(context[0], "watch => watch.disconnect()", [{"objectId": handle}])
            except Exception:
                pass  # the pipe has closed: the observer went with the browser
            inj.release(context[0], handle)

        if armed.done():
            drop(armed)
        else:
            armed.add_done_callback(drop)

    async def _wait_for_predicate(self, pageFunction: str, options: dict,
                                  args: tuple) -> JSHandle:
        polling = options.get("polling", "raf")
        # pyppeteer's `WaitTask` refuses these before anything is sent.
        if isinstance(polling, str):
            if polling not in ("raf", "mutation"):
                raise ValueError("Unknown polling: %s" % polling)
        elif isinstance(polling, (int, float)):
            if polling <= 0:
                raise ValueError(
                    "Cannot poll with non-positive interval: %s" % polling)
        else:
            raise ValueError("Unknown polling option: %s" % polling)
        interval = (float(polling) / 1000.0 if isinstance(polling, (int, float))
                    else 0.05)
        deadline = Deadline(_bridge.ms(options))

        lost = False  # the last turn found the document gone

        async def poll() -> Optional[JSHandle]:
            nonlocal lost
            lost = False
            # ⛔ A NAVIGATION DOES NOT END THE WAIT: pyppeteer's WaitTask runs
            # again in the new document. The predicate is sent once per turn,
            # and a world that went under it means the next turn asks the new
            # document ([B285]). A frame that is gone ends it, in pyppeteer's
            # words (`WaitTask` on `_detach`).
            if self._engine.lifecycle.frame(self._id) is None:
                raise errors.PageError("waitForFunction failed: frame got detached.")
            try:
                remote = await self._evaluation(pageFunction, args, by_value=False, force_expr=False)
            except ContextDestroyed:
                lost = True
                return None
            # ⛔ TRUTHY AS JAVASCRIPT JUDGES IT: invisible-core's `js_truthy`,
            # the same judgement `wait_for_function` makes ([B323]). Judged on
            # the value converted to Python, NaN came back as a float Python
            # calls true and ended the wait, and `document.all`, the one falsy
            # object, did too.
            if js_truthy(remote):
                return await self._handle(remote)
            return None

        while True:
            # ⛔ THE OBSERVER IS WRITTEN FIRST AND NOT WAITED FOR. Armed before
            # the predicate runs, it sees a mutation that lands between the
            # answer and the wait; and the predicate still leaves at the call,
            # ahead of whatever the program sends next, as in pyppeteer.
            watch = self._watch_mutations() if polling == "mutation" else None
            mutation = False
            try:
                # ⛔ A PREDICATE THAT THROWS ENDS THE WAIT WITH ITS ERROR, as
                # pyppeteer's `WaitTask` rejects with it. Until 0.3.7 the error
                # was swallowed and the wait polled on to its timeout, which
                # then reported a timeout for a ReferenceError.
                handle = await _bridge.translated(poll())
                if handle is not None:
                    return handle
                if watch is not None and not lost:
                    try:
                        remote = await asyncio.shield(watch[0])
                    except (ContextDestroyed, FrameDetached, TimeoutError):
                        pass  # the next turn says what became of the frame
                    except Exception as e:
                        raise _bridge.translate(e) from None
                    else:
                        mutation = True
                        await _bridge.translated(self._next_mutation(watch[1][0], remote["objectId"], deadline))
            finally:
                if watch is not None:
                    self._drop_watch(watch)
            if deadline.passed():
                raise errors.TimeoutError(
                    "Waiting for function failed: timeout %sms exceeds."
                    % int(options.get("timeout", 30000)))
            if mutation:
                continue
            # the whole interval, counted here and not by a timer in the page: an event loop may wake a sleeper up to one
            # tick of its clock early (15.6 ms on Windows), and pyppeteer's page timer does not fire early
            due = time.perf_counter() + interval
            while (left := due - time.perf_counter()) > 0:
                await asyncio.sleep(left)

    async def waitFor(self, selectorOrFunctionOrTimeout: Union[str, int, float],
                      options: dict = None, *args: Any, **kwargs: Any):
        options = _bridge.merge(options, kwargs)
        target = selectorOrFunctionOrTimeout
        if isinstance(target, (int, float)):
            await _sleep_at_least(float(target) / 1000.0)
            return None
        if not isinstance(target, str):
            raise TypeError("Unsupported target type: " + str(type(target)))
        if _bridge.is_jsfunc(target):
            return await self.waitForFunction(target, options, *args)
        if target.startswith("//"):
            return await self.waitForXPath(target, options)
        return await self.waitForSelector(target, options)


def _refuse_key_text(*options: Optional[dict]) -> None:
    """pyppeteer's `text` option sends one key and inserts another text. A
    keyboard cannot do that, so it is refused and nothing is sent."""
    if any((o or {}).get("text") is not None for o in options):
        raise errors.PyppeteerError(
            "the text option of a key is not supported by this browser")


class Keyboard:
    """The engine's keyboard: the session's typing rhythm, real key codes."""

    def __init__(self, page: "Page") -> None:
        self._page = page

    @property
    def _kb(self):
        return self._page._engine.actions.keyboard

    @staticmethod
    def _on_key(call, key: str, **kwargs: Any) -> None:
        """A keyboard call naming `key`, with pyppeteer's error for a key
        that is not on the layout: PyppeteerError "Unknown key: X", the base
        class (`input.py`). Until 0.6.0 the core's ValueError came through."""
        try:
            call(key, **kwargs)
        except UnknownKey:
            raise errors.PyppeteerError("Unknown key: %s" % key) from None

    async def down(self, key: str, options: dict = None, **kwargs: Any) -> None:
        _refuse_key_text(options, kwargs)
        await _bridge.run(self._on_key, self._kb.down, key)

    async def up(self, key: str) -> None:
        await _bridge.run(self._on_key, self._kb.up, key)

    async def sendCharacter(self, char: str) -> None:
        await _bridge.run(self._kb.insert_text, char)

    async def type(self, text: str, options: Dict = None, **kwargs: Any) -> None:
        """Types text. Without ``delay`` the gaps between keys are the
        session's typing rhythm; with it, that many milliseconds each. A
        character the layout has no key for is inserted, never refused, as
        pyppeteer's `sendCharacter` does for it: the core's `_type` is the
        one place that decides how. Until 0.6.0 the `delay` path refused it."""
        options = _bridge.merge(options, kwargs)
        delay = options.get("delay")
        await _bridge.run(self._page._engine.actions._type, text,
                          float(delay) if delay else None)

    async def press(self, key: str, options: Dict = None, **kwargs: Any) -> None:
        options = _bridge.merge(options, kwargs)
        _refuse_key_text(options)
        await _bridge.run(self._on_key, self._kb.press, key,
                          dwell_ms=options.get("delay"))


class Mouse:
    """The engine's pointer. A move travels along a path drawn from the
    session seed, whatever ``steps`` says: a straight line in N equal steps is
    exactly the movement a page can recognise as not made by a hand."""

    def __init__(self, page: "Page") -> None:
        self._page = page

    @property
    def _actions(self):
        return self._page._engine.actions

    async def move(self, x: float, y: float, options: dict = None, **kwargs: Any) -> None:
        await self._page._slow()
        await _bridge.run(self._actions.glide_to, float(x), float(y))

    async def click(self, x: float, y: float, options: dict = None, **kwargs: Any) -> None:
        options = _bridge.merge(options, kwargs)
        await self._page._slow()

        def run():
            a = self._actions
            with a.hand.kept():
                a.glide_to(float(x), float(y))
                a._click_at_point((float(x), float(y)),
                                  button=_bridge.button(options.get("button")),
                                  clicks=int(options.get("clickCount") or 1),
                                  delay_ms=options.get("delay"))
        await _bridge.run(run)

    async def down(self, options: dict = None, **kwargs: Any) -> None:
        options = _bridge.merge(options, kwargs)
        await _bridge.run(self._actions.mouse_down,
                          button=_bridge.button(options.get("button")),
                          clicks=int(options.get("clickCount") or 1))

    async def up(self, options: dict = None, **kwargs: Any) -> None:
        options = _bridge.merge(options, kwargs)
        await _bridge.run(self._actions.mouse_up,
                          button=_bridge.button(options.get("button")),
                          clicks=int(options.get("clickCount") or 1))


class Touchscreen:
    def __init__(self, page: "Page") -> None:
        self._page = page

    async def tap(self, x: float, y: float) -> None:
        # the session declares a machine without a touch screen
        raise errors.PyppeteerError("tap is not supported by this browser")


class Dialog:
    """A JavaScript dialog, answered with the engine's `Page.handleDialog`."""

    Type = {"alert": "alert", "beforeunload": "beforeunload",
            "confirm": "confirm", "prompt": "prompt"}

    def __init__(self, page: "Page", params: dict) -> None:
        self._page = page
        self._id = params["dialogId"]
        self._type = params.get("type") or "alert"
        self._message = params.get("message") or ""
        self._default = params.get("defaultValue") or ""
        self._handled = False

    @property
    def type(self) -> str:
        return self._type

    @property
    def message(self) -> str:
        return self._message

    @property
    def defaultValue(self) -> str:
        return self._default

    async def _answer(self, accept: bool, text: Optional[str]) -> None:
        if self._handled:
            raise errors.PyppeteerError("Cannot dismiss dialog which is already handled!")
        self._handled = True
        params = {"dialogId": self._id, "accept": accept}
        if accept and text:
            params["promptText"] = text
        await _bridge.run(self._page._engine.send, "Page.handleDialog", params)

    async def accept(self, promptText: str = "") -> None:
        await self._answer(True, promptText)

    async def dismiss(self) -> None:
        await self._answer(False, None)


class ConsoleMessage:
    def __init__(self, type: str, text: str, args: List[JSHandle] = None) -> None:
        self._type = type
        self._text = text
        self._args = list(args or [])

    @property
    def type(self) -> str:
        return self._type

    @property
    def text(self) -> str:
        return self._text

    @property
    def args(self) -> List[JSHandle]:
        return self._args


logger = logging.getLogger(__name__)
_NOT_INTERCEPTING = "Request interception is not enabled."
_HANDLED = "Request is already handled."
#: pyppeteer's error codes, which are the names the engine's own table takes.
_ERROR_CODES = frozenset((
    "aborted", "accessdenied", "addressunreachable", "blockedbyclient",
    "blockedbyresponse", "connectionaborted", "connectionclosed",
    "connectionfailed", "connectionrefused", "connectionreset",
    "internetdisconnected", "namenotresolved", "timedout", "failed"))


def _base64(data: Union[str, bytes]) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return base64.b64encode(data).decode("ascii")


class Request:
    def __init__(self, page: "Page", params: dict) -> None:
        self._page = page
        self._id = params.get("requestId")
        # Without the fragment, which is never sent: as in pyppeteer.
        self._url = (params.get("url") or "").split("#", 1)[0]
        self._method = params.get("method") or "GET"
        self._headers = {h["name"].lower(): h["value"]
                         for h in (params.get("headers") or [])}
        self._navigation_id = params.get("navigationId")
        self._frame_id = params.get("frameId")
        self._cause = params.get("cause") or ""
        self._response: Optional[Response] = None
        self._failure: Optional[str] = None
        self._finished = False
        self._post_data = params.get("postData")
        #: whether the page was intercepting when the request left, which is
        #: what pyppeteer's three answers are gated on, and whether the engine
        #: holds this one: it holds no redirect.
        self._allow_interception = page._intercepting
        self._held = bool(params.get("isIntercepted"))
        self._handled = False
        self._redirect_chain: List["Request"] = []

    @property
    def url(self) -> str:
        return self._url

    @property
    def method(self) -> str:
        return self._method

    @property
    def headers(self) -> Dict:
        return dict(self._headers)

    @property
    def postData(self) -> Optional[str]:
        if self._post_data is None:
            return None
        return base64.b64decode(self._post_data).decode("utf-8", "replace")

    @property
    def resourceType(self) -> str:
        cause = self._cause.upper()
        for key, name in (("DOCUMENT", "document"), ("SCRIPT", "script"),
                          ("STYLESHEET", "stylesheet"), ("IMAGE", "image"),
                          ("FONT", "font"), ("XMLHTTPREQUEST", "xhr"),
                          ("FETCH", "fetch"), ("MEDIA", "media"),
                          ("WEBSOCKET", "websocket")):
            if key in cause:
                return name
        return "other"

    @property
    def response(self) -> Optional["Response"]:
        return self._response

    @property
    def frame(self) -> Optional[Frame]:
        return self._page._frame(self._frame_id) if self._frame_id else None

    def isNavigationRequest(self) -> bool:
        return bool(self._navigation_id)

    @property
    def redirectChain(self) -> List["Request"]:
        return list(self._redirect_chain)

    def failure(self) -> Optional[Dict]:
        return {"errorText": self._failure} if self._failure else None

    def _take(self) -> None:
        """pyppeteer's two refusals, and the request is answered from here on."""
        if not self._allow_interception:
            raise errors.NetworkError(_NOT_INTERCEPTING)
        if self._handled:
            raise errors.NetworkError(_HANDLED)
        self._handled = True

    async def _answer(self, method: str, params: dict) -> None:
        params["requestId"] = self._id
        try:
            await asyncio.to_thread(self._page._engine.send, method, params)
        except Exception as e:
            # As pyppeteer (`debugError`): the page closed, or turning the
            # interception off released the request first.
            logger.debug("%s: %s", method, e)

    def _refuse_redirect(self, what: str) -> None:
        # ⛔ REFUSED, NOT IGNORED. A handler that aborts is often a guard, and
        # a redirect has already left when the client hears of it: Firefox
        # does not hold it.
        if not self._held:
            raise errors.NetworkError(
                "%s: Firefox does not hold a redirected request, which has "
                "already left" % what)

    async def continue_(self, overrides: Dict = None) -> None:
        if self._url.startswith("data:"):
            return
        self._take()
        overrides = overrides or {}
        if not self._held:
            if overrides:
                self._refuse_redirect("continue_ with overrides")
            return
        params: Dict[str, Any] = {}
        for name in ("url", "method"):
            if overrides.get(name) is not None:
                params[name] = overrides[name]
        if overrides.get("postData") is not None:
            params["postData"] = _base64(overrides["postData"])
        if overrides.get("headers") is not None:
            params["headers"] = [{"name": str(k), "value": str(v)}
                                 for k, v in overrides["headers"].items()]
        await self._answer("Network.resumeInterceptedRequest", params)

    async def respond(self, response: Dict) -> None:
        if self._url.startswith("data:"):
            return
        self._take()
        self._refuse_redirect("respond")
        body = response.get("body")
        if isinstance(body, str):
            body = body.encode("utf-8")
        headers = {str(k).lower(): str(v)
                   for k, v in (response.get("headers") or {}).items()}
        if response.get("contentType"):
            headers["content-type"] = response["contentType"]
        if body and "content-length" not in headers:
            headers["content-length"] = str(len(body))
        status = response.get("status", 200)
        try:
            status_text = http.HTTPStatus(status).phrase
        except ValueError:
            status_text = ""
        await self._answer("Network.fulfillInterceptedRequest", {
            "status": status, "statusText": status_text,
            "headers": [{"name": k, "value": v} for k, v in headers.items()],
            "base64body": _base64(body or b"")})

    async def abort(self, errorCode: str = "failed") -> None:
        if errorCode not in _ERROR_CODES:
            raise errors.NetworkError("Unknown error code: %s" % errorCode)
        if self._url.startswith("data:"):
            return
        self._take()
        self._refuse_redirect("abort")
        await self._answer("Network.abortInterceptedRequest",
                           {"errorCode": errorCode})


class SecurityDetails:
    """What `Response.securityDetails` holds for a response over TLS."""

    def __init__(self, subjectName: str, issuer: str, validFrom: int,
                 validTo: int, protocol: str) -> None:
        self._subjectName = subjectName
        self._issuer = issuer
        self._validFrom = validFrom
        self._validTo = validTo
        self._protocol = protocol

    @property
    def subjectName(self) -> str:
        return self._subjectName

    @property
    def issuer(self) -> str:
        return self._issuer

    @property
    def validFrom(self) -> int:
        return self._validFrom

    @property
    def validTo(self) -> int:
        return self._validTo

    @property
    def protocol(self) -> str:
        return self._protocol


class Response:
    def __init__(self, request: Request, params: dict) -> None:
        self._request = request
        self._status = int(params.get("status") or 0)
        self._status_text = params.get("statusText") or ""
        self._headers = {h["name"].lower(): h["value"]
                         for h in (params.get("headers") or [])}
        self._from_cache = bool(params.get("fromCache"))
        self._from_sw = bool(params.get("fromServiceWorker"))
        tls = params.get("securityDetails")
        self._security_details = SecurityDetails(
            tls["subjectName"], tls["issuer"], tls["validFrom"],
            tls["validTo"], tls["protocol"]) if tls else {}

    @property
    def url(self) -> str:
        return self._request.url

    @property
    def ok(self) -> bool:
        return self._status == 0 or 200 <= self._status <= 299

    @property
    def status(self) -> int:
        return self._status

    @property
    def headers(self) -> Dict:
        return dict(self._headers)

    @property
    def securityDetails(self) -> Union[Dict, SecurityDetails]:
        """pyppeteer's: an empty dict for a response that came without TLS."""
        return self._security_details

    @property
    def request(self) -> Request:
        return self._request

    @property
    def fromCache(self) -> bool:
        return self._from_cache

    @property
    def fromServiceWorker(self) -> bool:
        return self._from_sw

    async def buffer(self) -> bytes:
        """The body, from the engine (`Network.getResponseBody`), once the
        response has finished arriving."""
        page = self._request._page
        if 300 <= self._status < 400:
            raise errors.NetworkError(
                "Response body is unavailable for redirect response")

        def run():
            deadline = time.monotonic() + 10.0
            while not self._request._finished and time.monotonic() < deadline:
                time.sleep(0.02)
            answer = page._engine.send("Network.getResponseBody",
                                       {"requestId": self._request._id}) or {}
            if answer.get("evicted"):
                raise errors.NetworkError(
                    "Response body is unavailable: the engine evicted it")
            return base64.b64decode(answer.get("base64body") or "")
        return await _bridge.run(run)

    async def text(self) -> str:
        return (await self.buffer()).decode("utf-8", errors="replace")

    async def json(self) -> dict:
        return json.loads(await self.text())


_NO_WORKERS = "workers are not supported by this browser yet"
#: events nothing would ever emit, and what a listener on them is told
_REFUSED_EVENTS = {"workercreated": _NO_WORKERS, "workerdestroyed": _NO_WORKERS,
                   "metrics": "metrics is not supported by this browser"}
#: the page's events the engine tells only to a client that said it listens to
#: them, and their names in its protocol: the requests it observes, and the
#: console and the errors of a document, for which it makes a new document no
#: agent unless somebody said so before its first script
_ENGINE_EVENTS = {"request": "request", "response": "response",
                  "requestfinished": "requestFinished", "requestfailed": "requestFailed",
                  "console": "console", "pageerror": "pageError"}


class Page(EventEmitter):
    """A tab. Same methods and events as pyppeteer's Page."""

    Events = type("Events", (), {
        "Close": "close", "Console": "console", "Dialog": "dialog",
        "DOMContentLoaded": "domcontentloaded", "Error": "error",
        "PageError": "pageerror", "Request": "request", "Response": "response",
        "RequestFailed": "requestfailed", "RequestFinished": "requestfinished",
        "FrameAttached": "frameattached", "FrameDetached": "framedetached",
        "FrameNavigated": "framenavigated", "Load": "load", "Popup": "popup"})

    #: whether this page holds its requests (`setRequestInterception`)
    _intercepting = False

    def __init__(self, browser, context, engine_page, loop) -> None:
        super().__init__(loop)
        self._browser = browser
        self._context = context
        self._engine = engine_page
        self._frames: Dict[str, Frame] = {}
        self._closed = False
        self._gone = threading.Event()  # the engine detached the tab
        self._timeout_s = 30.0
        #: the one thread that writes `evaluate` and its kin, in the order they were called (`_inorder`)
        self._writer = Writer()
        self._navigation_timeout_s = 30.0
        self._action_timeout = 30.0
        self._viewport: Optional[dict] = None
        self._requests: Dict[str, Request] = {}
        self._redirected: Dict[str, Request] = {}
        self._intercepting = False
        #: `setBypassCSP`: the page's policy stays on, the client's own
        #: additions pass it (`Frame._add_past_policy`)
        self._bypass_csp = False
        self._navigations: Dict[str, Request] = {}
        self.keyboard = Keyboard(self)
        self.mouse = Mouse(self)
        self.touchscreen = Touchscreen(self)
        engine_page.on_event(self._on_event)
        # ⛔ THE FRAME TREE IS THE LIFECYCLE'S. It says when a frame is born
        # and when it is gone, including the children of a document that is
        # replaced, which the engine does not report after a back-forward cache
        # restore or a move to another process. Until 0.3.5 this page kept a
        # set of its own frames "of documents it had left" for the first case,
        # and announced the main frame again at every cross-process navigation.
        engine_page.lifecycle.announce = self._on_lifecycle

    # ── plumbing ────────────────────────────────────────────────────────────
    def _frame(self, frame_id: str) -> Frame:
        frame = self._frames.get(frame_id)
        if frame is None:
            frame = self._frames[frame_id] = Frame(self, frame_id)
        return frame

    async def _slow(self) -> None:
        slow_mo = getattr(self._browser, "_slow_mo", 0)
        if slow_mo:
            await asyncio.sleep(slow_mo / 1000.0)

    async def _viewport_now(self) -> dict:
        return await _bridge.run(lambda: self._engine.injected.evaluate(
            self._engine.main_frame_id,
            "({width: window.innerWidth, height: window.innerHeight})"))

    def _on_event(self, method: str, params: dict) -> None:
        """On the pipe's reader thread: record, and hand events to the loop.

        ⛔ NOTHING BLOCKING HERE. A `send` from this thread waits for a reply
        only this thread can deliver; answers go out with `post`."""
        main = self._engine.main_frame_id
        if method == "Page.dialogOpened":
            dialog = Dialog(self, params)
            if self.listener_count("dialog"):
                self.emit_threadsafe("dialog", dialog)
            else:
                # ⛔ A DIALOG NOBODY LISTENS FOR IS DISMISSED, which is
                # Playwright's rule and not Puppeteer's: there the page stays
                # frozen inside `alert()` until the script times out. No
                # program depends on the freeze, and every one is hurt by it.
                self._engine.conn.post(
                    "Page.handleDialog",
                    {"dialogId": params["dialogId"],
                     "accept": params.get("type") == "beforeunload"},
                    session=self._engine.session)
        elif method == "Page.eventFired" and params.get("frameId") == main:
            name = {"load": "load",
                    "DOMContentLoaded": "domcontentloaded"}.get(params.get("name"))
            if name:
                self.emit_threadsafe(name)
        elif method == "Page.navigationCommitted":
            self.emit_threadsafe("framenavigated", self._frame(params["frameId"]))
            if params.get("frameId") == main:
                self._browser._url_changed(self, params.get("url") or "")
        elif method == "Runtime.console":
            args = params.get("args") or []
            text = " ".join(str(_bridge.value_of(a)) if "objectId" not in a
                            else "JSHandle@" + (a.get("subtype") or a.get("type") or "object")
                            for a in args)
            frame_id = self._engine.injected.frame_of_context(
                params.get("executionContextId")) or main
            frame = self._frame(frame_id)
            # the objects live in the world that logged them
            world = params.get("executionContextId")
            handles = [JSHandle(frame, a.get("objectId") or "", a, context=world)
                       for a in args]
            self.emit_threadsafe("console", ConsoleMessage(
                params.get("type") or "log", text, handles))
        elif method == "Page.uncaughtError":
            self.emit_threadsafe("pageerror", errors.PageError(
                params.get("message") or ""))
        elif method == "Page.crashed":
            self.emit_threadsafe("error", errors.PageError("Page crashed!"))
        elif method.startswith("Network.") and self._engine.lifecycle.favicons.is_favicon(params.get("requestId")):
            # the browser's own favicon request: no event reaches the client, as in invisible_playwright.
            # Held by the interception, it goes on to the network: posted, because this is the reader thread.
            if method == "Network.requestWillBeSent" and params.get("isIntercepted"):
                self._engine.conn.post("Network.resumeInterceptedRequest",
                                       {"requestId": params.get("requestId")},
                                       session=self._engine.session)
        elif (method == "Network.requestWillBeSent" and params.get("method") == "OPTIONS"
              and not params.get("isIntercepted")):
            # A CORS preflight, which the browser makes for the page and no
            # client hears of; its response finds no request.
            pass
        elif method == "Network.requestWillBeSent":
            request = Request(self, params)
            before = params.get("redirectedFrom")
            previous = before and (self._redirected.pop(before, None)
                                   or self._requests.get(before))
            if previous is not None:
                # One list shared along the chain, as in pyppeteer.
                request._redirect_chain = previous._redirect_chain
                request._redirect_chain.append(previous)
            self._requests[request._id] = request
            if request._navigation_id:
                self._navigations[request._navigation_id] = request
                while len(self._navigations) > 200:
                    del self._navigations[next(iter(self._navigations))]
            self._announce(params, "request", request)
        elif method == "Network.responseReceived":
            request = self._requests.get(params.get("requestId"))
            if request is not None:
                request._response = Response(request, params)
                self._announce(params, "response", request._response)
        elif method == "Network.requestFinished":
            request = self._requests.pop(params.get("requestId"), None)
            if request is not None:
                request._finished = True
                if request._response is not None and 300 <= request._response.status < 400:
                    # Kept for the request the redirect goes on to.
                    self._redirected[request._id] = request
                    while len(self._redirected) > 200:
                        del self._redirected[next(iter(self._redirected))]
                self._announce(params, "requestfinished", request)
        elif method == "Network.requestFailed":
            request = self._requests.pop(params.get("requestId"), None)
            if request is not None:
                request._finished = True
                request._failure = params.get("errorCode") or "failed"
                self._announce(params, "requestfailed", request)

    def _announce(self, params: dict, event: str, value: Any) -> None:
        """Hands a network event to the program. A `late` one happened before
        it listened: what it says is recorded by the caller, and nobody hears
        of it."""
        if not params.get("late"):
            self.emit_threadsafe(event, value)

    def _on_lifecycle(self, what: str, frame_id: str,
                      url: Optional[str] = None) -> None:
        """The lifecycle's announcements: a frame born, a frame gone. Called on
        the reader thread under the lifecycle's lock, so each is handed to the
        loop as it comes."""
        if what == "frameAttached":
            # Never the main frame: the lifecycle announces an id it sees for
            # the first time, and this page is built after its main frame.
            self.emit_threadsafe("frameattached", self._frame(frame_id))
        elif what == "frameDetached":
            frame = self._frames.pop(frame_id, None)
            if frame is not None:
                self.emit_threadsafe("framedetached", frame)
        elif what == "sameDocument":
            # pyppeteer emits `framenavigated` for a same-document
            # navigation too (`_onFrameNavigatedWithinDocument`).
            self.emit_threadsafe("framenavigated", self._frame(frame_id))
            if frame_id == self._engine.main_frame_id and url is not None:
                self._browser._url_changed(self, url)

    def _challenged(self, before: set, error: str) -> Optional[str]:
        """The navigation of the main frame, started after `before`, that a
        server answered with a 401 and no body: Firefox ends it with
        NS_ERROR_NET_EMPTY_RESPONSE, pyppeteer answers it with the 401."""
        if "NS_ERROR_NET_EMPTY_RESPONSE" not in error:
            return None
        for navigation_id, request in reversed(list(self._navigations.items())):
            response = request._response
            if (navigation_id not in before and response is not None
                    and response.status == 401
                    and request._frame_id == self._engine.main_frame_id):
                return navigation_id
        return None

    def _navigation_response(self, navigation_id: Optional[str]) -> Optional[Response]:
        if not navigation_id:
            return None
        request = self._navigations.get(navigation_id)
        return request._response if request is not None else None

    # ── identity ────────────────────────────────────────────────────────────
    @property
    def browser(self):
        return self._browser

    @property
    def target(self):
        return self._browser._target_of(self)

    @property
    def mainFrame(self) -> Frame:
        return self._frame(self._engine.main_frame_id)

    @property
    def frames(self) -> List[Frame]:
        return [self._frame(fid) for fid in list(self._engine.lifecycle.frames)]

    @property
    def workers(self) -> list:
        raise errors.PyppeteerError(_NO_WORKERS)

    def on(self, event: str, f: Optional[Callable] = None):
        # A listener that would never hear anything is refused, not kept.
        if event in _REFUSED_EVENTS:
            raise errors.PyppeteerError(_REFUSED_EVENTS[event])
        return super().on(event, f)

    def once(self, event: str, f: Optional[Callable] = None):
        if event in _REFUSED_EVENTS:
            raise errors.PyppeteerError(_REFUSED_EVENTS[event])
        return super().once(event, f)

    def _listeners_changed(self, event: Optional[str]) -> None:
        # The engine tells these to a program that said it listens to them,
        # and nothing of them to one that did not.
        if event is None or event in _ENGINE_EVENTS:
            self._engine.lifecycle.listen("client", {
                name for heard, name in _ENGINE_EVENTS.items() if self.listener_count(heard)})

    @property
    def url(self) -> str:
        return self.mainFrame.url

    @property
    def viewport(self) -> Optional[Dict]:
        if self._viewport is not None:
            # The very dict the caller passed, as pyppeteer's `page.viewport`.
            return self._viewport
        if self._browser._no_default_viewport:
            return None
        vp = (self._context._engine.options or {}).get("viewport")
        return dict(vp) if vp else None

    def isClosed(self) -> bool:
        return self._closed

    def setDefaultNavigationTimeout(self, timeout: int) -> None:
        self._navigation_timeout_s = _bridge.ms({"timeout": timeout})

    def setDefaultTimeout(self, timeout: int) -> None:
        self._timeout_s = _bridge.ms({"timeout": timeout})
        self._action_timeout = self._timeout_s

    # ── delegated to the main frame ─────────────────────────────────────────
    async def querySelector(self, selector: str) -> Optional[ElementHandle]:
        return await self.mainFrame.querySelector(selector)

    async def querySelectorAll(self, selector: str) -> List[ElementHandle]:
        return await self.mainFrame.querySelectorAll(selector)

    async def querySelectorEval(self, selector: str, pageFunction: str, *args: Any) -> Any:
        return await self.mainFrame.querySelectorEval(selector, pageFunction, *args)

    async def querySelectorAllEval(self, selector: str, pageFunction: str, *args: Any) -> Any:
        return await self.mainFrame.querySelectorAllEval(selector, pageFunction, *args)

    async def xpath(self, expression: str) -> List[ElementHandle]:
        return await self.mainFrame.xpath(expression)

    J = querySelector
    Jeval = querySelectorEval
    JJ = querySelectorAll
    JJeval = querySelectorAllEval
    Jx = xpath

    async def evaluate(self, pageFunction: str, *args: Any, force_expr: bool = False) -> Any:
        return await self.mainFrame.evaluate(pageFunction, *args, force_expr=force_expr)

    async def evaluateHandle(self, pageFunction: str, *args: Any) -> JSHandle:
        return await self.mainFrame.evaluateHandle(pageFunction, *args)

    async def content(self) -> str:
        return await self.mainFrame.content()

    async def setContent(self, html: str) -> None:
        await self.mainFrame.setContent(html)

    async def title(self) -> str:
        return await self.mainFrame.title()

    async def plainText(self) -> str:
        """[Deprecated] The text of the page's body."""
        logging.getLogger("pyppeteer.page").warning("`Page.plainText` is deprecated.")
        return await self.evaluate("() => document.body.innerText")

    async def injectFile(self, filePath: str) -> Any:
        """[Deprecated] Use `addScriptTag`."""
        return await self.mainFrame.injectFile(filePath)

    async def addScriptTag(self, options: Dict = None, **kwargs: str) -> ElementHandle:
        return await self.mainFrame.addScriptTag(options, **kwargs)

    async def addStyleTag(self, options: Dict = None, **kwargs: str) -> ElementHandle:
        return await self.mainFrame.addStyleTag(options, **kwargs)

    async def click(self, selector: str, options: dict = None, **kwargs: Any) -> None:
        await self.mainFrame.click(selector, options, **kwargs)

    async def hover(self, selector: str) -> None:
        await self.mainFrame.hover(selector)

    async def focus(self, selector: str) -> None:
        await self.mainFrame.focus(selector)

    async def tap(self, selector: str) -> None:
        await self.mainFrame.tap(selector)

    async def select(self, selector: str, *values: str) -> List[str]:
        return await self.mainFrame.select(selector, *values)

    async def type(self, selector: str, text: str, options: dict = None, **kwargs: Any) -> None:
        await self.mainFrame.type(selector, text, options, **kwargs)

    def waitForSelector(self, selector: str, options: dict = None, **kwargs: Any) -> Awaitable:
        return self.mainFrame.waitForSelector(selector, options, **kwargs)

    def waitForXPath(self, xpath: str, options: dict = None, **kwargs: Any) -> Awaitable:
        return self.mainFrame.waitForXPath(xpath, options, **kwargs)

    def waitForFunction(self, pageFunction: str, options: dict = None,
                        *args: str, **kwargs: Any) -> Awaitable:
        return self.mainFrame.waitForFunction(pageFunction, options, *args, **kwargs)

    def waitFor(self, selectorOrFunctionOrTimeout, options: dict = None,
                *args: Any, **kwargs: Any) -> Awaitable:
        return self.mainFrame.waitFor(selectorOrFunctionOrTimeout, options,
                                      *args, **kwargs)

    # ── navigation ──────────────────────────────────────────────────────────
    async def goto(self, url: str, options: dict = None, **kwargs: Any) -> Optional[Response]:
        """Navigates and waits for ``waitUntil`` (default ``load``); answers
        with the main document's Response."""
        options = _bridge.merge(options, kwargs)
        state = _state(options)
        timeout = (_bridge.ms(options) if "timeout" in options
                   else self._navigation_timeout_s)
        engine = self._engine

        def run():
            # ⛔ `_FOLLOW`, and the answer is the response of the document the
            # wait ended on (`requests.get(mainFrame._navigationURL)`). Until
            # 0.6.0 a replacement before commit was PageError "interrupted",
            # the response was the first document's after the page replaced
            # itself, and the children were not waited for.
            fid = engine.main_frame_id
            deadline = Deadline(timeout)

            def first():
                return engine.lifecycle.goto(
                    url, frame_id=fid, until=state, timeout=timeout,
                    referer=options.get("referer"), **_FOLLOW).get("landed")
            before = set(self._navigations)
            mark = engine.lifecycle.mark(fid)
            try:
                return _through_stops(engine, fid, state, deadline, mark, first)
            except NavigationError as e:
                asked = self._challenged(before, str(e))
                if asked:
                    return asked
                raise errors.PageError("%s at %s" % (e, url)) from None
            except TimeoutError:
                raise errors.TimeoutError(
                    "Navigation Timeout Exceeded: %s ms exceeded."
                    % int(timeout * 1000)) from None
        return self._navigation_response(await _bridge.run(run))

    async def _history(self, command: str, options: dict) -> Optional[Response]:
        state = _state(options)
        timeout = (_bridge.ms(options) if "timeout" in options
                   else self._navigation_timeout_s)
        engine = self._engine

        def run():
            fid = engine.main_frame_id
            since = engine.lifecycle.mark(fid)
            result = engine.send(command, {"frameId": fid}
                                 if command != "Page.reload" else {}) or {}
            if command != "Page.reload" and not result.get("success"):
                return None
            # ⛔ pyppeteer's `NavigatorWatcher`: a same-document entry (a
            # hash, a pushState) completes it at once with no response, and a
            # timeout is an error. Until 0.3.7 the first waited the whole
            # timeout and every timeout, the second case too, answered None.
            try:
                return _through_stops(
                    engine, fid, state, Deadline(timeout), since,
                    lambda: engine.lifecycle.wait_for_new_navigation(
                        fid, since, state, timeout=timeout, **_FOLLOW))
            except TimeoutError:
                raise errors.TimeoutError(
                    "Navigation Timeout Exceeded: %s ms exceeded."
                    % int(timeout * 1000)) from None
        navigation = await _bridge.run(run)
        return self._navigation_response(navigation)

    async def reload(self, options: dict = None, **kwargs: Any) -> Optional[Response]:
        return await self._history("Page.reload", _bridge.merge(options, kwargs))

    async def goBack(self, options: dict = None, **kwargs: Any) -> Optional[Response]:
        return await self._history("Page.goBack", _bridge.merge(options, kwargs))

    async def goForward(self, options: dict = None, **kwargs: Any) -> Optional[Response]:
        return await self._history("Page.goForward", _bridge.merge(options, kwargs))

    async def waitForNavigation(self, options: dict = None, **kwargs: Any) -> Optional[Response]:
        """Waits for the NEXT navigation of the main frame, started after this
        call - the pattern is `asyncio.gather(page.waitForNavigation(),
        page.click(...))`, as in pyppeteer."""
        options = _bridge.merge(options, kwargs)
        state = _state(options)
        timeout = (_bridge.ms(options) if "timeout" in options
                   else self._navigation_timeout_s)
        engine = self._engine
        fid = engine.main_frame_id
        # A same-document navigation completes the wait too, with no
        # response: pyppeteer's `NavigatorWatcher`.
        since = engine.lifecycle.mark(fid)

        def run():
            try:
                return _through_stops(
                    engine, fid, state, Deadline(timeout), since,
                    lambda: engine.lifecycle.wait_for_new_navigation(
                        fid, since, state, timeout=timeout, **_FOLLOW))
            except TimeoutError:
                raise errors.TimeoutError(
                    "Navigation Timeout Exceeded: %s ms exceeded."
                    % int(timeout * 1000)) from None
        return self._navigation_response(await _bridge.run(run))

    async def _wait_for_event(self, event: str, predicate, options: dict):
        loop = asyncio.get_running_loop()
        future = loop.create_future()

        def listener(obj):
            try:
                if predicate(obj) and not future.done():
                    future.set_result(obj)
            except Exception as e:
                if not future.done():
                    future.set_exception(e)
        self.on(event, listener)
        try:
            return await asyncio.wait_for(future, _bridge.ms(options))
        except asyncio.TimeoutError:
            raise errors.TimeoutError("Timeout exceeded while waiting for event") from None
        finally:
            self.remove_listener(event, listener)

    async def waitForRequest(self, urlOrPredicate, options: dict = None, **kwargs: Any) -> Request:
        options = _bridge.merge(options, kwargs)
        match = ((lambda r: r.url == urlOrPredicate) if isinstance(urlOrPredicate, str)
                 else urlOrPredicate)
        return await self._wait_for_event("request", match, options)

    async def waitForResponse(self, urlOrPredicate, options: dict = None, **kwargs: Any) -> Response:
        options = _bridge.merge(options, kwargs)
        match = ((lambda r: r.url == urlOrPredicate) if isinstance(urlOrPredicate, str)
                 else urlOrPredicate)
        return await self._wait_for_event("response", match, options)

    # ── cookies ─────────────────────────────────────────────────────────────
    async def cookies(self, *urls: str) -> List[Dict[str, Union[str, int, bool]]]:
        """The cookies that would be sent to these URLs (the page's URL when
        none is given), as Chrome's `Network.getCookies` answers pyppeteer:
        by domain, path and `secure` (`_sent_to`)."""
        urls = urls or (self.url,)
        all_cookies = await _bridge.run(self._context._engine.cookies)
        out = []
        for c in all_cookies:
            if any(_sent_to(c, url) for url in urls):
                item = dict(c)
                item.setdefault("size", len(c.get("name", "")) + len(c.get("value", "")))
                # The engine says "None" for a cookie that declared nothing;
                # Chrome's object has no `sameSite` then (measured on
                # pyppeteer's Chromium). Until 0.6.0 every cookie carried it.
                if item.get("sameSite") == "None":
                    del item["sameSite"]
                out.append(item)
        return out

    async def setCookie(self, *cookies: dict) -> None:
        """pyppeteer's `setCookie`: a cookie with no `url` takes the page's
        when the page is http(s); a blank page or a data: URL cannot have one;
        each cookie is deleted first, as pyppeteer does, so on a page that is
        not http(s) a cookie with neither url nor domain is that deletion's
        protocol error."""
        page_url = self.url
        items = []
        for cookie in cookies:
            item = dict(cookie)
            if "url" not in item and page_url.startswith("http"):
                item["url"] = page_url
            if item.get("url") == "about:blank":
                raise errors.PageError('Blank page can not have cookie "%s"' % item.get("name", ""))
            if (item.get("url") or "").startswith("data:"):
                raise errors.PageError('Data URL page can not have cookie "%s"' % item.get("name", ""))
            items.append(item)
        await self.deleteCookie(*items)
        writes = []
        for item in items:
            item = dict(item)
            # ⛔ A session cookie goes WITHOUT `expires`: Juggler turns -1 into
            # an expiry in 1969 and drops the cookie silently (70-known-bugs
            # [B224] in the workbench).
            if item.get("expires") in (None, -1):
                item.pop("expires", None)
            writes.append(item)
        if writes:
            await _bridge.run(self._context._engine.set_cookies, writes)

    async def deleteCookie(self, *cookies: dict) -> None:
        """pyppeteer's `deleteCookie`, as Chrome's `Network.deleteCookies`:
        the cookies with this name that would be sent to `url` (the page's
        when none is given and the page is http(s)), or with exactly this
        `domain`, and with exactly this `path` when one is given. Deleted by
        expiring them: Juggler can only clear a whole context, which is more
        than this call asks for."""
        page_url = self.url
        current = None
        doomed = []
        for spec in cookies:
            spec = dict(spec)
            if not spec.get("url") and page_url.startswith("http"):
                spec["url"] = page_url
            if not spec.get("url") and not spec.get("domain"):
                raise errors.NetworkError(
                    "Protocol error (Network.deleteCookies): At least one of "
                    "the url and domain needs to be specified")
            if current is None:
                current = await _bridge.run(self._context._engine.cookies)
            for c in current:
                if c.get("name") != spec.get("name"):
                    continue
                if spec.get("url") and not _sent_to(c, spec["url"]):
                    continue
                if spec.get("domain") and (c.get("domain") or "").lstrip(".") != spec["domain"].lstrip("."):
                    continue
                if spec.get("path") and spec["path"] != c.get("path"):
                    continue
                doomed.append({"name": c["name"], "value": "",
                               "domain": c.get("domain"), "path": c.get("path"),
                               "expires": 1})
        if doomed:
            await _bridge.run(self._context._engine.set_cookies, doomed)

    # ── screenshots ─────────────────────────────────────────────────────────
    async def screenshot(self, options: dict = None, **kwargs: Any) -> Union[bytes, str]:
        options = _bridge.merge(options, kwargs)
        kind = options.get("type")
        if kind is None and options.get("path"):
            mime, _ = mimetypes.guess_type(options["path"])
            kind = {"image/png": "png", "image/jpeg": "jpeg"}.get(mime)
            if kind is None:
                raise ValueError("Unsupported screenshot mime type: %s" % mime)
        kind = kind or "png"
        if kind not in ("png", "jpeg"):
            raise ValueError("Unknown type value: %s" % kind)
        engine = self._engine

        def run():
            clip = options.get("clip")
            if not clip:
                # ⛔ DOCUMENT COORDINATES: the viewport is placed where the page
                # is scrolled to, or the image is always the top of the page.
                box = engine.injected.evaluate(
                    engine.main_frame_id,
                    "({x: window.scrollX, y: window.scrollY,"
                    " width: window.innerWidth, height: window.innerHeight,"
                    " fullWidth: Math.max(document.documentElement.scrollWidth,"
                    " document.body ? document.body.scrollWidth : 0),"
                    " fullHeight: Math.max(document.documentElement.scrollHeight,"
                    " document.body ? document.body.scrollHeight : 0)})")
                if options.get("fullPage"):
                    clip = {"x": 0, "y": 0, "width": box["fullWidth"],
                            "height": box["fullHeight"]}
                else:
                    clip = {"x": box["x"], "y": box["y"], "width": box["width"],
                            "height": box["height"]}
            params = {"mimeType": "image/" + kind, "clip": clip,
                      "omitDeviceScaleFactor": False}
            if kind == "jpeg" and options.get("quality") is not None:
                params["quality"] = int(options["quality"])
            return (engine.send("Page.screenshot", params) or {}).get("data") or ""
        data = await _bridge.run(run)
        if options.get("encoding") == "base64":
            return data
        raw = base64.b64decode(data)
        if options.get("path"):
            with open(options["path"], "wb") as f:
                f.write(raw)
        return raw

    # ── emulation, headers, the context ─────────────────────────────────────
    async def setViewport(self, viewport: dict) -> None:
        """Resizes the viewport.

        ⛔ The profile already declares a viewport that agrees with its screen;
        a different one is the caller's choice, and it is applied as asked.

        `width` and `height` are checked as pyppeteer's `get_positive_int`
        checks them: an int, not negative. `isMobile`, `hasTouch` and
        `deviceScaleFactor` are those of `defaultViewport` at launch, and
        `isLandscape` is that of the profile's screen: a call that asks for
        another value is refused before the size changes."""
        size = {}
        for name in ("width", "height"):
            value = viewport[name]
            if not isinstance(value, int):
                raise TypeError("%s must be integer: %s" % (name, type(value)))
            if value < 0:
                raise ValueError("%s must be positive integer: %s" % (name, value))
            size[name] = value
        self._refuse_another_device(viewport)
        self._viewport = viewport
        await _bridge.run(self._engine.send, "Page.setViewportSize",
                          {"viewportSize": size})

    def _refuse_another_device(self, viewport: dict) -> None:
        launched = self._context._engine.options or {}
        for name in ("isMobile", "hasTouch"):
            if name in viewport and bool(viewport[name]) != bool(launched.get(name)):
                raise errors.refused(name, SET_AT_LAUNCH)
        scale = viewport.get("deviceScaleFactor")
        if scale and scale != launched.get("deviceScaleFactor"):
            raise errors.refused("deviceScaleFactor", SET_AT_LAUNCH)
        if "isLandscape" in viewport:
            screen = launched["screen"]
            if bool(viewport["isLandscape"]) != (screen["width"] >= screen["height"]):
                raise errors.refused("isLandscape", "the screen is the profile's and keeps its orientation; "
                                                    "setViewport changes only width and height")

    async def emulate(self, options: dict = None, **kwargs: Any) -> None:
        options = _bridge.merge(options, kwargs)
        if options.get("viewport"):
            await self.setViewport(options["viewport"])
        if options.get("userAgent"):
            await self.setUserAgent(options["userAgent"])

    async def emulateMedia(self, mediaType: str = None) -> None:
        if mediaType not in ("screen", "print", None, ""):
            raise ValueError("Unsupported media type: %s" % mediaType)
        await _bridge.run(self._engine.send, "Page.setEmulatedMedia",
                          {"type": mediaType or ""})

    async def setUserAgent(self, userAgent: str) -> None:
        """⛔ Applies to the whole context (Juggler overrides per context), and
        a User-Agent that disagrees with the profile is a contradiction a page
        can read - the caller's call, applied as asked."""
        await _bridge.run(self._context._engine.send,
                          "Browser.setUserAgentOverride", {"userAgent": userAgent})

    async def setExtraHTTPHeaders(self, headers: Dict[str, str]) -> None:
        for name, value in headers.items():
            if not isinstance(value, str):
                raise TypeError('Expected value of header "%s" to be string, '
                                "but %s is found." % (name, type(value)))
        await _bridge.run(self._context._engine.send, "Browser.setExtraHTTPHeaders",
                          {"headers": [{"name": k, "value": v}
                                       for k, v in headers.items()]})

    async def authenticate(self, credentials: Dict[str, str]) -> Any:
        await _bridge.run(self._context._engine.send, "Browser.setHTTPCredentials",
                          {"credentials": credentials})

    async def setJavaScriptEnabled(self, enabled: bool) -> None:
        await _bridge.run(self._context._engine.send, "Browser.setJavaScriptDisabled",
                          {"javaScriptDisabled": not enabled})

    async def setBypassCSP(self, enabled: bool) -> None:
        """From the next insertion, and across navigations, `addScriptTag` and
        `addStyleTag` pass the page's CSP. The policy stays in force for the
        page itself, and nothing is sent to the browser."""
        self._bypass_csp = bool(enabled)

    async def setOfflineMode(self, enabled: bool) -> None:
        await _bridge.run(self._context._engine.send, "Browser.setOnlineOverride",
                          {"override": "offline" if enabled else "online"})

    async def setCacheEnabled(self, enabled: bool = True) -> None:
        await _bridge.run(self._engine.send, "Page.setCacheDisabled",
                          {"cacheDisabled": not enabled})

    async def evaluateOnNewDocument(self, pageFunction: str, *args: str) -> None:
        source = ("(%s)(%s)" % (pageFunction, ", ".join(json.dumps(a) for a in args))
                  if _bridge.is_jsfunc(pageFunction) else pageFunction)
        await _bridge.run(self._engine.injected.add_init_script, source)

    async def setRequestInterception(self, value: bool) -> None:
        """Hold every request of this page until the program answers it.

        ⛔ THE CACHE STAYS ON. pyppeteer turns it off under interception, and a
        server reads that in `Cache-Control` and `Pragma: no-cache`, which a
        Firefox used by a person does not send."""
        wanted = bool(value)
        if wanted and not self._browser._session.service_workers_enabled:
            # ⛔ FAIL CLOSED: Firefox offers no request to the interception
            # while the pref is off, so a guard would be accepted and never run.
            raise errors.PyppeteerError(
                "setRequestInterception cannot intercept anything in this "
                "browser: it was launched with dom.serviceWorkers.enabled=false")
        # Before the command: a request held by it may be announced before its
        # reply is read.
        self._intercepting = wanted
        await _bridge.run(self._engine.send, "Network.setRequestInterception",
                          {"enabled": wanted})

    async def exposeFunction(self, name: str, pyppeteerFunction: Callable[..., Any]) -> None:
        raise errors.PyppeteerError("exposeFunction is not supported yet")

    async def pdf(self, options: dict = None, **kwargs: Any) -> bytes:
        raise errors.PyppeteerError("pdf is not supported by this browser")

    async def metrics(self) -> Dict[str, Any]:
        raise errors.PyppeteerError("metrics is not supported by this browser")

    async def queryObjects(self, prototypeHandle: JSHandle) -> JSHandle:
        raise errors.PyppeteerError("queryObjects is not supported by this browser")

    @property
    def coverage(self):
        raise errors.PyppeteerError("coverage is not supported by this browser")

    @property
    def tracing(self):
        raise errors.PyppeteerError("tracing is not supported by this browser")

    # ── the end ─────────────────────────────────────────────────────────────
    async def bringToFront(self) -> None:
        def run():
            a = self._engine.actions
            with a.hand.kept():
                a.hand.front = ""              # asked for, whatever was known
                a.hand.take(a, Deadline(30))
        await _bridge.run(run)

    async def close(self, options: Dict = None, **kwargs: Any) -> None:
        """pyppeteer's `close`. With `runBeforeUnload` the page runs its
        `beforeunload` handlers and may ask (a `dialog` of type
        `beforeunload`); it closes when that is accepted, and `close` is
        emitted then. A page already closed raises, as pyppeteer's does once
        its session is gone."""
        options = _bridge.merge(options, kwargs)
        if self._closed:
            raise errors.PageError("Protocol Error: Connection Closed. "
                                   "Most likely the page has been closed.")
        if options.get("runBeforeUnload"):
            await _bridge.run(self._engine.send, "Page.close", {"runBeforeUnload": True})
            return
        self._closed = True
        # the reply to `Page.close` comes before `Browser.detachedFromTarget`, and until then `pages()` lists the tab:
        # pyppeteer's `close` awaits the destruction of the target. A browser that dies ends the wait too.
        conn = self._engine.conn
        conn.add_close_listener(self._gone.set)
        try:
            await _bridge.run(self._engine.close)
            await _bridge.run(self._gone.wait)
        finally:
            conn.remove_close_listener(self._gone.set)
        self.emit("close")


__all__ = ["Page", "Frame", "ExecutionContext", "Keyboard", "Mouse",
           "Touchscreen", "Dialog", "ConsoleMessage", "Request", "Response"]
