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


def test_both_sides_load_the_port_of_the_bench():
    assert "plugin_port" in run.plugins("stock")
    assert "plugin_port" in run.plugins("ours") and "plugin_ours" not in run.plugins("stock")
