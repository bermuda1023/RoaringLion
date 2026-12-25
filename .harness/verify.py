# .harness/verify.py - the only thing allowed to mark a feature as passing.
# Usage: python3 .harness/verify.py F-003
# Runs the feature's own verify command, logs the result, flips "passes" only on exit 0.
import json, os, subprocess, sys, time

root = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
cfg = json.load(open(os.path.join(root, ".harness", "harness.json"), encoding="utf-8-sig"))
fpath = os.path.join(root, cfg["features"])
features = json.load(open(fpath, encoding="utf-8-sig"))

if len(sys.argv) != 2:
    sys.exit("usage: python3 .harness/verify.py <id>")
fid = sys.argv[1]
feat = next((f for f in features if f["id"] == fid), None)
if feat is None:
    sys.exit(f"no feature {fid} in {cfg['features']}")

try:
    run = subprocess.run(feat["verify"], shell=True, cwd=root, capture_output=True, text=True, timeout=900)
    code, out = run.returncode, (run.stdout + run.stderr)[-1500:]
except subprocess.TimeoutExpired:
    code, out = 124, "timed out after 900s"

with open(os.path.join(root, cfg["evidence"]), "a", encoding="utf-8") as log:
    log.write(json.dumps({"id": fid, "cmd": feat["verify"], "exit": code, "ts": time.time(), "tail": out[-300:]}) + "\n")

if code == 0 and not feat["passes"]:
    feat["passes"] = True
    with open(fpath, "w", encoding="utf-8") as f:
        json.dump(features, f, indent=2, ensure_ascii=False)
        f.write("\n")

print(f"{fid}: {'PASS' if code == 0 else 'FAIL'} (exit {code})")
if code != 0:
    print(out[-1500:])
sys.exit(0 if code == 0 else 1)
