"""Diagnostic only, never merged: does a reload ask the service worker for the stylesheet because a pref changes mid-session?

`swprefs.py <A|B|C|D1|D2> <stock firefox>`, headless, no automation. A: a new profile. B: the second start of a profile
that already ran 60 s and was closed normally. C: a new profile with the two prefs on from birth. D1/D2: a new profile with
studies and rollouts off, one of the two prefs turned on (default branch) between the first visit and the first reload.
An autoconfig file in the installation logs the two prefs with their time, turns one on and quits the browser."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

import swcache
from swcache import RECORD, RELOADS

HAPPY = "network.http.happy_eyeballs_enabled"
DICT = "network.http.dictionaries.enable"
CFG = r'''// swc
var swcTimers = [];
(function () {
  const env = Services.env;
  const log = env.get("SWC_PREFLOG");
  if (!log) return;
  const names = ["%s", "%s"];
  const file = path => {
    const f = Cc["@mozilla.org/file/local;1"].createInstance(Ci.nsIFile);
    f.initWithPath(path);
    return f;
  };
  const note = (what, name) => {
    let value = null;
    try { value = Services.prefs.getBoolPref(name); } catch (e) {}
    const line = JSON.stringify([Date.now(), what, name, value]) + "\n";
    const s = Cc["@mozilla.org/network/file-output-stream;1"].createInstance(Ci.nsIFileOutputStream);
    s.init(file(log), 0x02 | 0x08 | 0x10, 0o644, 0);
    s.write(line, line.length);
    s.close();
  };
  const timer = (fn, ms, type) => {
    const t = Cc["@mozilla.org/timer;1"].createInstance(Ci.nsITimer);
    t.initWithCallback({ notify: fn }, ms, type);
    swcTimers.push(t);
  };
  for (const name of names) {
    note("start", name);
    Services.prefs.addObserver(name, () => note("change", name));
  }
  const quit = () => Services.startup.quit(Ci.nsIAppStartup.eAttemptQuit);
  if (env.get("SWC_QUIT_AFTER")) timer(quit, Number(env.get("SWC_QUIT_AFTER")), Ci.nsITimer.TYPE_ONE_SHOT);
  let turned = false;
  timer(() => {
    const on = env.get("SWC_TURN_ON");
    if (on && !turned && file(log + ".on").exists()) {
      turned = true;
      Services.prefs.getDefaultBranch("").setBoolPref(on, true);
    }
    if (file(log + ".quit").exists()) quit();
  }, 50, Ci.nsITimer.TYPE_REPEATING_SLACK);
})();
''' % (HAPPY, DICT)

TIMES = {"page": None, "reports": []}


def install(firefox):
    root = os.path.dirname(os.path.abspath(firefox))
    os.makedirs(os.path.join(root, "defaults", "pref"), exist_ok=True)
    with open(os.path.join(root, "defaults", "pref", "autoconfig.js"), "w", newline="\n") as f:
        f.write('pref("general.config.filename", "mozilla.cfg");\npref("general.config.obscure_value", 0);\n')
    with open(os.path.join(root, "mozilla.cfg"), "w", newline="\n") as f:
        f.write(CFG)


def start(firefox, profile, log, url, extra):
    env = dict(os.environ, SWC_PREFLOG=log, **extra)
    argv = [firefox, "--no-remote", "--profile", profile, "--headless"]
    if os.name == "nt":
        argv.append("--wait-for-browser")
    return subprocess.Popen(argv + [url], start_new_session=True, env=env)


def stop(p):
    """True when the browser closed by itself (a normal quit)."""
    try:
        p.wait(40)
        return True
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], check=False, capture_output=True)
        else:
            os.killpg(p.pid, 9)
        return False


def events(log):
    try:
        with open(log, encoding="utf-8") as f:
            return [json.loads(x) for x in f if x.strip()]
    except OSError:
        return []


def enrollments(profile):
    try:
        with open(os.path.join(profile, "ExperimentStoreData.json"), encoding="utf-8") as f:
            return [[slug, (e.get("branch") or {}).get("slug"), bool(e.get("isRollout")), e.get("active")]
                    for slug, e in json.load(f).items()]
    except OSError:
        return None


def main():
    arm, firefox = sys.argv[1], sys.argv[2]
    install(firefox)
    root = tempfile.mkdtemp()
    for file, text in (("sw.html", swcache.SW_HTML), ("sw.js", swcache.SW_JS), ("style.css", swcache.STYLE)):
        with open(os.path.join(root, file), "w", newline="\n") as f:
            f.write(text)
        os.utime(os.path.join(root, file), (swcache.OLD, swcache.OLD))
    profile = tempfile.mkdtemp()
    log = os.path.join(tempfile.mkdtemp(), "prefs.log")
    prefs = dict(swcache.STOCK_PREFS)
    if arm == "C":
        prefs.update({HAPPY: "true", DICT: "true"})
    if arm.startswith("D"):
        prefs.update({"app.normandy.enabled": "false", "app.shield.optoutstudies.enabled": "false",
                      "nimbus.rollouts.enabled": "false"})
    with open(os.path.join(profile, "user.js"), "w") as f:
        f.write("".join('user_pref("%s", %s);\n' % kv for kv in prefs.items()))
    turn = {"D1": HAPPY, "D2": DICT}.get(arm)
    first = None
    if arm == "B":
        p = start(firefox, profile, log + ".first", "about:blank", {"SWC_QUIT_AFTER": "60000"})
        time.sleep(60)
        first = {"closed": stop(p), "events": [e[1:] for e in events(log + ".first")], "enrollments": enrollments(profile)}

    prepare, get = swcache.Static.prepare, swcache.Note.get

    def timed_prepare(handler):
        if TIMES["page"] is None and handler.request.path.endswith("sw.html"):
            TIMES["page"] = time.time() * 1000
        prepare(handler)

    def timed_get(handler, what):
        if what == "perf":
            TIMES["reports"].append(time.time() * 1000)
            if turn and len(TIMES["reports"]) == 1:
                open(log + ".on", "w").close()
                until = time.time() + 5
                while time.time() < until and not any(e[1] == "change" for e in events(log)):
                    time.sleep(0.05)
        get(handler, what)

    swcache.Static.prepare, swcache.Note.get = timed_prepare, timed_get
    url = swcache.serve(root)
    p = start(firefox, profile, log, url, {"SWC_TURN_ON": turn} if turn else {})
    finished = RECORD.done.wait(150)
    time.sleep(10)
    open(log + ".quit", "w").close()
    closed = stop(p)
    rounds = RECORD.rounds[:RELOADS + 1]
    reloads = [r["worker"].count("style.css") for r in rounds[1:]]
    t0 = TIMES["page"] or 0
    logged = events(log)
    print("SWCEXP " + json.dumps({
        "os": os.name, "arm": arm, "rep": os.environ.get("SWC_ARM"), "done": bool(finished), "closed": closed,
        "asked": any(reloads), "reloads": reloads,
        "server_reloads": [sum(x[0] == "style.css" for x in r["server"]) for r in rounds[1:]],
        "prefs_ms": [[round(e[0] - t0), e[1], e[2].rsplit(".", 2)[-2], e[3]] for e in logged],
        "reports_ms": [round(t - t0) for t in TIMES["reports"]],
        "enrollments": enrollments(profile), "first_start": first}))
    assert finished, "the page did not finish its reloads"
    assert logged, "the autoconfig file did not run"


if __name__ == "__main__":
    main()
