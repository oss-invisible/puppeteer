"""One-off: the gesture of the upstream textarea resize, on many seeds, with the numbers it produces."""
import asyncio
import functools
import http.server
import threading
import urllib.request

from invisible_puppeteer import launch

RAW = "https://raw.githubusercontent.com/pyppeteer/pyppeteer/2ccc0e92c8a334b504353b64ad26e3578775e098/tests/static/"
PAGES = {"/" + n: urllib.request.urlopen(RAW + n, timeout=30).read() for n in ("textarea.html", "mouse-helper.js")}


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = PAGES.get(self.path, b"")
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/javascript" if self.path.endswith(".js") else "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


RECT = """() => { const t = document.querySelector('textarea'), r = t.getBoundingClientRect();
  return {x: r.left, y: r.top, width: r.width, height: r.height, style: t.getAttribute('style'), dpr: devicePixelRatio} }"""
LISTEN = """() => { window.seen = [];
  for (const t of ['mousedown', 'mousemove', 'mouseup'])
    addEventListener(t, e => seen.push([t, e.clientX, e.clientY, e.screenX, e.screenY]), true) }"""


async def one(url, seed):
    browser = await launch(seed=seed)
    try:
        page = await browser.newPage()
        await page.goto(url)
        await page.evaluate(LISTEN)
        a = await page.evaluate(RECT)
        x, y, w, h = a["x"], a["y"], a["width"], a["height"]
        down, up = (x + w - 4, y + h - 4), (x + w + 100, y + h + 100)
        await page.mouse.move(*down)
        await page.mouse.down()
        await page.mouse.move(*up)
        await page.mouse.up()
        b = await page.evaluate(RECT)
        seen = await page.evaluate("() => seen")
        off = (b["width"] - w - 104, b["height"] - h - 104)
        print("seed", seed, "dpr", a["dpr"], "rect", x, y, w, h, "asked", down, up, "after", b["width"], b["height"],
              "off", off, b["style"], "ok" if off == (0, 0) else "WRONG", flush=True)
        if off != (0, 0):
            downs = [e for e in seen if e[0] != "mousemove"]
            moves = [e for e in seen if e[0] == "mousemove"]
            print("  events", downs, "last moves", moves[-3:], flush=True)
    finally:
        await browser.close()


async def main():
    server = http.server.ThreadingHTTPServer(("localhost", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = "http://localhost:%d/textarea.html" % server.server_address[1]
    for seed in range(1, 31):
        await one(url, seed)


asyncio.run(main())
