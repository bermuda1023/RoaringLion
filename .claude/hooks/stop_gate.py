# .claude/hooks/stop_gate.py - Stop.
# The agent says the shift is over. The gate checks the repo, not the agent's summary.
# Claude Code: observe logs only; enforce sends Claude back once, then lets it stop and warns you.
# Grok Build: Stop can't block there, so this only logs. The /goal condition runs check.py instead.
import json, sys
sys.dont_write_bytecode = True  # no __pycache__ in the repo
from common import load_event, root_of, cfg, shift_problems, log

event = load_event()
root = root_of(event)
c = cfg(root)
if c["mode"] == "off":
    sys.exit(0)

missing = shift_problems(root, c)
if not missing:
    sys.exit(0)

verb = "would-block" if c["mode"] == "observe" else "blocked"
log(root, f"{c['mode']} {verb}: " + "; ".join(missing))
if c["mode"] == "observe":
    sys.exit(0)
if event.get("stop_hook_active"):
    print(json.dumps({"systemMessage": "Harness: still open after one retry: " + "; ".join(missing)}))
    sys.exit(0)
print(json.dumps({"decision": "block",
                  "reason": "Shift not closed. Fix these, then stop:\n- " + "\n- ".join(missing)}))
