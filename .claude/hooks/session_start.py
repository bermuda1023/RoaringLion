# .claude/hooks/session_start.py - SessionStart.
# Takes a snapshot the other checks compare against, then hands the agent the shift notes.
import json, os, sys, time
sys.dont_write_bytecode = True  # no __pycache__ in the repo
from common import load_event, root_of, cfg, read_json, git, shift_notes

event = load_event()
root = root_of(event)
c = cfg(root)
spath = os.path.join(root, ".harness", ".session.json")

# New session or /clear: fresh snapshot. Resume or compact: keep the one we have.
if event.get("source") in ("startup", "clear") or not os.path.exists(spath):
    with open(spath, "w", encoding="utf-8") as f:
        json.dump({"started": time.time(), "head": git(root, "rev-parse", "HEAD"),
                   "features": read_json(os.path.join(root, c["features"]), [])}, f)

print(shift_notes(root, c))
