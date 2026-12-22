"""One-off: what goto does with a blocked name and with a closed port."""
import asyncio
import socket

from invisible_puppeteer import launch


async def main():
    print("getaddrinfo", {a[4][0] for a in socket.getaddrinfo("example.com", 443)})
    browser = await launch()
    try:
        page = await browser.newPage()
        for url in ("https://example.com/", "http://127.0.0.1:1/", "http://no-such-name.invalid/"):
            try:
                response = await page.goto(url)
                content = await page.content()
                print(url, "RETURNED", response and response.status, page.url, content[:120].replace("\n", " "))
            except Exception as error:
                print(url, "RAISED", type(error).__name__, str(error)[:160])
    finally:
        await browser.close()


asyncio.run(main())
