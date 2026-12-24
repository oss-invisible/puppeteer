"""`-p plugin_port`, on both sides: the port the suite asks for is already listening when the suite gets it.

`tests/base.py` of the suite asks `get_free_port()` for a number and opens its server on it afterwards. pyppeteer's own function binds a
socket on the loopback address, reads the number and closes it, and tornado then binds it on every address: whatever takes the port in
between, or holds it on another address (the source port of an outgoing connection), ends the whole class with `Address already in use`.
Here the socket is bound at port 0 on every address of both families, listens from that moment, and `Application.listen` of that port
serves on it. No file of the suite is changed and nothing is tried again.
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


def serve_on_held(application, server) -> None:
    """Make `application.listen(port)` serve on the socket of a port of `free_port`, and leave every other port as it was."""
    original = application.listen

    def listen(self, port, address="", **kwargs):
        sock = _held.pop(port, None)
        if sock is None:
            return original(self, port, address, **kwargs)
        serving = server(self, **kwargs)
        serving.add_sockets([sock])
        return serving

    application.listen = listen


def pytest_configure(config):
    from tornado.httpserver import HTTPServer
    from tornado.web import Application

    importlib.import_module("pyppeteer.util").get_free_port = free_port
    serve_on_held(Application, HTTPServer)
