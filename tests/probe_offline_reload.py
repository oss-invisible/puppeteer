"""Diagnosis only: what a reload right after a goto that failed offline answers."""
import asyncio
import time

from invisible_puppeteer import launch
from test_puppeteer_e2e import site  # noqa: F401


def test_probe(firefox_binary, site):  # noqa: F811
    async def main():
        browser = await launch(seed=42, executablePath=firefox_binary, headless=True)
        out = {}
        for wait in (0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1):
            page = await browser.newPage()
            seen = []
            t0 = time.monotonic()
            page.on("framenavigated", lambda f: seen.append((round(time.monotonic() - t0, 3), f.url[:60])))
            await page.setOfflineMode(True)
            try:
                await page.goto(site + "/")
                failed = "did not fail"
            except Exception as e:
                failed = str(e)[:80]
            at_fail = (round(time.monotonic() - t0, 3), page.url[:60])
            await page.setOfflineMode(False)
            await asyncio.sleep(wait)
            before = page.url[:60]
            res = await page.reload()
            print("wait=%s failed=%r at=%s before_reload=%s reload=%s url=%s seen=%s"
                  % (wait, failed, at_fail, before, res and res.status, page.url[:60], seen), flush=True)
            await page.close()
        await browser.close()
    asyncio.run(main())
