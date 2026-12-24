"""`-p plugin_port`, on both sides: the server of the suite. Its port is already listening when the suite gets it, and its pages load
nothing from a real site.

`tests/base.py` of the suite asks `get_free_port()` for a number and opens its server on it afterwards. pyppeteer's own function binds a
socket on the loopback address, reads the number and closes it, and tornado then binds it on every address: whatever takes the port in
between, or holds it on another address (the source port of an outgoing connection), ends the whole class with `Address already in use`.
Here the socket is bound at port 0 on every address of both families, listens from that moment, and `Application.listen` of that port
serves on it. No file of the suite is changed and nothing is tried again.

static/frame-204.html of the suite frames http://httpstat.us/204, a real site that gave no answer in 5 of 60 loads (run 51559246697),
so the load event the test waits for never came. The server answers that page with the same frame on its own other loopback name (the
frame stays on another site, as it was) and the frame with 204, to both clients.
"""
import importlib
import socket

#: the listening sockets handed out and not yet served, by port
_held = {}


def free_port() -> int:
    sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        # Windows lets another socket bind an IPv4 address under this one without it
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    sock.bind(("::", 0))
    sock.listen(128)
    sock.setblocking(False)
    port = sock.getsockname()[1]
    _held[port] = sock
    return port


def add_local_pages(application) -> None:
    """Answer static/frame-204.html of the suite, and its frame, before the handlers the application was built with."""
    from tornado.web import RequestHandler

    class Frame204(RequestHandler):
        def get(self):
            host, _, port = self.request.host.rpartition(":")
            other = "127.0.0.1" if host == "localhost" else "localhost"
            self.write(f'<iframe src="http://{other}:{port}/answers-204"></iframe>')

    class Answers204(RequestHandler):
        def get(self):
            self.set_status(204)

    application.add_handlers(r".*", [(r"/static/frame-204\.html", Frame204), (r"/answers-204", Answers204)])


def serve_on_held(application, server, prepare=None) -> None:
    """Make `application.listen(port)` serve on the socket of a port of `free_port`, and leave every other port as it was."""
    original = application.listen

    def listen(self, port, address="", **kwargs):
        sock = _held.pop(port, None)
        if sock is None:
            return original(self, port, address, **kwargs)
        if prepare is not None:
            prepare(self)
        serving = server(self, **kwargs)
        serving.add_sockets([sock])
        return serving

    application.listen = listen


def pytest_configure(config):
    from tornado.httpserver import HTTPServer
    from tornado.web import Application

    importlib.import_module("pyppeteer.util").get_free_port = free_port
    serve_on_held(Application, HTTPServer, add_local_pages)
