#!/usr/bin/env python3
"""Hook, verify.py, and check.py cases for the Kraken harness.

Each case runs in a fresh throwaway git repo. Event payloads cover both
Claude Code (snake_case) and Grok Build (camelCase) formats.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
HOOKS = REPO / ".claude" / "hooks"
HARNESS = REPO / ".harness"


def _copy_harness(dest: Path) -> None:
    (dest / ".harness").mkdir()
    (dest / ".claude" / "hooks").mkdir(parents=True)
    (dest / "backend" / "tests").mkdir(parents=True)
    (dest / "frontend" / "src" / "pages").mkdir(parents=True)
    for name in ("harness.json", "features.json", "progress.md", "verify.py", "check.py"):
        shutil.copy2(HARNESS / name, dest / ".harness" / name)
    for hook in HOOKS.glob("*.py"):
        shutil.copy2(hook, dest / ".claude" / "hooks" / hook.name)
    (dest / "backend" / "tests" / "test_health_optimizer_compute.py").write_text("# existing test\n", encoding="utf-8")
    (dest / "frontend" / "src" / "pages" / "SettingsPage.test.tsx").write_text("// existing test\n", encoding="utf-8")
    (dest / ".gitignore").write_text(
        ".harness/.session.json\n.harness/gate.log\n.harness/evidence.jsonl\n__pycache__/\n",
        encoding="utf-8",
    )
    features = json.loads((dest / ".harness" / "features.json").read_text(encoding="utf-8"))
    for feat in features:
        feat["passes"] = False
        feat["verify"] = "true"
    (dest / ".harness" / "features.json").write_text(json.dumps(features, indent=2) + "\n", encoding="utf-8")
    subprocess.run(["git", "init"], cwd=dest, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "harness@example.test"], cwd=dest, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Harness Test"], cwd=dest, check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=dest, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "seed"], cwd=dest, check=True, capture_output=True)


class HarnessRepo:
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        _copy_harness(self.root)

    def close(self):
        self.tmp.cleanup()

    def env(self, grok=False):
        env = os.environ.copy()
        env.pop("CLAUDE_PROJECT_DIR", None)
        env.pop("GROK_WORKSPACE_ROOT", None)
        if grok:
            env["GROK_WORKSPACE_ROOT"] = str(self.root)
        else:
            env["CLAUDE_PROJECT_DIR"] = str(self.root)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return env

    def run_hook(self, name, event, grok=False):
        payload = json.dumps(event)
        return subprocess.run(
            [sys.executable, str(self.root / ".claude" / "hooks" / name)],
            input=payload,
            cwd=self.root,
            env=self.env(grok=grok),
            capture_output=True,
            text=True,
        )

    def run_py(self, script, *args, grok=False):
        return subprocess.run(
            [sys.executable, str(self.root / ".harness" / script), *args],
            cwd=self.root,
            env=self.env(grok=grok),
            capture_output=True,
            text=True,
        )

    def set_mode(self, mode):
        path = self.root / ".harness" / "harness.json"
        cfg = json.loads(path.read_text(encoding="utf-8"))
        cfg["mode"] = mode
        path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")

    def start_session(self, grok=False, source="startup"):
        event = {"source": source, "hook_event_name": "SessionStart"}
        if grok:
            event = {"source": source, "hookEventName": "SessionStart", "workspaceRoot": str(self.root)}
        return self.run_hook("session_start.py", event, grok=grok)

    def features(self):
        return json.loads((self.root / ".harness" / "features.json").read_text(encoding="utf-8"))

    def write_features(self, features):
        (self.root / ".harness" / "features.json").write_text(json.dumps(features, indent=2) + "\n", encoding="utf-8")


class PreGuardTests(unittest.TestCase):
    def setUp(self):
        self.repo = HarnessRepo()

    def tearDown(self):
        self.repo.close()

    def _shell(self, command, grok=False):
        if grok:
            event = {"toolName": "Bash", "toolInput": {"command": command}, "workspaceRoot": str(self.repo.root)}
        else:
            event = {"tool_name": "Bash", "tool_input": {"command": command}}
        return self.repo.run_hook("pre_guard.py", event, grok=grok)

    def test_force_push_blocked(self):
        r = self._shell("git push --force origin main")
        self.assertEqual(r.returncode, 2)
        self.assertIn("rewrites shared history", r.stderr)

    def test_force_push_short_flag_blocked(self):
        r = self._shell("git push -f origin main")
        self.assertEqual(r.returncode, 2)

    def test_no_verify_blocked(self):
        r = self._shell("git commit --no-verify -m skip")
        self.assertEqual(r.returncode, 2)
        self.assertIn("skips the checks", r.stderr)

    def test_rm_rf_dot_blocked(self):
        r = self._shell("rm -rf .")
        self.assertEqual(r.returncode, 2)

    def test_reset_hard_blocked(self):
        r = self._shell("git reset --hard")
        self.assertEqual(r.returncode, 2)

    def test_ordinary_command_allowed(self):
        r = self._shell("git status")
        self.assertEqual(r.returncode, 0)

    def test_edit_existing_backend_test_blocked(self):
        event = {
            "tool_name": "Write",
            "tool_input": {"file_path": "backend/tests/test_health_optimizer_compute.py"},
        }
        r = self.repo.run_hook("pre_guard.py", event)
        self.assertEqual(r.returncode, 2)
        self.assertIn("protected", r.stderr)

    def test_edit_existing_frontend_test_blocked(self):
        event = {
            "tool_name": "Edit",
            "tool_input": {"file_path": "frontend/src/pages/SettingsPage.test.tsx"},
        }
        r = self.repo.run_hook("pre_guard.py", event)
        self.assertEqual(r.returncode, 2)

    def test_creating_new_backend_test_allowed(self):
        event = {
            "tool_name": "Write",
            "tool_input": {"file_path": "backend/tests/test_new_feature.py"},
        }
        r = self.repo.run_hook("pre_guard.py", event)
        self.assertEqual(r.returncode, 0)

    def test_creating_new_frontend_test_allowed(self):
        event = {
            "tool_name": "Write",
            "tool_input": {"file_path": "frontend/src/pages/NewPage.test.tsx"},
        }
        r = self.repo.run_hook("pre_guard.py", event)
        self.assertEqual(r.returncode, 0)

    def test_grok_force_push_blocked(self):
        r = self._shell("git push --force origin main", grok=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("rewrites shared history", r.stderr)

    def test_grok_ordinary_command_allowed(self):
        r = self._shell("ls", grok=True)
        self.assertEqual(r.returncode, 0)

    def test_observe_mode_still_blocks_force_push(self):
        self.repo.set_mode("observe")
        r = self._shell("git push --force origin main")
        self.assertEqual(r.returncode, 2)


class VerifyTests(unittest.TestCase):
    def setUp(self):
        self.repo = HarnessRepo()

    def tearDown(self):
        self.repo.close()

    def test_exit_0_flips_passes_and_logs(self):
        r = self.repo.run_py("verify.py", "F-001")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("F-001: PASS", r.stdout)
        feat = next(f for f in self.repo.features() if f["id"] == "F-001")
        self.assertTrue(feat["passes"])
        evidence = (self.repo.root / ".harness" / "evidence.jsonl").read_text(encoding="utf-8")
        self.assertIn('"id": "F-001"', evidence)
        self.assertIn('"exit": 0', evidence)

    def test_exit_1_leaves_passes_false(self):
        features = self.repo.features()
        features[0]["verify"] = "false"
        self.repo.write_features(features)
        r = self.repo.run_py("verify.py", "F-001")
        self.assertEqual(r.returncode, 1)
        self.assertIn("F-001: FAIL", r.stdout)
        feat = next(f for f in self.repo.features() if f["id"] == "F-001")
        self.assertFalse(feat["passes"])
        evidence = (self.repo.root / ".harness" / "evidence.jsonl").read_text(encoding="utf-8")
        self.assertIn('"exit": 1', evidence)


class FeatureGuardTests(unittest.TestCase):
    def setUp(self):
        self.repo = HarnessRepo()
        self.repo.set_mode("enforce")
        self.repo.start_session()

    def tearDown(self):
        self.repo.close()

    def _touch(self, grok=False):
        if grok:
            event = {
                "toolName": "Write",
                "toolInput": {"filePath": ".harness/features.json"},
                "workspaceRoot": str(self.repo.root),
            }
        else:
            event = {"tool_name": "Write", "tool_input": {"file_path": ".harness/features.json"}}
        return self.repo.run_hook("feature_guard.py", event, grok=grok)

    def test_hand_marked_pass_blocked(self):
        features = self.repo.features()
        features[0]["passes"] = True
        self.repo.write_features(features)
        r = self._touch()
        self.assertIn("block", r.stdout)
        self.assertIn("no passing run", r.stdout)

    def test_reword_blocked(self):
        features = self.repo.features()
        features[0]["description"] = "rewritten"
        self.repo.write_features(features)
        r = self._touch()
        self.assertIn("block", r.stdout)
        self.assertIn("only 'passes' may change", r.stdout)

    def test_remove_blocked(self):
        features = [f for f in self.repo.features() if f["id"] != "F-001"]
        self.repo.write_features(features)
        r = self._touch()
        self.assertIn("block", r.stdout)
        self.assertIn("was removed", r.stdout)

    def test_add_allowed(self):
        features = self.repo.features()
        features.append({
            "id": "F-999",
            "category": "test",
            "description": "added",
            "steps": ["add"],
            "verify": "true",
            "passes": False,
        })
        self.repo.write_features(features)
        r = self._touch()
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "")

    def test_observe_logs_and_never_blocks(self):
        self.repo.set_mode("observe")
        features = self.repo.features()
        features[0]["passes"] = True
        self.repo.write_features(features)
        r = self._touch()
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "")
        log = (self.repo.root / ".harness" / "gate.log").read_text(encoding="utf-8")
        self.assertIn("observe feature_guard", log)

    def test_honest_verify_flip_allowed(self):
        self.repo.run_py("verify.py", "F-001")
        r = self._touch()
        self.assertEqual(r.stdout.strip(), "")

    def test_grok_hand_marked_pass_logs(self):
        self.repo.set_mode("observe")
        features = self.repo.features()
        features[0]["passes"] = True
        self.repo.write_features(features)
        r = self._touch(grok=True)
        self.assertEqual(r.returncode, 0)


class StopGateTests(unittest.TestCase):
    def setUp(self):
        self.repo = HarnessRepo()
        self.repo.start_session()

    def tearDown(self):
        self.repo.close()

    def _stop(self, active=False, grok=False):
        if grok:
            event = {"hookEventName": "Stop", "stopHookActive": active, "workspaceRoot": str(self.repo.root)}
        else:
            event = {"hook_event_name": "Stop", "stop_hook_active": active}
        return self.repo.run_hook("stop_gate.py", event, grok=grok)

    def test_observe_dirty_tree_logs_and_stays_silent(self):
        (self.repo.root / "scratch.txt").write_text("dirty\n", encoding="utf-8")
        r = self._stop()
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "")
        log = (self.repo.root / ".harness" / "gate.log").read_text(encoding="utf-8")
        self.assertIn("would-block", log)

    def test_enforce_dirty_tree_and_no_note_blocked(self):
        self.repo.set_mode("enforce")
        (self.repo.root / "scratch.txt").write_text("dirty\n", encoding="utf-8")
        r = self._stop()
        self.assertIn("block", r.stdout)
        self.assertIn("uncommitted changes", r.stdout)
        self.assertIn("no note added", r.stdout)

    def test_second_miss_warns_and_lets_go(self):
        self.repo.set_mode("enforce")
        (self.repo.root / "scratch.txt").write_text("dirty\n", encoding="utf-8")
        r = self._stop(active=True)
        self.assertEqual(r.returncode, 0)
        self.assertIn("still open after one retry", r.stdout)

    def test_two_features_in_one_session_blocked(self):
        self.repo.set_mode("enforce")
        self.repo.run_py("verify.py", "F-001")
        self.repo.run_py("verify.py", "F-002")
        (self.repo.root / ".harness" / "progress.md").write_text("did two\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=self.repo.root, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "two features"], cwd=self.repo.root, check=True, capture_output=True)
        r = self._stop()
        self.assertIn("block", r.stdout)
        self.assertIn("features flipped this session", r.stdout)

    def test_off_stays_silent(self):
        self.repo.set_mode("off")
        (self.repo.root / "scratch.txt").write_text("dirty\n", encoding="utf-8")
        r = self._stop()
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "")
        log_path = self.repo.root / ".harness" / "gate.log"
        self.assertFalse(log_path.exists())

    def test_clean_session_with_note_and_commit_ok(self):
        self.repo.set_mode("enforce")
        self.repo.run_py("verify.py", "F-001")
        time.sleep(0.05)
        (self.repo.root / ".harness" / "progress.md").write_text("proved F-001\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=self.repo.root, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "F-001"], cwd=self.repo.root, check=True, capture_output=True)
        r = self._stop()
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "")


class CheckPyTests(unittest.TestCase):
    def setUp(self):
        self.repo = HarnessRepo()
        self.repo.start_session()

    def tearDown(self):
        self.repo.close()

    def test_status_prints_shift_notes(self):
        r = self.repo.run_py("check.py", "--status")
        self.assertEqual(r.returncode, 0)
        self.assertIn("HARNESS:", r.stdout)
        self.assertIn("Next failing feature: F-001", r.stdout)

    def test_open_shift_exits_1(self):
        (self.repo.root / "scratch.txt").write_text("dirty\n", encoding="utf-8")
        r = self.repo.run_py("check.py")
        self.assertEqual(r.returncode, 1)
        self.assertIn("SHIFT OPEN", r.stdout)

    def test_closed_shift_prints_ok(self):
        r = self.repo.run_py("check.py")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("SHIFT OK", r.stdout)

    def test_grok_env_status(self):
        r = self.repo.run_py("check.py", "--status", grok=True)
        self.assertEqual(r.returncode, 0)
        self.assertIn("HARNESS:", r.stdout)


class SessionStartTests(unittest.TestCase):
    def setUp(self):
        self.repo = HarnessRepo()

    def tearDown(self):
        self.repo.close()

    def test_startup_writes_snapshot(self):
        r = self.repo.start_session()
        self.assertEqual(r.returncode, 0, r.stderr)
        snap = json.loads((self.repo.root / ".harness" / ".session.json").read_text(encoding="utf-8"))
        self.assertIn("started", snap)
        self.assertIn("features", snap)
        self.assertIn("HARNESS:", r.stdout)

    def test_resume_keeps_snapshot(self):
        self.repo.start_session()
        first = (self.repo.root / ".harness" / ".session.json").read_text(encoding="utf-8")
        time.sleep(0.05)
        r = self.repo.run_hook("session_start.py", {"source": "resume"})
        self.assertEqual(r.returncode, 0)
        second = (self.repo.root / ".harness" / ".session.json").read_text(encoding="utf-8")
        self.assertEqual(first, second)

    def test_settings_command_resolves_with_only_grok_root(self):
        settings = json.loads((REPO / ".claude" / "settings.json").read_text(encoding="utf-8"))
        cmd = settings["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        env = os.environ.copy()
        env.pop("CLAUDE_PROJECT_DIR", None)
        env["GROK_WORKSPACE_ROOT"] = str(self.repo.root)
        r = subprocess.run(
            cmd,
            shell=True,
            input=json.dumps({"source": "startup", "workspaceRoot": str(self.repo.root)}),
            cwd=self.repo.root,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((self.repo.root / ".harness" / ".session.json").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
