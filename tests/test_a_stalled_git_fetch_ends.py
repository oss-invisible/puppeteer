"""Every job that checks a repository out ends a git transfer that stands still or crawls.

actions/checkout tries a failed fetch again, but a fetch the server never answers, or answers very slowly, does not fail: it holds its job until the
time limit of the job. The two variables in an `env` block make git give such a transfer up (under LIMIT bytes a second for TIME seconds), and the
retry starts. What they say depends on the time limit of the job. In 5000 fetches measured on the runners, 14 crawled, 70 to 140 kB/s on average:

- a job of ten minutes or less would not survive one of those, so it gives up under 500 kB/s for 20 s;
- a longer job lets a slow fetch finish, and gives up only one that would not finish: under 50 kB/s for 60 s.

The `env` of the workflow says the second, and a short job says the first in its own `env`. One job cannot: `published-names` is fixed whole, the same
in every repository and with no `env`, by its own test, so while it is that job it keeps the limits of the workflow. A reusable workflow of another
repository runs with its own `env`, not the one of the workflow that calls it: the file it has at the commit we call is held in tests/pinned/ and
read here. A job fetches when it checks out, and when a step of its own clones or fetches. The shortest job that checks out must
hold the worst case: three attempts that all stand still, and its own work. A git command of a `run` step that fetches blobs by itself (a checkout
in a partial clone) is not tried again by anything, so its step tries it three times, and the third try ends only a transfer that stands still
(under 1000 B/s): a runner can be slower than 50 kB/s for a whole fetch, and three tries cut alike would end none.

The limits watch the transfer only: a connection that never gets through the handshake is not ended by them."""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from test_published_names_job import JOB as PINNED_WHOLE  # the job every repository has as it is, with no `env`

pytestmark = pytest.mark.unit

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
# (bytes a second, seconds) of a job whose time limit is SHORT_CEILING_MIN minutes or less, and of a longer one.
SHORT_CEILING_MIN = 10
SHORT = (500000, 20)
LONG = (50000, 60)
# actions/checkout (src/retry-helper.ts at the commits we pin): 3 attempts, a wait of 10 to 20 s before each of the last two.
WORST_STALLED_FETCH = 3 * LONG[1] + 2 * 20
# What is left for the job itself: the five-minute jobs that check out take 5 to 15 s.
OWN_WORK = 60
# a `run` step that asks a server for a repository by itself: a job fetches without actions/checkout too.
# The value of an option never starts with "-", so that no word can be read two ways.
BY_ITSELF = re.compile(r"\bgit\s+(?:-[cC]\s+[^-\s]\S*\s+|--(?:git-dir|work-tree)\s+[^-\s]\S*\s+|-\S+\s+)*(?:clone|fetch|pull|ls-remote|submodule\s+(?:add|update)|remote\s+update)\b")
# a job that calls a reusable workflow of another repository, at whatever ref it names
REMOTE_CALL = re.compile(r"""(?m)^    uses:[ \t]*['"]?(?!\./)([^@\s'"]+/\.github/workflows/[^@\s'"]+)@([^\s'"#]+)""")
# Each one we call is held here byte for byte, at the commit our jobs call, with its git blob id
# (`gh api "repos/<owner>/<repo>/contents/<path>?ref=<commit>" --jq .sha`): it moves with that pin.
VENDORED = Path(__file__).resolve().parent / "pinned"
REUSABLE = {
    "oss-invisible/core/.github/workflows/noreply-identity.yml": (
        "46815fde2e404c2c40e23403181e308727a850f4", "012409a7e9f500399d1aa42fa7b07d2d0219d04a", "core-noreply-identity.yml"),
    "oss-invisible/playwright/.github/workflows/linux-deps.yml": (
        "634951419f99e72bb7cf1d49fe105a8b38c938b5", "723acc23e2589f29c68edea6de47d3742cffe90c", "playwright-linux-deps.yml"),
}
# A checkout in a partial clone fetches the blobs it brings in, and nothing tries that fetch again.
PARTIAL = re.compile(r"(?m)^[^#\n]*\s--filter[= ]")
BRINGS_BLOBS = re.compile(r"(?m)^[^#\n]*\bgit\s+(?:-C\s+(?P<into>\S+)\s+|-c\s+\S+\s+|--\S+\s+)*(?:checkout|switch|reset|merge|sparse-checkout\s+(?:add|reapply))\b")
# a directory the job names to git and fetches whole: a checkout there brings in what that fetch already took
FETCHED = re.compile(r"(?m)^[^#\n]*\bgit\s+-C\s+(\S+)\s+(?:fetch|clone)\b(.*)$")
# the one line that lowers the limit for the third try of such a loop, and no other line says a limit in a step
PATIENT = re.compile(r"(?m)^[ \t]*if \[ \$attempt = 3 \]; then export GIT_HTTP_LOW_SPEED_LIMIT=1000; fi\n")
TRIED = re.compile(r"(?m)^[ \t]*for attempt in 1 2 3; do\n(?:" + PATIENT.pattern.removeprefix("(?m)^") + r")?[ \t]*git [^\n;|&]*&& break\n"
                   r"[ \t]*\[ \"\$attempt\" -lt 3 \] \|\| exit 1\n[ \t]*sleep \d+\n[ \t]*done$")


