# .claude/hooks/common.py - shared helpers for every hook in this harness.
# Works for Claude Code (snake_case events) and Grok Build (camelCase events).
import json, os, re, subprocess, time

def load_event():
    import sys
    return json.load(sys.stdin)

def root_of(event):
    return (os.environ.get("CLAUDE_PROJECT_DIR") or os.environ.get("GROK_WORKSPACE_ROOT")
            or event.get("workspaceRoot") or event.get("cwd") or os.getcwd())

def tool_of(event):
    return event.get("tool_name") or event.get("toolName") or ""

def input_of(event):
    return event.get("tool_input") or event.get("toolInput") or {}

def is_shell(tool):
    return bool(re.search(r"bash|powershell|shell|exec|command", tool, re.I))

def is_edit(tool):
    return bool(re.search(r"write|edit|create|patch|replace", tool, re.I))

def path_of(args):
    return args.get("file_path") or args.get("filePath") or args.get("path") or ""

def cfg(root):
    return json.load(open(os.path.join(root, ".harness", "harness.json"), encoding="utf-8-sig"))

def read_json(path, default=None):
    try:
        return json.load(open(path, encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default

def session(root):
    return read_json(os.path.join(root, ".harness", ".session.json"), {})

def git(root, *args):
    r = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
    return r.stdout.strip()

def evidence_since(root, c, since):
    ok = set()
    try:
        for line in open(os.path.join(root, c["evidence"]), encoding="utf-8"):
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("exit") == 0 and e.get("ts", 0) >= since:
                ok.add(e["id"])
    except OSError:
        pass
    return ok

def feature_problems(root, c, snap, since):
    """Compare features.json now with the snapshot taken at session start."""
    now = read_json(os.path.join(root, c["features"]))
    if not isinstance(now, list):
        return ["features.json is missing or not valid JSON"], []
    before = {f["id"]: f for f in snap}
    after = {f.get("id"): f for f in now}
    problems, flipped = [], []
    for fid in before:
        if fid not in after:
            problems.append(f"{fid} was removed from features.json")
    for fid, f in after.items():
        old = before.get(fid)
        if old is None:
            continue  # new features may be added
        changed = [k for k in set(old) | set(f) if k != "passes" and old.get(k) != f.get(k)]
        if changed:
            problems.append(f"{fid}: only 'passes' may change, but {', '.join(sorted(changed))} changed")
        if not old.get("passes") and f.get("passes"):
            flipped.append(fid)
    proven = evidence_since(root, c, since)
    for fid in flipped:
        if fid not in proven:
            problems.append(f"{fid} marked passing with no passing run of .harness/verify.py {fid}")
    return problems, flipped

def shift_problems(root, c):
    """Everything that must be true before a session may end. Used by stop_gate and check.py."""
    s = session(root)
    started = s.get("started", 0)
    missing, flipped = feature_problems(root, c, s.get("features", []), started)
    if len(flipped) > c["max_features_per_session"]:
        missing.append(f"{len(flipped)} features flipped this session ({', '.join(flipped)}); "
                       f"the limit is {c['max_features_per_session']}")
    dirty = git(root, "status", "--porcelain")
    moved = s.get("head") and git(root, "rev-parse", "HEAD") != s.get("head")
    if dirty or moved:  # something happened this session
        try:
            noted = os.path.getmtime(os.path.join(root, c["progress"])) >= started
        except OSError:
            noted = False
        if not noted:
            missing.append(f"no note added to {c['progress']} this session")
        if dirty:
            missing.append("uncommitted changes: commit them with a message that names the feature")
    return missing

def shift_notes(root, c):
    features = read_json(os.path.join(root, c["features"]), [])
    done = [f for f in features if f.get("passes")]
    todo = [f for f in features if not f.get("passes")]
    try:
        tail = open(os.path.join(root, c["progress"]), encoding="utf-8").read().strip().splitlines()[-12:]
    except OSError:
        tail = ["(no progress notes yet)"]
    lines = [f"HARNESS: {len(done)}/{len(features)} features passing."]
    if todo:
        nxt = todo[0]
        lines += [f"Next failing feature: {nxt['id']} - {nxt['description']}",
                  f"Prove it with: python3 .harness/verify.py {nxt['id']} (only this script may mark it passing)"]
    lines += ["Work on ONE feature this session. Run ./init.sh first.",
              "Before you stop: add a note to " + c["progress"] + ", commit everything, "
              "and run python3 .harness/check.py until it prints SHIFT OK.",
              "Last commits:", git(root, "log", "--oneline", "-5") or "(none)",
              "Last progress notes:", *tail]
    return "\n".join(lines)

def log(root, line):
    with open(os.path.join(root, ".harness", "gate.log"), "a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M ") + line + "\n")
