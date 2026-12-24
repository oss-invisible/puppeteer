"""`setBypassCSP(True)` lets the client's own tags past the page's policy, and
leaves the policy in force for everything the page does.

A browser that switches the policy off runs the page's forbidden scripts and
reports no violation, which any site with a policy can read.
"""
from __future__ import annotations

import asyncio
import http.server
import threading

import pytest

pytestmark = pytest.mark.e2e

POLICY = "default-src 'none'; script-src 'self'; style-src 'self'"

PAGE = ("<!doctype html><title>p</title><script src='/listen.js'></script>"
        "<script>window.parsed = 1</script><p>text</p>")

LISTEN = """window.violations = [];
addEventListener('securitypolicyviolation',
    e => violations.push(e.effectiveDirective + ' ' + e.blockedURI));
addEventListener('load', () => {
    const s = document.createElement('script');
    s.textContent = 'window.late = 1';
    document.head.appendChild(s);
});
"""


def _server():
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            script = self.path == "/listen.js"
            body = (LISTEN if script else PAGE).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript" if script
                             else "text/html; charset=utf-8")
            if not script:
                self.send_header("Content-Security-Policy", POLICY)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture(scope="module")
def said(firefox_binary):
    from invisible_puppeteer import errors, launch

    server = _server()
    url = "http://localhost:%d/" % server.server_address[1]

    async def refused(call):
        try:
            await call
        except errors.PageError as e:
            return str(e)
        return None

    async def run():
        browser = await launch(seed=4313, executablePath=firefox_binary,
                               headless=True)
        answers = {}
        try:
            page = await browser.newPage()
            await page.setBypassCSP(True)
            await page.goto(url)
            await page.addScriptTag(content="window.mine = 1")
            await page.addStyleTag(content="p { color: rgb(1, 2, 3) }")
            answers["mine"] = await page.evaluate("window.mine")
            answers["color"] = await page.evaluate(
                "getComputedStyle(document.querySelector('p')).color")
            answers["page"] = await page.evaluate(
                "[window.parsed === undefined, window.late === undefined]")
            answers["violations"] = await page.evaluate("window.violations")
            answers["written"] = await refused(page.setContent("<p>new</p>"))
            await page.setBypassCSP(False)
            answers["off"] = await refused(
                page.addScriptTag(content="window.other = 1"))
        finally:
            await browser.close()
        return answers

    try:
        yield asyncio.run(run())
    finally:
        server.shutdown()


def test_the_clients_tags_pass_the_policy(said):
    assert said["mine"] == 1
    assert said["color"] == "rgb(1, 2, 3)"


def test_the_pages_own_scripts_stay_refused_and_reported(said):
    assert said["page"] == [True, True]
    assert [v for v in said["violations"] if v.startswith("script-src")
            and v.endswith(" inline")][1:], said["violations"]


def test_written_content_is_refused_under_a_limiting_policy(said):
    assert "setContent is not served" in said["written"]


def test_without_the_option_the_policy_refuses_the_clients_script(said):
    assert "refused by the page" in said["off"]
