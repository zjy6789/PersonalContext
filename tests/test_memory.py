from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from personal_context.agent_context import agent_context
from personal_context.memory import MARKER, maintain, run_stop
from personal_context.memory import list_rejections
from personal_context.memory_git import git_command, git_hook
from personal_context.store import Vault, check_database


class MemoryPilotTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.vault = Vault(self.root / "vault")
        self.vault.initialize("UTC")
        self.vault.save_device("local", platform.system().lower(), None, "posix", "online")
        self.north, self.south = self.root / "bench-north", self.root / "bench-south"
        for project, path in (("north", self.north), ("south", self.south)):
            path.mkdir()
            self.vault.save_project(project, project, "test", "active", ["ambiguous"])
            self.vault.save_location(project, "local", str(path), "")

    def payload(self, *candidates, cwd=None, session="session-1", turn="turn-1", active=False):
        trailer = json.dumps({"schema": 1, "candidates": candidates}, ensure_ascii=False)
        return {"hook_event_name": "Stop", "stop_hook_active": active, "session_id": session, "turn_id": turn,
                "cwd": str(cwd or self.north), "last_assistant_message": "测试报告\n" + MARKER + trailer + " -->"}

    def state(self, summary):
        return {"kind": "state", "slot": "test-status", "summary": summary}

    def stop(self, data, *, root=None):
        return maintain(data, self.vault.root, "local", root or self.north)

    def hook(self, data):
        return run_stop(io.BytesIO(json.dumps(data).encode()), self.vault.root, "local", self.north)

    def events(self):
        with self.vault.connect() as db:
            return [dict(row) for row in db.execute("SELECT * FROM events ORDER BY id")]

    def commit(self, message):
        subprocess.run(["git", "-C", self.north, "-c", "user.name=Synthetic", "-c", "user.email=fixture@example.invalid",
                        "-c", "commit.gpgSign=false", "commit", "--allow-empty", "-qm", message], check=True)
        return subprocess.check_output(["git", "-C", self.north, "rev-parse", "HEAD"], text=True).strip()

    def git_payload(self, phase, *, session="session-1", turn="turn-1", tool="tool-1", output="", command=None):
        return {"hook_event_name": phase, "session_id": session, "turn_id": turn, "tool_use_id": tool,
                "cwd": str(self.north), "tool_name": "Bash", "tool_input": {
                    "command": command or "git add -- sample.py && git commit -m 'fixture' && git log -1 --format=%H"},
                "tool_response": output}

    def git_capture(self, message, *, session="session-1", turn="turn-1", tool="tool-1"):
        options = {"session": session, "turn": turn, "tool": tool}
        self.assertEqual(self.git_hook(self.git_payload("PreToolUse", **options))["status"], "baselined")
        commit = self.commit(message)
        payload = self.git_payload("PostToolUse", output="Process exited with code 0\nOutput:\n"
                                  f"[main {commit[:12]}] {message}\n", **options)
        return commit, self.git_hook(payload)["events"][0], payload

    def git_hook(self, data):
        return git_hook(data, self.vault.root, "local", self.north, share_verified=True)

    def test_stop_stages_useful_candidate_and_deduplicates_across_turns(self):
        candidate = self.state("Added checkpoint verification")
        first = self.stop(self.payload(candidate))["events"][0]
        second = self.stop(self.payload(candidate, session="session-2", turn="turn-2"))["events"][0]
        self.assertEqual((first["status"], second["status"]), ("pending", "duplicate"))
        self.assertEqual(first["event_id"], second["event_id"])
        row, = self.events()
        self.assertEqual((row["project"], row["sensitivity"], row["session_id"], row["applied_at"]),
                         ("north", "local", "session-1", None))
        with self.vault.connect() as db:
            review = db.execute("SELECT basis,state FROM event_reviews WHERE event=?", (row["id"],)).fetchone()
            self.assertEqual(tuple(review), ("ai_unverified", "pending"))

    def test_smalltalk_and_recursive_stop_do_not_open_the_vault(self):
        with patch("personal_context.memory.pilot_vault", side_effect=AssertionError("Vault opened")):
            simple = self.payload() | {"last_assistant_message": "38 × 47 = 1786。"}
            self.assertEqual(self.hook(simple)["reason"], "no_candidates")
            self.assertEqual(self.hook(self.payload(self.state("Must not recur"), active=True))["reason"],
                             "continued_or_unknown")
            self.assertEqual(self.hook(self.payload() | {"hook_event_name": "PreCompact"})["reason"], "not_stop")
        self.assertEqual(self.events(), [])

    def test_conflict_remains_pending_and_does_not_replace_confirmed_event(self):
        existing = {"kind": "state", "slot": "test-status", "summary": "Calibration verified", "project": "north",
                    "sources": ["user: confirmed in fixture"], "sensitivity": "share", "confirmation": "user_confirmed",
                    "timestamp": "2026-11-28T09:00:00Z"}
        old_id = self.vault.save_events([existing], "local")["event_ids"][0]
        self.vault.apply_event(old_id)
        output = self.stop(self.payload(self.state("Calibration failed")))["events"][0]
        self.assertEqual(output["status"], "conflict")
        result = agent_context(self.vault.root, self.north)
        self.assertEqual([item["summary"] for item in result["items"]], ["Calibration verified"])
        with self.vault.connect() as db:
            review = db.execute("SELECT state,related FROM event_reviews WHERE event=?", (output["event_id"],)).fetchone()
            self.assertEqual(tuple(review), ("conflict", old_id))

    def test_project_scope_and_concurrent_sessions(self):
        loose = self.root / "ambiguous"
        loose.mkdir()
        self.assertEqual(self.stop(self.payload(self.state("Unbound"), cwd=loose), root=loose)["reason"],
                         "no_verified_project")
        self.assertEqual(self.stop(self.payload(self.state("Wrong project"), cwd=self.south))["reason"],
                         "outside_pilot_project")
        with ThreadPoolExecutor(max_workers=3) as pool:
            a = pool.submit(self.stop, self.payload(self.state("North result"), session="north-session"))
            b = pool.submit(self.stop, self.payload(self.state("South result"), cwd=self.south,
                                                   session="south-session"), root=self.south)
            c = pool.submit(self.stop, self.payload(self.state("North result"), session="retry"))
            self.assertEqual({a.result()["events"][0]["status"], c.result()["events"][0]["status"]},
                             {"pending", "duplicate"})
            self.assertEqual(b.result()["project_id"], "south")
        self.assertEqual({(row["project"], row["summary"]) for row in self.events()},
                         {("north", "North result"), ("south", "South result")})

    def test_invalid_candidate_is_quarantined_and_neutral_cli_degrades(self):
        bad = {"kind": "knowledge", "summary": "line one\nline two"}
        result = self.hook(self.payload(self.state("Valid candidate"), bad))
        self.assertEqual([event["status"] for event in result["events"]], ["pending", "rejected"])
        rejects = list_rejections(self.vault.root)
        self.assertEqual(len(rejects), 1)
        self.assertNotIn("summary", rejects[0]["candidate"])
        script = Path(__file__).resolve().parents[1] / "pctx"
        process = subprocess.run([sys.executable, "-B", script, "memory", "stop", "--pilot-vault", self.root / "absent",
                                  "--project-root", self.north, "--device", "local"],
                                 input=json.dumps(self.payload(self.state("Valid candidate"))), text=True,
                                 check=True, capture_output=True)
        self.assertEqual((process.stdout.strip(), process.stderr), ("{}", ""))
        self.assertFalse((self.root / "absent").exists())

    def test_candidate_cannot_assign_its_own_scope_or_claim_verified_status(self):
        attack = self.state("Reported outcome") | {"project": "south", "confirmation": "verified", "sensitivity": "share"}
        self.assertEqual(self.hook(self.payload(attack))["events"][0]["status"], "rejected")
        self.assertEqual(self.events(), [])
        self.assertEqual(list_rejections(self.vault.root)[0]["candidate"], {"kind": "state", "slot": "test-status"})

    @unittest.skipUnless(shutil.which("git"), "Git unavailable")
    def test_divergent_git_checkpoint_is_queued_without_replacing_current_state(self):
        subprocess.run(["git", "init", "-q", self.north], check=True)
        base = self.commit("Base state")
        first, _, _ = self.git_capture("First branch")
        subprocess.run(["git", "-C", self.north, "switch", "-q", "--detach", base], check=True)
        _, candidate, _ = self.git_capture("Divergent branch", turn="branch-change")
        self.assertEqual(candidate["status"], "conflict")
        checkpoint, = agent_context(self.vault.root, self.north)["items"]
        self.assertIn(first, checkpoint["summary"])

    def test_production_vault_is_ineligible_even_if_explicit(self):
        production_root = self.root / "Documents/PersonalContextVault"
        before = hashlib.sha256(self.vault.db_path.read_bytes()).digest()
        production_root.parent.mkdir()
        production_root.symlink_to(self.vault.root, target_is_directory=True)
        with patch("personal_context.memory.Path.home", return_value=self.root):
            self.assertEqual(self.hook(self.payload(self.state("Rejected production alias")))["status"], "unavailable")
        self.assertEqual(hashlib.sha256(self.vault.db_path.read_bytes()).digest(), before)

    @unittest.skipUnless(shutil.which("git"), "Git unavailable")
    def test_verified_git_checkpoint_audited_and_visible_to_fresh_context(self):
        subprocess.run(["git", "init", "-q", self.north], check=True)
        _, first, _ = self.git_capture("First change")
        self.assertEqual(first["status"], "applied")
        latest, second, retry = self.git_capture("Second change", turn="turn-2")
        self.assertEqual(second["status"], "applied")
        self.assertEqual(self.git_hook(retry)["reason"], "no_matching_git_baseline")
        second_session = agent_context(self.vault.root, self.north)
        checkpoint, = second_session["items"]
        self.assertIn(latest, checkpoint["summary"])
        self.assertEqual((checkpoint["basis"], checkpoint["confirmation"]), ("code_verified", "verified"))
        self.assertEqual(len(self.events()), 2)
        with self.vault.connect() as db:
            self.assertTrue(check_database(db)["ok"])

    def test_conflict_alias_maps_only_when_applied_slot_has_one_kind(self):
        old = {"kind": "decision", "slot": "rounding-mode", "summary": "Round halves away from zero",
               "project": "north", "timestamp": "2026-11-28T00:00:00Z", "confirmation": "user_confirmed",
               "sensitivity": "share", "sources": ["user: fixture"]}
        e = self.vault.save_events([old], "local")["event_ids"][0]
        self.vault.apply_event(e)
        result = self.hook(self.payload({"kind":"conflict", "slot":"rounding-mode", "summary":"Draft proposes tie to even"},
                                        {"kind":"conflict", "slot":"unknown-topic", "summary":"Unresolved"}))
        self.assertEqual([x["status"] for x in result["events"]], ["conflict", "rejected"])
        with self.vault.connect() as db:
            found = db.execute("SELECT e.kind,e.applied_at,r.state,r.related FROM events e JOIN event_reviews r"
                               " ON r.event=e.id WHERE e.id=?", (result["events"][0]["event_id"],)).fetchone()
            self.assertEqual(tuple(found), ("decision", None, "conflict", e))

    def test_git_baseline_does_not_accept_background_or_parallel_shell_commands(self):
        self.assertTrue(git_command("git add -- sample.py && git commit -m fixture && git status --short"))
        self.assertFalse(git_command("git commit -m fixture & git status --short"))
        self.assertFalse(git_command("git commit -m fixture &&& git status --short"))

    @unittest.skipUnless(shutil.which("git"), "Git unavailable")
    def test_concurrent_tool_cannot_take_ownership_of_other_sessions_commit(self):
        subprocess.run(["git", "init", "-q", self.north], check=True)
        self.commit("Base")
        observer = {"session":"observer", "tool":"tool-observer"}
        self.git_hook(self.git_payload("PreToolUse", **observer))
        owner_hash, owner, _ = self.git_capture("Owner change", session="owner", tool="tool-owner")
        observed = self.git_hook(self.git_payload("PostToolUse", output="Process exited with code 1", **observer))
        self.assertFalse(observed["attributed"])
        self.assertEqual(observed["events"], [{"status":"duplicate", "event_id":owner["event_id"]}])
        self.assertEqual([(e["session_id"],e["applied_at"] is not None) for e in self.events()], [("owner", True)])
        self.assertIn(owner_hash, self.events()[0]["summary"])

    @unittest.skipUnless(shutil.which("git"), "Git unavailable")
    def test_unattributed_git_change_is_pending_without_a_session(self):
        subprocess.run(["git", "init", "-q", self.north], check=True)
        self.commit("Base")
        self.assertEqual(self.git_hook(self.git_payload("PreToolUse"))["status"], "baselined")
        commit = self.commit("Concurrent change")
        bad = self.git_hook(self.git_payload("PostToolUse", output="Command result was truncated"))
        self.assertEqual(bad["events"][0]["status"], "pending")
        row, = self.events()
        self.assertIsNone(row["session_id"])
        self.assertIsNone(row["applied_at"])
        self.assertEqual(agent_context(self.vault.root, self.north)["items"], [])
        answer = self.hook(self.payload({"kind": "git_commit", "commit": commit}))
        self.assertEqual(answer["events"][0]["status"], "rejected")

    @unittest.skipUnless(shutil.which("git"), "Git unavailable")
    def test_baseline_recovers_after_database_failure_and_expires_on_replay(self):
        subprocess.run(["git", "init", "-q", self.north], check=True)
        self.git_hook(self.git_payload("PreToolUse"))
        commit = self.commit("Restart recovery")
        payload = self.git_payload("PostToolUse", output={"exit_code":0,"output":f"[main {commit[:10]}] Restart recovery"})
        with patch("personal_context.memory_git.save_candidate", side_effect=OSError("fixture failure")):
            self.assertEqual(run_stop(io.BytesIO(json.dumps(payload).encode()), self.vault.root, "local",
                                      self.north, git=True)["status"], "unavailable")
        self.assertEqual(self.events(), [])
        self.assertEqual(self.git_hook(payload)["events"][0]["status"], "applied")
        self.assertEqual(self.git_hook(payload)["reason"], "no_matching_git_baseline")


if __name__ == "__main__":
    unittest.main()