def every_workflow() -> dict:
    """{file name: text} of every workflow of this repository."""
    return {path.name: path.read_text(encoding="utf-8").replace("\r\n", "\n") for path in sorted(WORKFLOWS.glob("*.yml"))}


def jobs(text: str) -> dict:
    """{name: the lines of the job}; none in a text with no `jobs:`."""
    if "\njobs:\n" not in "\n" + text:
        return {}
    parts = re.split(r"(?m)^  ([A-Za-z0-9_-]+):[ \t]*(?:#.*)?\n", ("\n" + text).split("\njobs:\n", 1)[1])
    return dict(zip(parts[1::2], parts[2::2]))


def _checks_out(block: str) -> bool:
    return "actions/checkout@" in re.sub(r"(?m)^[ \t]*#.*$", "", block)


def _fetches(block: str) -> bool:
    """A job that asks a server for a repository: with actions/checkout, or with a git command of a step."""
    return _checks_out(block) or bool(BY_ITSELF.search(re.sub(r"(?m)^[ \t]*#.*$", "", block)))


def _top_env(text: str) -> str:
    """The lines of the `env:` block of the workflow itself, not of a job or of a step."""
    found = re.search(r"(?m)^env:[ \t]*(?:#.*)?\n((?:(?:[ \t]+.*|#.*)?\n)*)", text)
    return found.group(1) if found else ""


def _ceiling(block: str) -> int | None:
    """The shortest time limit in minutes a job can run under (360 where it says none), None where what it says has no number."""
    said = re.search(r"(?m)^    timeout-minutes:([^#\n]*)", block)
    minutes = [int(n) for n in re.findall(r"\d+", said.group(1))] if said else [360]
    return min(minutes) if minutes else None


def _set_limits(env: str) -> dict:
    return {name: int(value) for name, value in re.findall(r'(?m)^[ \t]+GIT_HTTP_LOW_SPEED_(LIMIT|TIME): "(\d+)"[ \t]*(?:#.*)?$', env)}


def _job_env(block: str) -> str:
    """The lines of the `env:` block of the job itself, not of one of its steps."""
    found = re.search(r"(?m)^    env:[ \t]*(?:#.*)?\n((?:(?:      .*)?\n)*)", block)
    return found.group(1) if found else ""


def limits_of(text: str, block: str) -> tuple:
    """The (bytes a second, seconds) git has in this job: what the job says, over what the workflow says."""
    said = {**_set_limits(_top_env(text)), **_set_limits(_job_env(block))}
    return said.get("LIMIT"), said.get("TIME")


