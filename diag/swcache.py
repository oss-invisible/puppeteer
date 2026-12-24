"""Diagnostic only, never merged: what a reload of a page with a service worker asks for its stylesheet.

`swcache.py stock <firefox>` starts that Firefox with no automation; `swcache.py ours` drives this package. Per round (0 the
first visit, 1..10 the reloads): the fetch events the worker got for style.css, the requests the server got for it, and the
resource timing entry the page reads."""
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import quote

import tornado.ioloop
import tornado.web

RELOADS = 3
SW_HTML = """<link rel="stylesheet" href="./style.css">
<script>
  navigator.serviceWorker.register('sw.js');
  window.activationPromise = new Promise(resolve => navigator.serviceWorker.oncontrollerchange = resolve);
</script>
<script>
  addEventListener('load', async () => {
    const n = Number(sessionStorage.n || 0);
    const state = async () => {
      const r = await navigator.serviceWorker.getRegistration();
      return [!!navigator.serviceWorker.controller, r && r.active ? r.active.state : null];
    };
    const atLoad = await state();
    if (!navigator.serviceWorker.controller) await window.activationPromise;
    await new Promise(r => setTimeout(r, 2000));
    const entries = performance.getEntriesByType('resource').filter(e => e.name.endsWith('/style.css')).map(e => ({
      workerStart: Math.round(e.workerStart), transferSize: e.transferSize, encodedBodySize: e.encodedBodySize,
      duration: Math.round(e.duration), deliveryType: e.deliveryType, initiatorType: e.initiatorType}));
    const seen = {background: getComputedStyle(document.body).backgroundColor,
                  navigation: performance.getEntriesByType('navigation')[0].type, style: entries};
    seen.atLoad = atLoad;
    seen.atReload = await state();
    sessionStorage.n = n + 1;
    await fetch('/perf?d=' + encodeURIComponent(JSON.stringify(seen)));
    if (location.search !== '?manual') {
      if (n < %d) location.reload(); else await fetch('/done');
    }
  });
</script>
""" % RELOADS
# upstream's sw.js, plus one beacon for each fetch event
SW_JS = """self.addEventListener('fetch', event => {
  event.waitUntil(fetch('/swhit?u=' + encodeURIComponent(event.request.url)));
  event.respondWith(fetch(event.request));
});

self.addEventListener('activate', event => {
  event.waitUntil(clients.claim());
});
"""
STYLE = "body {\n  background-color: pink;\n}\n"


class Record:
    def __init__(self):
        self.rounds = [self.empty()]
        self.done = threading.Event()

    @staticmethod
    def empty():
        return {"worker": [], "server": [], "client": [], "page": None}


RECORD = Record()


def name(url):
    return url.split("?")[0].rsplit("/", 1)[-1]


# "old": every arm sends the same Last-Modified, ten years back; "none": neither Last-Modified nor ETag
HEADERS = os.environ.get("SWC_HEADERS", "old")
OLD = 1482537600  # 2016-12-24


class Static(tornado.web.StaticFileHandler):
    def get_modified_time(self):
        return None if HEADERS == "none" else super().get_modified_time()

    def compute_etag(self):
        return None if HEADERS == "none" else super().compute_etag()

    def prepare(self):
        RECORD.rounds[-1]["server"].append(
            (name(self.request.path), self.request.headers.get("If-None-Match") is not None,
             self.request.headers.get("Cache-Control"),
             self.request.headers.get("If-Modified-Since") is not None))


class Note(tornado.web.RequestHandler):
    def get(self, what):
        self.set_header("Cache-Control", "no-store")
        if what == "swhit":
            RECORD.rounds[-1]["worker"].append(name(self.get_argument("u")))
        elif what == "perf":
            RECORD.rounds[-1]["page"] = json.loads(self.get_argument("d"))
            RECORD.rounds.append(Record.empty())
        else:
            RECORD.done.set()
        self.write("ok")


def serve(root):
    ready, port = threading.Event(), []

    def run():
        asyncio.set_event_loop(asyncio.new_event_loop())
        app = tornado.web.Application([(r"/(swhit|perf|done)", Note), (r"/static/(.*)", Static, {"path": root})])
        server = app.listen(0, "127.0.0.1")
        port.append(next(iter(server._sockets.values())).getsockname()[1])
        ready.set()
        tornado.ioloop.IOLoop.current().start()

    threading.Thread(target=run, daemon=True).start()
    ready.wait()
    return "http://localhost:%d/static/sw.html" % port[0]


