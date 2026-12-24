"""`Response.fromServiceWorker` is true for a document a service worker answered.

The official suite's `test_response_from_service_worker` reads it on the page and
then on the style sheet, with one message for both, and Firefox does not ask the
worker for a style sheet it still holds: the lines of that test are declared, so
the page's own answer is pinned here.
"""
from __future__ import annotations

import asyncio
import http.server
import threading

import pytest

pytestmark = pytest.mark.e2e

PAGE = (b"<!doctype html><title>sw</title><script>"
        b"navigator.serviceWorker.register('/sw.js');"
        b"window.ready = navigator.serviceWorker.ready.then(() => true);"
        b"</script>")
WORKER = b"addEventListener('fetch', e => e.respondWith(fetch(e.request)));"


def _serve():
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body, kind = (WORKER, "text/javascript") if self.path == "/sw.js" else (PAGE, "text/html; charset=utf-8")
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, "http://localhost:%d/" % srv.server_address[1]


def test_a_document_answered_by_a_service_worker_says_so(firefox_binary):
    from invisible_puppeteer import launch

    srv, url = _serve()

    async def run():
        b = await launch(seed=4293, executablePath=firefox_binary, headless=True)
        try:
            page = await b.newPage()
            first = await page.goto(url)
            await page.waitForFunction("() => window.ready")
            second = await page.reload()
            assert (first.fromServiceWorker, second.fromServiceWorker) == (False, True)
        finally:
            await b.close()

    try:
        asyncio.run(run())
    finally:
        srv.shutdown()
