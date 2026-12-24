"""Which tests of the upstream suite do not apply to this package. A rule reads the source of a test file; no test is named here.

The last rule, "outside-laboratory", is the one of the Selenium suite: a test whose body holds the URL of a host outside the laboratory,
under a name that can exist, would read a real site. A reserved name (RESERVED) never reaches one, so such a test runs.
A page of the suite's `static` folder that the body names is read too, for what it loads by itself: the frame of
static/frame-204.html is on http://httpstat.us, which gave no answer in 5 of 60 loads (run 51559246697), so the load event never came.
That a frame answered 204 does not hold up `goto` is checked by a test of this repository on a page of its own.

"cache-read-after-networkidle2": `networkidle2` ends with up to two requests still open (pyppeteer/page.py:793-794, "no more than 2
network connections for at least 500 ms"; navigator_watcher.py:150, Chromium's `networkAlmostIdle`), so a reload that waits for it may
return before the response of a subresource, and the response the test then reads is the one of the first load. The outcome depends on a
time on either side: at tests/test_page.py:1503-1505 of the suite the stock client gave `False is not true` in the run 51350238780.
setCacheEnabled and fromCache are covered by test_set_cache_enabled_decides_whether_a_fetch_reads_the_cache
(tests/test_navigation_like_pyppeteer_e2e.py), which fetches the style sheet and waits for that response by its name.

A test that a rule matches runs on neither side, is in neither list, and the verdict prints it by name with the rule. Changing a rule
changes LISTS of judge.py: stock runs again.
"""
import ast
import html.parser
import pathlib
import urllib.parse

#: rule -> why such a test says nothing about this package
RULES = {
    "internal-name": "the body uses a name that the file imports from a module of pyppeteer and that is not in pyppeteer's API: "
                     "not a name of `pyppeteer` itself, not an exception of pyppeteer.errors, not a class of the API reference",
    "private-attribute": "the body reads an attribute whose name starts with `_` of an object other than the test itself: private",
    "outside-laboratory": "the body holds the URL of a host outside the laboratory: it would read a real site",
    "cache-read-after-networkidle2": "the body waits for `networkidle2`, which may end before a subresource answers, and reads "
                                     "`fromCache`: the outcome depends on a time",
}
#: the hosts of the laboratory: the suite's own server answers on these
LAB_HOSTS = ("localhost", "127.0.0.1", "::1")
#: the top level names no public DNS holds (RFC 2606 and RFC 6761)
RESERVED = ("test", "invalid", "example", "localhost")
SCHEMES = ("http", "https", "ws", "wss", "ftp")
#: the classes of pyppeteer's API reference (docs/reference.rst at the pinned commit)
API_CLASSES = ("Browser", "BrowserContext", "Page", "Worker", "Keyboard", "Mouse", "Tracing", "Dialog", "ConsoleMessage", "Frame",
               "ExecutionContext", "JSHandle", "ElementHandle", "Request", "Response", "Target", "CDPSession", "Coverage")
#: helpers of the test bench: they say where the test runs, they are not the client under test
BENCH = ("get_free_port", "current_platform")


def internal_names(tree) -> set:
    """The names a file imports from a module of pyppeteer that are not in its API."""
    return {alias.asname or alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and not node.level and (node.module or "").startswith("pyppeteer.")
            and node.module != "pyppeteer.errors"
            for alias in node.names if alias.name not in API_CLASSES + BENCH}


def host_outside(address: str):
    """The host of a URL outside the laboratory, under a name that can exist; None for every other text."""
    try:
        url = urllib.parse.urlsplit(address.strip())
        host = url.hostname
    except ValueError:
        return None
    if (url.scheme in SCHEMES and host and "{" not in host and host not in LAB_HOSTS
            and host.rstrip(".").rsplit(".", 1)[-1] not in RESERVED):
        return host
    return None


class Loaded(html.parser.HTMLParser):
    """The URLs a page loads by itself: `src` of any element, `href` of a `link`, `data` of an `object`."""

    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        self.urls += [value for name, value in attrs
                      if value and (name == "src" or (tag, name) in (("link", "href"), ("object", "data")))]


def loaded_by(page: pathlib.Path) -> list:
    reader = Loaded()
    if page.is_file():
        reader.feed(page.read_text(encoding="utf-8", errors="replace"))
    return reader.urls


def hosts_outside(function, static=None) -> list:
    """The hosts outside the laboratory in the URLs the body of a test holds, and in what the pages of `static` that the body names
    load by themselves. The docstring is not read."""
    body = function.body[1 if ast.get_docstring(function) is not None else 0:]
    texts = [node.value for statement in body for node in ast.walk(statement)
             if isinstance(node, ast.Constant) and isinstance(node.value, str)]
    if static is not None:
        texts += [url for text in texts if "static/" in text and text.endswith(".html")
                  for url in loaded_by(pathlib.Path(static) / text.split("static/", 1)[1])]
    return sorted({host for host in (host_outside(text) for text in texts if "://" in text) if host})


def _rule(function, internal, static=None):
    nodes = [n for statement in function.body for n in ast.walk(statement)]
    if any(isinstance(n, ast.Name) and n.id in internal for n in nodes):
        return "internal-name"
    for node in nodes:
        if isinstance(node, ast.Attribute) and node.attr.startswith("_") and not node.attr.startswith("__"):
            if not (isinstance(node.value, ast.Name) and node.value.id in ("self", "cls")):
                return "private-attribute"
    if (any(isinstance(n, ast.Constant) and n.value == "networkidle2" for n in nodes)
            and any(isinstance(n, ast.Attribute) and n.attr == "fromCache" for n in nodes)):
        return "cache-read-after-networkidle2"
    if hosts := hosts_outside(function, static):
        return "outside-laboratory: " + ", ".join(hosts)
    return None


def inapplicable(source: str, static=None) -> dict:
    """{`test` or `Class.test`: rule} of the tests of a file that a rule matches. "outside-laboratory" is followed by the hosts.
    `static` is the folder of the suite's pages; without it only the source is read."""
    tree = ast.parse(source)
    internal, found = internal_names(tree), {}

    def visit(body, prefix):
        for node in body:
            if isinstance(node, ast.ClassDef):
                visit(node.body, prefix + node.name + ".")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                if rule := _rule(node, internal, static):
                    found[prefix + node.name] = rule

    visit(tree.body, "")
    return found
