"""Diagnostic only, never merged: new browser session against a session already open.

`swsess.py <1|2|3|4> <our firefox> <stock firefox>`, headless.
1: stock, new profile, the whole process tree ended and checked. 2: stock, ONE instance, the page opened in 8 new tabs one
after another. 3: ours, ONE instance, 8 new pages one after another. 4: ours, launched and closed for one page.
Every page gets its own server, so a new origin."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time

import psutil
import tornado.ioloop
import tornado.web

import swcache
from swcache import RECORD, RELOADS

TABS = 8
NEXT = []
OPENER = """<script>
(async () => {
  for (;;) {
    const url = await (await fetch('/next', {cache: 'no-store'})).text();
    if (url) window.open(url, '_blank');
    await new Promise(r => setTimeout(r, 250));
  }
})();
</script>"""


class Opener(tornado.web.RequestHandler):
    def get(self):
        self.write(OPENER)


class Next(tornado.web.RequestHandler):
    def get(self):
        self.set_header("Cache-Control", "no-store")
        self.write(NEXT.pop() if NEXT else "")


def serve_opener():
    import threading
    ready, port = threading.Event(), []

    def run():
        asyncio.set_event_loop(asyncio.new_event_loop())
        server = tornado.web.Application([(r"/opener", Opener), (r"/next", Next)]).listen(0, "127.0.0.1")
        port.append(next(iter(server._sockets.values())).getsockname()[1])
        ready.set()
        tornado.ioloop.IOLoop.current().start()

    threading.Thread(target=run, daemon=True).start()
    ready.wait()
    return "http://localhost:%d/opener" % port[0]


def alive(firefox):
    """(name, pid, age in seconds) of every process whose executable is inside the browser's folder."""
    root = os.path.normcase(os.path.dirname(os.path.realpath(firefox))) + os.sep
    seen = []
    for p in psutil.process_iter(["pid", "name", "exe", "create_time"]):
        if os.path.normcase(p.info["exe"] or "").startswith(root):
            seen.append((p.info["name"], p.info["pid"], round(time.time() - p.info["create_time"])))
    return seen


def end(firefox, p):
    tree = []
    if p is not None:
        try:
            tree = [psutil.Process(p.pid)] + psutil.Process(p.pid).children(recursive=True)
        except psutil.NoSuchProcess:
            pass
    for q in tree + [psutil.Process(x[1]) for x in alive(firefox) if psutil.pid_exists(x[1])]:
        try:
            q.kill()
        except psutil.NoSuchProcess:
            pass
    time.sleep(3)
    return alive(firefox)


def stock_start(firefox, url):
    profile = tempfile.mkdtemp()
    prefs = dict(swcache.STOCK_PREFS, **{"dom.disable_open_during_load": "false"})
    with open(os.path.join(profile, "user.js"), "w") as f:
        f.write("".join('user_pref("%s", %s);\n' % kv for kv in prefs.items()))
    argv = [firefox, "--no-remote", "--profile", profile, "--headless"]
    if os.name == "nt":
        argv.append("--wait-for-browser")
    return subprocess.Popen(argv + [url], start_new_session=True), profile


def site():
    root = tempfile.mkdtemp()
    for file, text in (("sw.html", swcache.SW_HTML), ("sw.js", swcache.SW_JS), ("style.css", swcache.STYLE)):
        with open(os.path.join(root, file), "w", newline="\n") as f:
            f.write(text)
        os.utime(os.path.join(root, file), (swcache.OLD, swcache.OLD))
    RECORD.__init__()
    return swcache.serve(root)


def report(arm, n, finished, before, profile, more):
    rounds = RECORD.rounds[:RELOADS + 1]
    reloads = [r["worker"].count("style.css") for r in rounds[1:]]
    print("SWSESS " + json.dumps(dict({
        "os": os.name, "arm": arm, "n": n, "done": bool(finished), "asked": any(reloads), "reloads": reloads,
        "server_reloads": [sum(x[0] == "style.css" for x in r["server"]) for r in rounds[1:]],
        "atload": [r["page"]["atLoad"][0] if r["page"] else None for r in rounds],
        "alive_before": before,
        "enrolled": bool(profile) and os.path.exists(os.path.join(profile, "ExperimentStoreData.json"))}, **more)),
        flush=True)


async def ours_pages(ours, count, arm, first, before):
    from invisible_puppeteer import launch

    failed = 0
    browser = await launch(seed=42, executablePath=ours, headless=True)
    try:
        for n in range(first, first + count):
            url = site()
            page = await browser.newPage()
            await page.goto(url)
            finished = await asyncio.get_running_loop().run_in_executor(None, RECORD.done.wait, 150)
            await asyncio.sleep(2)
            report(arm, n, finished, before if n == first else len(alive(ours)), None, {})
            failed += not finished
    finally:
        await browser.close()
    return failed


def main():
    arm, ours, stock = int(sys.argv[1]), sys.argv[2], sys.argv[3]
    rep = int(os.environ.get("SWC_ARM", "1"))
    firefox = ours if arm in (3, 4) else stock
    before = alive(firefox)
    failed = 0
    if arm == 1:
        p, profile = stock_start(firefox, site())
        finished = RECORD.done.wait(150)
        time.sleep(10)
        report(arm, rep, finished, before, profile, {"browser": alive(firefox)[:2]})
        failed = not finished
    elif arm == 2:
        control = serve_opener()
        p, profile = stock_start(firefox, control)
        time.sleep(15)
        for n in range(1, TABS + 1):
            NEXT.append(site())
            finished = RECORD.done.wait(150)
            time.sleep(2)
            report(arm, n, finished, before if n == 1 else len(alive(firefox)), profile, {"own_exit": p.poll()})
            failed += not finished
    else:
        p = None
        failed = asyncio.run(ours_pages(ours, TABS if arm == 3 else 1, arm, 1 if arm == 3 else rep, before))
    left = end(firefox, p)
    print("SWSESSEND " + json.dumps({"os": os.name, "arm": arm, "n": rep, "left": left}), flush=True)
    assert not left, "a browser process survived"
    assert not failed, "a page did not finish its reloads"


if __name__ == "__main__":
    main()
