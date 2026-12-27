"""Writes the commit of the core whose engine-candidate action this repository calls, in the one place that names it:

    python scripts/pin_engine_candidate.py <the 40 hex of a commit of oss-invisible/core>
"""
import re
import sys
from pathlib import Path

ACTION = Path(__file__).resolve().parents[1] / ".github" / "actions" / "engine-candidate" / "action.yml"

if len(sys.argv) != 2 or not re.fullmatch(r"[0-9a-f]{40}", sys.argv[1]):
    sys.exit("usage: python scripts/pin_engine_candidate.py <the 40 hex of a commit of oss-invisible/core>")
text, count = re.subn(rb"(actions/engine-candidate@)[0-9a-f]{40}", rb"\g<1>" + sys.argv[1].encode(), ACTION.read_bytes())
if count != 1:
    sys.exit("FAIL pin_engine_candidate: %s names the core's action %d times, not once" % (ACTION.name, count))
ACTION.write_bytes(text)
print("the engine-candidate action of oss-invisible/core is called at " + sys.argv[1])
