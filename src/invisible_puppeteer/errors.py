"""The exceptions pyppeteer raises, with the same names and hierarchy."""
import asyncio


class PyppeteerError(Exception):
    """Base exception for invisible_puppeteer."""


class BrowserError(PyppeteerError):
    """Exception raised from the browser."""


class ElementHandleError(PyppeteerError):
    """ElementHandle related exception."""


class NetworkError(PyppeteerError):
    """Network/Protocol related exception."""


class PageError(PyppeteerError):
    """Page/Frame related exception."""


class TimeoutError(asyncio.TimeoutError):
    """Timeout Error class."""


#: how every refusal by name begins; the judge of the official suite reads it from here
REFUSED = "this browser refuses "


def refused(name: str, instead: str) -> PyppeteerError:
    """The error for a parameter this browser cannot give as Firefox would: `name` it, and say what to do in its place."""
    return PyppeteerError("%s%s: %s" % (REFUSED, name, instead))


__all__ = ["PyppeteerError", "BrowserError", "ElementHandleError",
           "NetworkError", "PageError", "TimeoutError"]
