"""Diagnosis only, never merged: what the engine and the client say about a response served by a service worker."""
from __future__ import annotations

import asyncio
import http.server
import os
import tempfile
import threading
import time

import pytest

FILES = {
    "sw.html": """<link rel="stylesheet" href="./style.css">
<script>
  navigator.serviceWorker.register('sw.js');
  window.activationPromise = new Promise(resolve => navigator.serviceWorker.oncontrollerchange = resolve);
</script>
""",
    "sw.js": """
self.addEventListener('fetch', event => {
  event.respondWith(fetch(event.request));
});

self.addEventListener('activate', event => {
  event.waitUntil(clients.claim());
});
""",
    "style.css": "div {\n  color: blue;\n}\n",
}

T0 = time.monotonic()


def log(*parts):
    print("DIAG %7.3f" % (time.monotonic() - T0), *parts, flush=True)


def serve(root):
    class H(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=root, **k)

        def do_GET(self):
            log("server GET", self.path, {k: v for k, v in self.headers.items()
                                          if k.lower().startswith(("if-", "cache", "service", "sec-fetch-dest"))})
            super().do_GET()

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://localhost:%d/" % srv.server_address[1]


def tap(method, params):
    if method.startswith("Network.") or method in ("Page.navigationStarted", "Page.navigationCommitted",
                                                   "Page.navigationAborted", "Page.eventFired"):
        keep = ("requestId", "url", "status", "fromServiceWorker", "fromCache", "navigationId", "frameId",
                "redirectedFrom", "isIntercepted", "cause", "internalCause", "name", "errorCode", "errorText")
        log("engine", method, {k: params[k] for k in keep if k in params})


@pytest.mark.e2e
def test_diag_service_worker(firefox_binary):
    from invisible_puppeteer import launch

    root = tempfile.mkdtemp()
    for name, text in FILES.items():
        with open(os.path.join(root, name), "w", newline="\n") as f:
            f.write(text)
    srv, url = serve(root)

    async def run():
        browser = await launch(executablePath=firefox_binary, headless=True)
        try:
            for round_name, incognito in (("incognito", True), ("default", False)):
                context = (await browser.createIncognitoBrowserContext()) if incognito else None
                page = await (context or browser).newPage()
                page._engine.on_event(tap)
                responses = {}

                def on_response(resp):
                    responses[resp.url.split("/").pop()] = resp
                    log("client response", resp.url, resp.status, "fromSW=%s" % resp.fromServiceWorker,
                        "fromCache=%s" % resp.fromCache)

                page.on("response", on_response)
                log("=====", round_name, "goto")
                await page.goto(url + "sw.html", waitUntil="networkidle2")
                log("goto done")
                await page.evaluate("async() => await window.activationPromise")
                log("activated, controller:", await page.evaluate("() => !!navigator.serviceWorker.controller"))
                await page.reload()
                log("reload done", {k: v.fromServiceWorker for k, v in responses.items()})
                await asyncio.sleep(2)
                log("2 s later", {k: v.fromServiceWorker for k, v in responses.items()},
                    "controller:", await page.evaluate("() => !!navigator.serviceWorker.controller"))
                log("transfer", await page.evaluate(
                    "() => performance.getEntries().filter(e => e.entryType != 'paint')"
                    ".map(e => [e.name, e.workerStart, e.transferSize])"))
                log("----- fetch from the controlled page")
                await page.evaluate("() => fetch('./style.css?f').then(r => r.text())")
                await asyncio.sleep(1)
                log("----- second reload")
                await page.reload()
                await asyncio.sleep(2)
                log("end", {k: v.fromServiceWorker for k, v in responses.items()})
                await page.close()
                if context:
                    await context.close()
        finally:
            await browser.close()

    try:
        asyncio.run(run())
    finally:
        srv.shutdown()
