"""scripts/ci_index_wait.py against a fake simple index on localhost."""
from __future__ import annotations

import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("ci_index_wait", ROOT / "scripts" / "ci_index_wait.py")
wait_script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wait_script)


@pytest.fixture
def index():
    """`/simple/<name>/` that lists 79.1.0 from the `arrives`-th request on."""
    state = {"arrives": 3, "requests": []}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            state["requests"].append((self.path, self.headers["Accept"]))
            late = len(state["requests"]) >= state["arrives"]
            body = json.dumps({"versions": ["78.0.0", "79.1.0"] if late else ["78.0.0"]}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state["url"] = "http://127.0.0.1:%d/simple" % server.server_address[1]
    yield state
    server.shutdown()
    server.server_close()


def test_it_waits_until_the_third_answer_lists_the_version(index, monkeypatch):
    monkeypatch.setenv("INDEX_URL", index["url"])
    assert wait_script.main(["invisible_core==79.1.0", "--pause", "0"]) == 0
    assert [path for path, _ in index["requests"]] == ["/simple/invisible-core/"] * 3
    assert index["requests"][0][1] == "application/vnd.pypi.simple.v1+json"


def test_a_version_that_never_arrives_is_red_and_named(index, monkeypatch, capsys):
    monkeypatch.setenv("INDEX_URL", index["url"])
    index["arrives"] = 10**9
    assert wait_script.main(["invisible-core==79.1.0", "--seconds", "0.2", "--pause", "0.05"]) == 1
    assert "does not list invisible-core 79.1.0" in capsys.readouterr().err
    assert len(index["requests"]) > 1


def test_the_targets_come_from_pyproject(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "invisible-x"\nversion = "79.2.0"\ndependencies = ["invisible_core==79.93.0", "selenium>=4"]\n',
        encoding="utf-8")
    assert wait_script.wanted(tmp_path, True, True) == [("invisible-x", "79.2.0"), ("invisible_core", "79.93.0")]
