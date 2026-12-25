# .claude/hooks/pre_guard.py - PreToolUse on shell and file-edit tools.
# Exit 2 = the call does not happen. The one hook both Claude Code and Grok Build can block with.
# Ignores observe mode on purpose.
import fnmatch, os, re, sys
sys.dont_write_bytecode = True  # no __pycache__ in the repo
from common import load_event, root_of, cfg, tool_of, input_of, is_shell, is_edit, path_of

event = load_event()
root = root_of(event)
c = cfg(root)
tool, args = tool_of(event), input_of(event)

if is_shell(tool):
    cmd = args.get("command") or args.get("cmd") or ""
    for rule in c["deny"]:
        if re.search(rule["pattern"], cmd):
            print(f"Blocked: {rule['why']}. Find another way, or ask the user.", file=sys.stderr)
            sys.exit(2)

if is_edit(tool):
    path = path_of(args)
    rel = os.path.relpath(os.path.abspath(os.path.join(root, path)), root).replace("\\", "/")
    for glob in c["protected"]:
        # Editing an existing protected file is blocked. Creating a new test is fine.
        if fnmatch.fnmatch(rel, glob) and os.path.exists(os.path.join(root, rel)):
            print(f"Blocked: {rel} is protected ({glob}). Change the code, not the check. "
                  f"If the check itself is wrong, stop and tell the user.", file=sys.stderr)
            sys.exit(2)
sys.exit(0)
