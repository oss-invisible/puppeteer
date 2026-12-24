"""goto offline, back online, reload: the answer and the events of the client wire. Branch only."""
import asyncio
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ARM = sys.argv[1]
ROUNDS = 5
ZERO = [None]
WATCHED = ("Page.navigationStarted", "Page.navigationCommitted", "Page.navigationAborted",
           "Page.sameDocumentNavigation", "Network.requestWillBeSent", "Network.responseReceived",
           "Network.requestFailed", "Network.requestFinished")
SENT = ("Page.reload", "Page.navigate", "Browser.setOnlineOverride")
KEYS = ("frameId", "navigationId", "requestId", "isNavigationRequest", "url", "status", "errorText", "errorCode", "cause")


def say(text):
    if ZERO[0] is not None:
        print("EV %s +%.3f %s" % (ARM, time.monotonic() - ZERO[0], text), file=sys.stderr, flush=True)


def tap_core():
    from invisible_core.juggler import connection
    deliver, write = connection.Connection._deliver, connection.Connection._write
    mine = {}

    def _write(self, msg):
        if msg.get("method") in SENT:
            mine[msg.get("id")] = msg["method"]
            say("SEND %s id=%s" % (msg["method"], msg.get("id")))
        return write(self, msg)

    def _deliver(self, raw):
        msg = json.loads(raw.decode("utf-8"))
        method = msg.get("method")
        if msg.get("id") in mine:
            say("ANSWER %s %s" % (mine[msg["id"]], json.dumps(msg.get("result", msg.get("error")))[:200]))
        elif method in WATCHED:
            params = msg.get("params") or {}
            say("%s %s" % (method, json.dumps({k: params[k] for k in KEYS if k in params})))
        return deliver(self, raw)

    connection.Connection._write, connection.Connection._deliver = _write, _deliver


class Empty(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


def serve():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Empty)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return "http://127.0.0.1:%d/empty.html" % server.server_address[1]


def result(i, goto, response):
    print("RESULT %s round=%d goto=%s reload=%s" % (ARM, i, goto, None if response is None else response.status), flush=True)


def mark(i):
    ZERO[0] = time.monotonic()
    say("MARK start round=%d" % i)


async def puppeteer(url):
    from invisible_puppeteer import launch
    tap_core()
    options = {}
    if os.environ.get("INVPW_BINARY_PATH"):
        options["executablePath"] = os.environ["INVPW_BINARY_PATH"]
    browser = await launch(options)
    try:
        for i in range(ROUNDS):
            context = await browser.createIncognitoBrowserContext()
            page = await context.newPage()
            await page.setOfflineMode(True)
            mark(i)
            try:
                await page.goto(url)
                goto = "answered"
            except Exception as error:
                goto = type(error).__name__
            say("MARK goto %s" % goto)
            await page.setOfflineMode(False)
            say("MARK reload")
            response = await page.reload()
            say("MARK end")
            result(i, goto, response)
            ZERO[0] = None
            await context.close()
    finally:
        await browser.close()


def rounds(browser, url):
    for i in range(ROUNDS):
        context = browser.new_context()
        page = context.new_page()
        context.set_offline(True)
        mark(i)
        try:
            page.goto(url)
            goto = "answered"
        except Exception as error:
            goto = type(error).__name__
        say("MARK goto %s" % goto)
        context.set_offline(False)
        say("MARK reload")
        response = page.reload()
        say("MARK end")
        result(i, goto, response)
        ZERO[0] = None
        context.close()


def main():
    url = serve()
    if ARM.startswith("pup"):
        asyncio.run(puppeteer(url))
    elif ARM == "wrapper78":
        from invisible_playwright import InvisiblePlaywright
        tap_core()
        with InvisiblePlaywright(seed=42, headless=True, humanize=False,
                                 binary_path=os.environ["INVPW_BINARY_PATH"]) as browser:
            rounds(browser, url)
    else:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.firefox.launch()
            rounds(browser, url)
            browser.close()


main()