def _pinned_whole(block: str) -> bool:
    lines = [line for line in block.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    return bool(PINNED_WHOLE.fullmatch("".join(line + "\n" for line in lines)))


def _is_short(block: str) -> bool:
    ceiling = _ceiling(block)
    return ceiling is not None and ceiling <= SHORT_CEILING_MIN and not _pinned_whole(block)


def wrong_limits(docs: dict) -> list:
    """`file / job` of every job that checks out without the limits of its time limit."""
    out = []
    for name, text in docs.items():
        for job, block in jobs(text).items():
            if _fetches(block) and (_ceiling(block) is None or limits_of(text, block) != (SHORT if _is_short(block) else LONG)):
                out.append("%s / %s" % (name, job))
    return sorted(out)


def set_elsewhere(docs: dict) -> list:
    """The workflows that set a limit outside the `env` of the workflow and of its jobs: a step or a command would undo what the test reads. The
    line that makes the third try of a loop of retries patient is not one."""
    out = []
    for name, text in docs.items():
        text = TRIED.sub(lambda loop: PATIENT.sub("", loop.group(0)), text)
        said = len(re.findall("GIT_HTTP_LOW_SPEED_", re.sub(r"(?m)^[ \t]*#.*$", "", text)))
        read = len(_set_limits(_top_env(text))) + sum(len(_set_limits(_job_env(block))) for block in jobs(text).values())
        if said != read:
            out.append(name)
    return sorted(out)


def test_every_job_that_checks_out_ends_a_stalled_fetch():
    docs = every_workflow()
    ceilings = [_ceiling(block) for text in docs.values() for block in jobs(text).values() if _fetches(block)]
    assert min(ceilings) <= SHORT_CEILING_MIN < max(ceilings), "both kinds of job are there to be read"
    assert wrong_limits(docs) == []
    assert set_elsewhere(docs) == []


def test_a_job_with_the_limits_of_another_time_limit_is_named():
    def env(indent, limits):
        return "%senv:\n" % indent + "".join('%s  GIT_HTTP_LOW_SPEED_%s: "%d"\n' % (indent, key, value) for key, value in zip(("LIMIT", "TIME"), limits))

    def job(name, minutes, limits=None):
        said = "  %s:\n" % name + ("    timeout-minutes: %s\n" % minutes if minutes else "")
        return said + (env("    ", limits) if limits else "") + "    steps:\n      - uses: actions/checkout@0000\n"

    docs = {"w.yml": "on: push\n" + env("", LONG) + "jobs:\n" + job("short", 5, SHORT) + job("short-as-long", 5) + job("ten", 10, SHORT)
                     + job("eleven", 11) + job("long-as-short", 30, SHORT) + job("none", None)
                     + job("either", "${{ inputs.x && 95 || 5 }}", SHORT) + job("unread", "${{ matrix.m }}"),
            "bare.yml": "on: push\njobs:\n" + job("long", 30) + job("short", 5, SHORT)}
    assert wrong_limits(docs) == ["bare.yml / long", "w.yml / long-as-short", "w.yml / short-as-long", "w.yml / unread"]
    assert set_elsewhere(docs) == []
    assert set_elsewhere({"w.yml": docs["w.yml"] + "      - run: export GIT_HTTP_LOW_SPEED_LIMIT=0\n"}) == ["w.yml"]
    pinned = ("  names:\n    runs-on: ubuntu-latest\n    timeout-minutes: 5\n    permissions:\n      contents: read\n      pull-requests: read\n"
              "    steps:\n      - uses: actions/checkout@%s\n        with:\n          fetch-depth: 0\n          persist-credentials: false\n"
              "      - uses: oss-invisible/core/.github/actions/published-names@%s\n        with:\n          key: ${{ secrets.INVISIBLE_NAMES_KEY }}\n"
              % ("0" * 40, "1" * 40))
    head = "on: push\n" + env("", LONG) + "jobs:\n"
    assert wrong_limits({"p.yml": head + pinned}) == []
    # with one step more it is not the job that is fixed, and its time limit decides again
    assert wrong_limits({"p.yml": head + pinned + "      - run: echo\n"}) == ["p.yml / names"]


def tried_once(docs: dict) -> list:
    """`file / job` of every job with a command that fetches blobs after a partial fetch and is not tried three times, red after the third."""
    out = []
    for name, text in docs.items():
        for job, block in jobs(text).items():
            partial = PARTIAL.search(block)
            if not partial:
                continue
            fetched = FETCHED.findall(block)
            whole = {into for into, _ in fetched} - {into for into, rest in fetched if "--filter" in rest}
            if any(command["into"] not in whole for command in BRINGS_BLOBS.finditer(TRIED.sub("", block[partial.end():]))):
                out.append("%s / %s" % (name, job))
    return sorted(out)


def unpatient(docs: dict) -> list:
    """`file / job` of every job with a loop of retries whose third try cuts a slow transfer like the first two."""
    out = []
    for name, text in docs.items():
        for job, block in jobs(text).items():
            if any(not PATIENT.search(loop) for loop in TRIED.findall(block)):
                out.append("%s / %s" % (name, job))
    return sorted(out)


def test_a_step_that_fetches_blobs_by_itself_is_tried_three_times():
    docs = every_workflow()
    partial = [block for text in docs.values() for block in jobs(text).values() if PARTIAL.search(block)]
    assert partial, "no step fetches a partial clone: this test reads nothing"
    assert tried_once(docs) == []


def test_a_step_that_fetches_blobs_once_is_named():
    loop = ('          for attempt in 1 2 3; do\n            git checkout -q FETCH_HEAD && break\n            [ "$attempt" -lt 3 ] || exit 1\n'
            "            sleep 15\n          done\n")

    def doc(after: str) -> str:
        return "on: push\njobs:\n  a:\n    steps:\n      - run: |\n          git fetch --filter=blob:none origin x\n" + after

    docs = {"once.yml": doc("          git checkout -q FETCH_HEAD\n"),
            "tried.yml": doc(loop),
            "green-after-three.yml": doc(loop.replace('            [ "$attempt" -lt 3 ] || exit 1\n', "")),
            "after-the-loop.yml": doc(loop + "          git -C x sparse-checkout add y\n"),
            "in-a-later-step.yml": doc(loop) + "      - run: git reset --hard FETCH_HEAD\n",
            "into-it-by-name.yml": doc(loop) + "      - run: git -C x checkout -q y\n",
            "into-another-fetched-whole.yml": doc(loop) + "      - run: |\n          git -C y fetch -q origin z\n          git -C y checkout -q z\n",
            "into-another-fetched-in-part.yml": doc(loop) + "      - run: |\n          git -C y fetch -q --filter=tree:0 origin z\n          git -C y checkout -q z\n",
            "whole-clone.yml": "on: push\njobs:\n  a:\n    steps:\n      - run: git checkout -q FETCH_HEAD\n"}
    assert tried_once(docs) == ["after-the-loop.yml / a", "green-after-three.yml / a", "in-a-later-step.yml / a",
                                "into-another-fetched-in-part.yml / a", "into-it-by-name.yml / a", "once.yml / a"]


def test_the_third_try_waits_for_a_slow_transfer():
    docs = every_workflow()
    assert any(TRIED.search(block) for text in docs.values() for block in jobs(text).values()), "no loop to read"
    assert unpatient(docs) == []


def test_a_third_try_that_cuts_a_slow_transfer_is_named():
    third = "            if [ $attempt = 3 ]; then export GIT_HTTP_LOW_SPEED_LIMIT=1000; fi\n"

    def doc(first: str, after: str = "") -> str:
        return ("on: push\njobs:\n  a:\n    steps:\n      - run: |\n          for attempt in 1 2 3; do\n%s"
                '            git checkout -q FETCH_HEAD && break\n            [ "$attempt" -lt 3 ] || exit 1\n'
                "            sleep 15\n          done\n%s" % (first, after))

    docs = {"patient.yml": doc(third), "cuts.yml": doc(""), "every-try.yml": doc("            export GIT_HTTP_LOW_SPEED_LIMIT=1000\n"),
            "outside.yml": doc(third, "          export GIT_HTTP_LOW_SPEED_LIMIT=1000\n")}
    assert unpatient(docs) == ["cuts.yml / a"]
    # a loop with another line in it is not the loop the test knows: what it says is named, and so is a limit said outside the loop
    assert set_elsewhere(docs) == ["every-try.yml", "outside.yml"]


def unbounded(docs: dict) -> list:
    """The workflows that fetch a repository and whose own `env` does not say the limits of a long job."""
    return sorted(name for name, text in docs.items() if _fetches(text) and _set_limits(_top_env(text)) != {"LIMIT": LONG[0], "TIME": LONG[1]})


def called_elsewhere(docs: dict) -> list:
    """(`owner/repo/.github/workflows/x.yml`, ref) of every call a job makes of a reusable workflow of another repository."""
    return sorted({found for text in docs.values() for found in REMOTE_CALL.findall(text)})


def held_copies(reusable: dict, vendored: Path) -> dict:
    """{target: (commit, text)} of the copies that are here and byte for byte the file of their blob id."""
    out = {}
    for target, (commit, blob, copy) in reusable.items():
        if not (vendored / copy).is_file():
            continue
        data = (vendored / copy).read_bytes().replace(b"\r\n", b"\n")
        if hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest() == blob:
            out[target] = (commit, data.decode("utf-8"))
    return out


def unbounded_elsewhere(docs: dict, copies: dict) -> list:
    """The reusable workflows of another repository we call whose file, at the ref we call, is not held here or leaves a stalled fetch alone.
    `copies` is {target: (commit of the copy, its text)}."""
    return sorted({target for target, ref in called_elsewhere(docs)
                   if target not in copies or copies[target][0] != ref or unbounded({target: copies[target][1]})})


def test_every_workflow_of_another_repository_that_checks_out_for_us_ends_a_stalled_fetch():
    docs = every_workflow()
    copies = held_copies(REUSABLE, VENDORED)
    assert called_elsewhere(docs), "no reusable workflow of another repository is called: this test reads nothing"
    assert unbounded_elsewhere(docs, copies) == [], "not held in tests/pinned/ at the commit we call, or a stalled fetch is left alone"
    assert sorted(copies) == sorted(REUSABLE), "a copy in tests/pinned/ is not the file of its blob id: copy it again byte for byte"
    assert all(_fetches(text) for _commit, text in copies.values()), "a copy that fetches nothing: this test reads nothing of it"


def test_a_called_workflow_without_the_limits_is_named(tmp_path):
    sha, other = "a" * 40, "b" * 40
    job = "jobs:\n  a:\n    steps:\n      - uses: actions/checkout@0000\n"
    step = "jobs:\n  a:\n    steps:\n      - run: git fetch origin main\n"
    limits = 'env:\n  GIT_HTTP_LOW_SPEED_LIMIT: "%d"\n  GIT_HTTP_LOW_SPEED_TIME: "%d"\n' % LONG
    call = "jobs:\n  a:\n    uses: o/r/.github/workflows/%s.yml@%s\n"
    docs = {name + ".yml": call % (name, ref) for name, ref in (("bare", sha), ("bound", sha), ("by-step", sha), ("stale", other),
                                                                ("unheld", sha), ("a-tag", "main"))}
    # the same workflow called a second time at another commit
    docs.update({"twice.yml": call % ("twice", sha), "twice-again.yml": call % ("twice", other)})
    at = "o/r/.github/workflows/%s.yml"
    copies = {at % "bare": (sha, job), at % "bound": (sha, limits + job), at % "by-step": (sha, step), at % "stale": (sha, limits + job),
              at % "a-tag": (sha, limits + job), at % "twice": (sha, limits + job)}
    assert unbounded_elsewhere(docs, copies) == [at % name for name in ("a-tag", "bare", "by-step", "stale", "twice", "unheld")]
    data = (limits + job).encode("utf-8")
    blob = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
    (tmp_path / "copy.yml").write_bytes(data)
    (tmp_path / "edited.yml").write_bytes(data + b"# edited by hand\n")
    held = held_copies({name: (sha, blob, name + ".yml") for name in ("copy", "edited", "gone")}, tmp_path)
    assert held == {"copy": (sha, limits + job)}


def test_a_job_that_fetches_in_a_step_without_a_checkout_is_named():
    def doc(step: str) -> str:
        return "on: push\njobs:\n  a:\n    timeout-minutes: 4\n    steps:\n      - run: %s\n" % step

    docs = {"clone.yml": doc("git clone https://example.invalid/r.git r"), "fetch.yml": doc("git -C r fetch -q origin main"),
            "options.yml": doc("git -c core.askPass=true --git-dir r/.git fetch origin"),
            "comment.yml": "on: push\njobs:\n  a:\n    steps:\n      # git fetch\n      - run: git log -1\n",
            "local.yml": doc("git commit -qm x")}
    named = ["clone.yml / a", "fetch.yml / a", "options.yml / a"]
    assert wrong_limits(docs) == named
    assert too_short(docs) == named
    assert unbounded(docs) == ["clone.yml", "fetch.yml", "options.yml"]


def _pkt(line: str) -> bytes:
    return b"%04x" % (len(line) + 4) + line.encode("ascii")


def _crawl(rate: int, stop: threading.Event) -> ThreadingHTTPServer:
    """A git server that answers at once and then sends `rate` bytes a second until `stop` is set."""
    class Crawl(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/x-git-upload-pack-advertisement")
            self.end_headers()
            started, sent, ref = time.monotonic(), 0, 0
            held = _pkt("# service=git-upload-pack\n") + b"0000"  # an advertisement of refs that never ends, well formed all along
            while not stop.wait(0.05):
                due = int((time.monotonic() - started) * rate) - sent
                while len(held) < due:
                    held += _pkt("%040x refs/heads/b%07d\n" % (ref + 1, ref))
                    ref += 1
                try:
                    self.wfile.write(held[:due])
                except OSError:
                    return
                held, sent = held[due:], sent + due

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Crawl)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def a_job_that_checks_out(docs: dict, short: bool) -> tuple:
    """The (text of the workflow, lines of the job) of one job of that kind."""
    return next((text, block) for text in docs.values() for block in jobs(text).values()
                if _fetches(block) and not _pinned_whole(block) and _is_short(block) is short)


@pytest.mark.timeout(120)
@pytest.mark.parametrize("short, rate, given_up", [
    (True, 100_000, True),
    (False, 24_000, True),
    (False, 100_000, False),
], ids=["short-job-100k", "long-job-24k", "long-job-keeps-100k"])
def test_git_ends_a_crawl_under_the_limit_of_its_job(tmp_path, short, rate, given_up):
    limit, _seconds = limits_of(*a_job_that_checks_out(every_workflow(), short))
    assert limit is not None, "the job sets no limit"
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and not k.lower().endswith("_proxy")}
    # The seconds are cut to 3 so that the test does not wait: what is tried here is the speed; the seconds are asserted above.
    env.update(GIT_HTTP_LOW_SPEED_LIMIT=str(limit), GIT_HTTP_LOW_SPEED_TIME="3", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT="0", NO_PROXY="127.0.0.1")
    stop = threading.Event()
    server = _crawl(rate, stop)
    git = subprocess.Popen(["git", "ls-remote", "http://127.0.0.1:%d/r.git" % server.server_address[1]], cwd=tmp_path, env=env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    try:
        try:
            git.wait(timeout=30 if given_up else 12)
            ended = True
        except subprocess.TimeoutExpired:
            ended = False
    finally:
        stop.set()  # the server closes, so git and the helper it started end by themselves
        said = git.communicate(timeout=30)[1]
        server.shutdown()
        server.server_close()
    assert ended is given_up, said
    assert ("too slow" in said) is given_up, said


def too_short(docs: dict) -> list:
    """`file / job` of every job that checks out and whose time limit cannot hold a fetch that stands still at every attempt, and its own work."""
    out = []
    for name, text in docs.items():
        for job, block in jobs(text).items():
            if _fetches(block) and (_ceiling(block) is None or _ceiling(block) * 60 < WORST_STALLED_FETCH + OWN_WORK):
                out.append("%s / %s" % (name, job))
    return sorted(out)


def test_every_job_that_checks_out_holds_a_fetch_that_stands_still_at_every_attempt():
    docs = every_workflow()
    docs.update({target: text for target, (_commit, text) in held_copies(REUSABLE, VENDORED).items()})
    assert too_short(docs) == []


def test_a_job_too_short_for_a_stalled_fetch_is_named():
    steps = "    steps:\n      - uses: actions/checkout@0000\n"
    docs = {"w.yml": "on: push\njobs:\n  four:\n    timeout-minutes: 4\n" + steps + "  five:\n    timeout-minutes: 5\n" + steps
                     + "  either:\n    timeout-minutes: ${{ inputs.x && 95 || 3 }}\n" + steps + "  unread:\n    timeout-minutes: ${{ matrix.m }}\n"
                     + steps + "  none:\n" + steps + "  no-checkout:\n    timeout-minutes: 1\n    steps:\n      - run: \"true\"\n"}
    assert too_short(docs) == ["w.yml / either", "w.yml / four", "w.yml / unread"]
