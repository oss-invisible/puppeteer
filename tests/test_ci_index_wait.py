"""scripts/ci_index_wait.py against a fake simple index on localhost, asked by the real pip."""
from __future__ import annotations

import importlib.util
import io
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("ci_index_wait", ROOT / "scripts" / "ci_index_wait.py")
wait_script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wait_script)


def wheel(version: str) -> str:
    return "invisible_core-%s-py3-none-any.whl" % version


def wheel_bytes(version: str) -> bytes:
    info = "invisible_core-%s.dist-info" % version
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(info + "/METADATA", "Metadata-Version: 2.1\nName: invisible-core\nVersion: %s\n" % version)
        archive.writestr(info + "/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        archive.writestr(info + "/RECORD", "")
    return buffer.getvalue()


@pytest.fixture
def index():
    """A simple index of invisible-core. `lists` says, one page request after the other, whether 79.1.0 is on the page; the last
    answer repeats."""
    state = {"lists": [True], "pages": []}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/files/"):
                body, kind = wheel_bytes(self.path.split("-")[1]), "application/octet-stream"
            else:
                state["pages"].append((self.path, self.headers["User-Agent"]))
                here = state["lists"][min(len(state["pages"]), len(state["lists"])) - 1]
                versions = ["78.0.0", "79.1.0"] if here else ["78.0.0"]
                body = "".join('<a href="/files/%s">%s</a>' % (wheel(v), wheel(v)) for v in versions).encode()
                kind = "text/html"
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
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


def test_it_waits_until_pip_resolves_the_version_three_rounds_in_a_row(index, monkeypatch):
    monkeypatch.setenv("INDEX_URL", index["url"])
    index["lists"] = [False, False, True]
    assert wait_script.main(["invisible_core==79.1.0", "--pause", "0", "--seconds", "60"]) == 0
    assert [path for path, _ in index["pages"]] == ["/simple/invisible-core/"] * 5
    assert all(agent.startswith("pip/") for _, agent in index["pages"])


def test_a_version_one_request_sees_and_the_next_does_not_starts_the_count_again(index, monkeypatch):
    monkeypatch.setenv("INDEX_URL", index["url"])
    index["lists"] = [True, False, True]
    assert wait_script.main(["invisible-core==79.1.0", "--pause", "0", "--seconds", "60"]) == 0
    assert len(index["pages"]) == 5


def test_a_version_that_never_arrives_is_red_and_named(monkeypatch, capsys):
    asked = []
    monkeypatch.setattr(wait_script, "refused", lambda index, name, version: asked.append(name) or "no matching distribution")
    assert wait_script.main(["invisible-core==79.1.0", "--seconds", "0.2", "--pause", "0.05"]) == 1
    assert "does not list invisible-core 79.1.0" in capsys.readouterr().err
    assert len(asked) > 1


def test_the_targets_come_from_pyproject(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "invisible-x"\nversion = "79.2.0"\ndependencies = ["invisible_core==79.93.0", "selenium>=4"]\n',
        encoding="utf-8")
    assert wait_script.wanted(tmp_path, True, True) == [("invisible-x", "79.2.0"), ("invisible_core", "79.93.0")]
