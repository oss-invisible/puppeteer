"""One-off: which requests a page announces for a goto, at its return and later."""
import asyncio
import collections
import http.server
import threading

from invisible_puppeteer import launch


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        print("server saw", self.path, flush=True)
        self.send_response(200 if self.path == "/empty" else 404)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


async def main():
    server = http.server.ThreadingHTTPServer(("localhost", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = "http://localhost:%d/empty" % server.server_address[1]
    browser = await launch()
    seen = collections.Counter()
    for round_ in range(40):
        context = await browser.createIncognitoBrowserContext()
        page = await context.newPage()
        requests = []
        page.on("request", lambda req: requests.append((req.url.rsplit("/", 1)[1], req.resourceType)))
        await page.goto(url)
        await asyncio.sleep(0)
        at_return = tuple(requests)
        await asyncio.sleep(1)
        seen[(at_return, tuple(requests))] += 1
        await context.close()
    await browser.close()
    for (at_return, later), count in seen.items():
        print(count, "at return", at_return, "later", later)


asyncio.run(main())
