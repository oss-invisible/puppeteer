"""The port the official suite opens its server on is taken from the moment the suite gets it (official_suite/plugin_port.py)."""
import os
import subprocess
import sys
from pathlib import Path

BENCH = Path(__file__).resolve().parents[1] / "official_suite"
sys.path.insert(0, str(BENCH))
import plugin_port  # noqa: E402
import run  # noqa: E402

# What the suite does, on our side: it imports the helper and gets a number; here another socket then asks for the same one.
ASK_AND_STEAL = """
import socket, plugin_ours
from pyppeteer.util import get_free_port
port = get_free_port()
other = socket.socket()
try:
    other.bind(("0.0.0.0", port))
    other.listen(1)
except OSError:
    print("taken")
else:
    print("free for anyone")
"""


def test_nobody_takes_a_port_between_the_helper_and_the_server():
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(BENCH), *filter(None, [os.environ.get("PYTHONPATH")])]))
    got = subprocess.run([sys.executable, "-c", ASK_AND_STEAL], env=env, capture_output=True, text=True)
    assert got.stdout.strip() == "taken", got.stderr


class Application:
    def listen(self, port, address="", **kwargs):
        return ("as before", port, address)


class Server:
    def __init__(self, application):
        self.sockets = []

    def add_sockets(self, sockets):
        self.sockets += sockets


def test_the_server_serves_on_the_socket_that_holds_the_port():
    class Served(Application):
        pass

    plugin_port.serve_on_held(Served, Server)
    port = plugin_port.free_port()
    serving = Served().listen(port)
    assert [sock.getsockname()[1] for sock in serving.sockets] == [port]
    for sock in serving.sockets:
        sock.close()
    # a port the helper did not give is opened as tornado opens it
    assert Served().listen(9000) == ("as before", 9000, "")


# The page of the suite that frames a real site, asked of a server built as the suite builds its own (a static folder under /static/).
ASK_THE_204_FRAME = """
import asyncio, re, sys
import plugin_port
from tornado.httpclient import AsyncHTTPClient
from tornado.httpserver import HTTPServer
from tornado.web import Application

async def main():
    app = Application(static_path=sys.argv[1])
    plugin_port.serve_on_held(Application, HTTPServer, plugin_port.add_local_pages)
    port = plugin_port.free_port()
    server = app.listen(port)
    client = AsyncHTTPClient()
    for name in ("localhost", "127.0.0.1"):
        page = (await client.fetch(f"http://{name}:{port}/static/frame-204.html")).body.decode()
        frame = re.fullmatch(r'<iframe src="(http://([^:]+):%d/answers-204)"></iframe>' % port, page)
        print(frame[2], (await client.fetch(frame[1])).code)
    server.stop()

asyncio.run(main())
"""


def test_the_204_frame_of_the_suite_is_answered_by_its_own_server_and_stays_on_another_site(tmp_path):
    (tmp_path / "frame-204.html").write_text('<iframe src="http://httpstat.us/204"></iframe>', encoding="utf-8")
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(BENCH), *filter(None, [os.environ.get("PYTHONPATH")])]))
    got = subprocess.run([sys.executable, "-c", ASK_THE_204_FRAME, str(tmp_path)], env=env, capture_output=True, text=True, timeout=60)
    assert got.stdout.split() == ["127.0.0.1", "204", "localhost", "204"], got.stderr


def test_both_sides_load_the_port_of_the_bench():
    assert "plugin_port" in run.plugins("stock")
    assert "plugin_port" in run.plugins("ours") and "plugin_ours" not in run.plugins("stock")
