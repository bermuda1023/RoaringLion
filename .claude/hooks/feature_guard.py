# .claude/hooks/feature_guard.py - PostToolUse on file-edit tools.
# The moment the agent touches features.json, compare it with the session snapshot.
# Claude Code acts on the "block". Grok Build only logs it (PostToolUse is passive there);
# check.py and verify.py still catch the same edit before the shift can close.
import json, os, sys
sys.dont_write_bytecode = True  # no __pycache__ in the repo
from common import load_event, root_of, cfg, session, feature_problems, log, input_of, path_of

event = load_event()
root = root_of(event)
c = cfg(root)
path = path_of(input_of(event))
if not path or os.path.abspath(os.path.join(root, path)) != os.path.abspath(os.path.join(root, c["features"])):
    sys.exit(0)

s = session(root)
problems, _ = feature_problems(root, c, s.get("features", []), s.get("started", 0))
if not problems:
    sys.exit(0)

log(root, f"{c['mode']} feature_guard: " + "; ".join(problems))
if c["mode"] == "observe":
    sys.exit(0)
print(json.dumps({"decision": "block",
                  "reason": "features.json edit rejected:\n- " + "\n- ".join(problems) +
                            "\nRevert it with: git checkout -- " + c["features"]}))
