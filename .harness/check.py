# .harness/check.py - the end-of-shift check as a command any agent can run.
# python3 .harness/check.py          -> "SHIFT OK" (exit 0) or the list of what's open (exit 1)
# python3 .harness/check.py --status -> the shift notes, for tools that don't show SessionStart output
# Claude Code runs the same check in stop_gate.py. In Grok Build, put it in the /goal condition.
import os, sys
sys.dont_write_bytecode = True
root = os.environ.get("CLAUDE_PROJECT_DIR") or os.environ.get("GROK_WORKSPACE_ROOT") or os.getcwd()
sys.path.insert(0, os.path.join(root, ".claude", "hooks"))
from common import cfg, shift_problems, shift_notes

c = cfg(root)
if "--status" in sys.argv:
    print(shift_notes(root, c))
    sys.exit(0)
missing = shift_problems(root, c)
if missing:
    print("SHIFT OPEN:\n- " + "\n- ".join(missing))
    sys.exit(1)
print("SHIFT OK")
