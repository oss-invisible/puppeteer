"""Diagnostic only, never merged: what a reload of a page with a service worker asks for its stylesheet, one layer per arm.

`swcache.py <arm> <our firefox> <stock firefox>`. 1 our binary, stock's prefs, no automation; 2 our binary, the profile and
environment of seed 42, no automation; 3 our binary, stock's prefs, driven; 4 our browser as launched; 5 stock with the
profile of seed 42; 6 stock with its prefs. Round 0 is the first visit, 1..3 the reloads."""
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

import psutil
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
        return {"worker": [], "server": [], "page": None, "procs": [], "headers": []}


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
        if name(self.request.path) == "style.css":
            RECORD.rounds[-1]["headers"].append([list(h) for h in self.request.headers.get_all()])


class Note(tornado.web.RequestHandler):
    def get(self, what):
        self.set_header("Cache-Control", "no-store")
        if what == "swhit":
            RECORD.rounds[-1]["worker"].append(name(self.get_argument("u")))
        elif what == "perf":
            RECORD.rounds[-1]["procs"] = content_processes()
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






STOCK_PREFS = {"browser.shell.checkDefaultBrowser": "false", "browser.startup.homepage_override.mstone": '"ignore"',
               "app.update.disabledForTesting": "true", "datareporting.policy.dataSubmissionEnabled": "false",
               "browser.aboutwelcome.enabled": "false"}


def write_stock_prefs(profile):
    with open(os.path.join(str(profile), "user.js"), "w") as f:
        f.write("".join('user_pref("%s", %s);\n' % kv for kv in STOCK_PREFS.items()))


def content_processes():
    """(pid, type, start) of the browser's content processes, one browser on the machine."""
    seen = []
    for p in psutil.process_iter(["pid", "cmdline", "create_time"]):
        cmd = p.info["cmdline"] or []
        if "-contentproc" in cmd:
            seen.append((p.info["pid"], cmd[-1], int(p.info["create_time"]) % 100000))
    return sorted(seen)


async def capture(firefox):
    """What the package hands to the engine for seed 42: a copy of the profile taken before the engine first starts, and the
    environment. The launch is done and closed."""
    from invisible_core.juggler import connection
    from invisible_puppeteer import launch

    kept = {}
    real = connection.launch

    def spy(executable, profile_dir, **kw):
        kept["profile"] = os.path.join(tempfile.mkdtemp(), "p")
        shutil.copytree(str(profile_dir), kept["profile"], ignore=shutil.ignore_patterns(".owner.lock", "parent.lock", "lock", ".parentlock"))
        kept["env"] = dict(kw["env"] if kw.get("env") is not None else os.environ)
        kept.update(headless=kw.get("headless", True), locale=kw.get("locale"), version=kw.get("windows_version"))
        return real(executable, profile_dir, **kw)

    connection.launch = spy
    try:
        browser = await launch(seed=42, executablePath=firefox, headless=True)
        await browser.close()
    finally:
        connection.launch = real
    return kept


def plain(url, firefox, profile, headless, env):
    """A Firefox with no automation at all, which opens the page and reloads itself."""
    argv = [firefox, "--no-remote", "--profile", profile] + (["--headless"] if headless else [])
    if os.name == "nt":
        argv.append("--wait-for-browser")
    p = subprocess.Popen(argv + [url], start_new_session=True, env=env)
    finished = RECORD.done.wait(150)
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], check=False, capture_output=True)
    else:
        os.killpg(p.pid, 9)
    return finished


async def driven(url, firefox, stock_prefs):
    from invisible_core.juggler import instance
    from invisible_puppeteer import launch

    if stock_prefs:
        instance.write_user_js = lambda profile, *a, **kw: write_stock_prefs(profile)
        instance.write_persona = lambda *a, **kw: None
    browser = await launch(seed=42, executablePath=firefox, headless=True)
    try:
        page = await browser.newPage()
        await page.goto(url, waitUntil="networkidle2")
        return await asyncio.get_running_loop().run_in_executor(None, RECORD.done.wait, 150)
    finally:
        await browser.close()


def run_arm(url, arm, ours, stock):
    from invisible_core import _engine_env

    if arm in (3, 4):
        return asyncio.run(driven(url, ours, arm == 3))
    kept = asyncio.run(capture(ours))
    RECORD.__init__()
    env = None
    if arm == 2:
        env = _engine_env.compose(kept["env"], kept["locale"], kept["version"])
        env.update(_engine_env.a_cache_it_can_write(env))
        env.update(_engine_env.at_start(kept["headless"]))
    profile = kept["profile"]
    if arm in (1, 6):
        profile = tempfile.mkdtemp()
        write_stock_prefs(profile)
    print("SWC arm=%d headless=%s user_js_lines=%d" % (arm, kept["headless"],
          sum(1 for _ in open(os.path.join(profile, "user.js"), encoding="utf-8"))))
    return plain(url, ours if arm in (1, 2) else stock, profile, kept["headless"], env)


def main():
    global RECORD
    root = tempfile.mkdtemp()
    for file, text in (("sw.html", SW_HTML), ("sw.js", SW_JS), ("style.css", STYLE)):
        with open(os.path.join(root, file), "w", newline="\n") as f:
            f.write(text)
        if HEADERS != "fresh":
            os.utime(os.path.join(root, file), (OLD, OLD))
    url = serve(root)
    arm = int(sys.argv[1])
    finished = run_arm(url, arm, sys.argv[2], sys.argv[3])
    rounds = RECORD.rounds[:RELOADS + 1]
    for n, r in enumerate(rounds):
        worker = r["worker"].count("style.css")
        server = [x for x in r["server"] if x[0] == "style.css"]
        print("SWC arm=%d rep=%s round %d worker=%d server=%s procs=%s page=%s headers=%s"
              % (arm, os.environ.get("SWC_ARM"), n, worker, json.dumps(server), json.dumps(r["procs"]),
                 json.dumps(r["page"]), json.dumps(r["headers"])))
    reloads = [r["worker"].count("style.css") for r in rounds[1:]]
    atload = [r["page"]["atLoad"][0] if r["page"] else None for r in rounds]
    print("SWCSUM os=%s arm=%d rep=%s done=%d pages=%d worker_reloads=%s asked=%d server_reloads=%s controlled=%s"
          % (os.name, arm, os.environ.get("SWC_ARM"), bool(finished), len(RECORD.rounds) - 1, reloads, any(reloads),
             [sum(x[0] == "style.css" for x in r["server"]) for r in rounds[1:]], atload))
    assert finished, "the page did not finish its reloads"


if __name__ == "__main__":
    main()
