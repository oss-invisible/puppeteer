"""Diagnostic only: prints every Network event and every Response the client builds, and the upstream test's failing line."""
import sys
import time

from invisible_puppeteer import page as module


def say(*parts):
    sys.stdout.write("DIAG %.3f %s\n" % (time.monotonic(), " ".join(str(p) for p in parts)))
    sys.stdout.flush()


_init = module.Response.__init__
_event = module.Page._on_event


def init(self, request, params):
    _init(self, request, params)
    say("response", request.url, self._status, "fromSW=%s fromCache=%s" % (self._from_sw, self._from_cache),
        "id=%s" % params.get("requestId"), "page=%x" % id(request.frame))


def event(self, method, params):
    if method.startswith(("Network.", "Page.navigation", "Page.eventFired", "Page.frameAttached")):
        short = {k: v for k, v in params.items() if k not in ("headers", "securityDetails", "timing", "postData")}
        say("event", "page=%x" % id(self), method, short)
        if method == "Network.requestWillBeSent" or method == "Network.responseReceived":
            say("headers", params.get("requestId"), [(h["name"], h["value"]) for h in params.get("headers", [])
                                                     if h["name"].lower() in ("cache-control", "if-none-match",
                                                                              "if-modified-since", "etag")])
    _event(self, method, params)


module.Response.__init__ = init
module.Page._on_event = event