def report(label):
    print("SWC ==== %s" % label)
    for n, r in enumerate(RECORD.rounds[:RELOADS + 1]):
        worker = r["worker"].count("style.css")
        server = [s for s in r["server"] if s[0] == "style.css"]
        print("SWC %s round %2d worker_style=%d server_style=%d server=%s page=%s"
              % (label, n, worker, len(server), json.dumps(server), json.dumps(r["page"])))
    print("SWC %s complete_rounds=%d" % (label, len(RECORD.rounds) - 1))
    for what in ("server", "worker", "client"):
        counts = [sum(1 for x in r[what] if (x if what == "worker" else x[0]) == "style.css")
                  for r in RECORD.rounds[:RELOADS + 1]]
        print("SWCSUM headers=%s arm=%s %s %s=%s" % (HEADERS, os.environ.get("SWC_ARM"), label, what, counts), flush=True)


def summary(label):
    pages = [r["page"] or {} for r in RECORD.rounds[:RELOADS + 1]]
    worker = [r["worker"].count("style.css") for r in RECORD.rounds[:RELOADS + 1]]
    print("SWCW arm=%s %s worker=%s atLoad=%s atReload=%s" % (
        os.environ.get("SWC_ARM"), label, worker,
        json.dumps([p.get("atLoad") for p in pages]), json.dumps([p.get("atReload") for p in pages])), flush=True)


def stock(url, firefox):
    profile = tempfile.mkdtemp()
    prefs = {"browser.shell.checkDefaultBrowser": "false", "browser.startup.homepage_override.mstone": '"ignore"',
             "app.update.disabledForTesting": "true", "datareporting.policy.dataSubmissionEnabled": "false",
             "browser.aboutwelcome.enabled": "false"}
    with open(os.path.join(profile, "user.js"), "w") as f:
        f.write("".join('user_pref("%s", %s);\n' % kv for kv in prefs.items()))
    p = subprocess.Popen([firefox, "--no-remote", "--profile", profile] + (["--headless"] if os.environ.get("SWC_HEADLESS") else []) + [url], start_new_session=True)
    finished = RECORD.done.wait(180)
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], check=False)
    else:
        os.killpg(p.pid, 9)
    shutil.rmtree(profile, ignore_errors=True)
    report("stock location.reload")
    summary("stock")
    assert finished, "the page did not finish its reloads"


async def ours(url, firefox, manual):
    from invisible_puppeteer import launch

    browser = await launch(seed=42, executablePath=firefox, headless=True)
    try:
        page = await browser.newPage()

        def heard(response):
            if name(response.url) == "style.css":
                RECORD.rounds[-1]["client"].append(("style.css", response.fromServiceWorker))

        page.on("response", heard)
        await page.goto(url + ("?manual" if manual else ""), waitUntil="networkidle2")
        if not manual:
            await asyncio.get_running_loop().run_in_executor(None, RECORD.done.wait, 180)
        else:
            for n in range(RELOADS + 1):
                until = time.monotonic() + 30
                while len(RECORD.rounds) <= n + 1 and time.monotonic() < until:
                    await asyncio.sleep(0.2)
                if n < RELOADS:
                    await page.reload()
    finally:
        await browser.close()
    report("ours " + ("page.reload" if manual else "location.reload"))
    summary("ours")


def main():
    global RECORD
    root = tempfile.mkdtemp()
    for file, text in (("sw.html", SW_HTML), ("sw.js", SW_JS), ("style.css", STYLE)):
        with open(os.path.join(root, file), "w", newline="\n") as f:
            f.write(text)
        if HEADERS != "fresh":
            os.utime(os.path.join(root, file), (OLD, OLD))
    url = serve(root)
    if sys.argv[1] == "stock":
        stock(url, sys.argv[2])
        return
    manual = sys.argv[3] == "manual"
    asyncio.run(ours(url, sys.argv[2], manual))


if __name__ == "__main__":
    main()
