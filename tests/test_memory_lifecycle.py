from contextlib import closing
import io
import json
import os
from pathlib import Path
import platform
import shlex
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from personal_context.agent_context import agent_context
from personal_context.backup import create_backup, restore_backup
from personal_context.codex_context_adapter import APP_SERVER_CLIENT, app_server_context, app_server_turn
from personal_context.context_access import VerifiedSession, access_policy
from personal_context.exchange import exchange_data
from personal_context.memory import MARKER, read_rejections
from personal_context.memory_lifecycle import (
    candidate_line, clean_drafts, lifecycle, memory_status, policy, recover, run_lifecycle, setup_preview, transition_policy,
)
from personal_context.memory_review import apply_reviews, candidates, review_brief
from personal_context.memory_runtime import JOURNAL
from personal_context.quality import review_event
from personal_context.store import Vault, check_database, digest


class MemoryLifecycleTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name).resolve()
        self.vault = Vault(self.temp / "vault")
        self.vault.initialize("UTC")
        self.vault.save_device("local", platform.system().lower(), None, "posix", "online")
        self.root = self.temp / "bench"
        self.other = self.root / "nested"
        for project, path in (("main", self.root), ("other", self.other)):
            path.mkdir()
            self.vault.save_project(project, project, "fixture", "active", [])
            self.vault.save_location(project, "local", str(path), "")
        self.launcher = Path(__file__).resolve().parents[1] / "pctx"
        self.candidate = {"kind": "decision", "slot": "rounding", "summary": "Round halves upward in this draft."}

    def set_policy(self, mode="enabled", *, share=False):
        options = (self.vault, "main", "local", self.root, mode, share)
        estimate = policy(*options, dry=True)
        return policy(*options, dry=False, expected=estimate["expect"])

    def payload(self, phase, *, turn="turn-1", session="session-a", cwd=None, choices=None, **fields):
        data = {"hook_event_name": phase, "cwd": str(cwd or self.root), "session_id": session, "turn_id": turn, **fields}
        if phase == "Stop":
            data["stop_hook_active"] = fields.get("stop_hook_active", False)
            if choices:
                data["last_assistant_message"] = candidate_line(json.dumps(choices))
        return data

    def hook(self, data, *, scope="main", root=None):
        return lifecycle(self.vault, scope, root or self.root, "local", self.launcher, data)

    def one_stop(self, *, turn="turn-1", session="session-a", candidate=None):
        return self.hook(self.payload("Stop", turn=turn, session=session, choices=[candidate or self.candidate]))

    def tool_draft(self, *, turn="turn-1", session="session-a", candidate=None):
        value = json.dumps([candidate or self.candidate])
        return self.payload("PostToolUse", turn=turn, session=session, tool_name="Bash",
                            tool_input={"command": shlex.join([str(self.launcher), "memory", "draft", "--candidates", value])},
                            tool_response={"exit_code": 0, "output": candidate_line(value) + "\n"})

    def review_queue(self, status="all"):
        return candidates(self.vault, "main", status, 30)

    def asset(self, project="main"):
        locator = str(self.root if project == "main" else self.other)
        sid = locator + "/note.md"
        self.vault.ingest({"schema":1,"kind":"files","root":locator,
                           "records":[{"kind":"file","external_id":sid,"locator":sid}]},
                          "local", project)
        return "pc:" + digest("file", "local:" + sid)

    def test_policy_is_off_by_default_and_stale_enable_preview_fails(self):
        self.assertEqual(self.one_stop()["status"], "disabled")
        self.assertFalse((self.vault.root / JOURNAL).exists())
        args = (self.vault, "main", "local", self.root, "enabled", False)
        preview = policy(*args, dry=True)
        with self.assertRaises(ValueError):
            policy(*args, dry=False)
        self.set_policy("paused")
        with self.assertRaises(ValueError):
            policy(*args, dry=False, expected=preview["expect"])
        self.assertEqual(memory_status(self.vault, "main", 5)["policy"]["mode"], "paused")

    def test_preview_preserves_project_files_and_scopes_hook_commands(self):
        original = self.root / "AGENTS.md"
        original.write_text("Fixture instructions\n")
        preview = setup_preview(self.vault, "main", "local", self.root, self.launcher)
        self.assertEqual(original.read_text(), "Fixture instructions\n")
        self.assertFalse((self.root / ".codex").exists())
        hooks = preview["hooks"]["hooks"]
        self.assertEqual(set(hooks), {"SessionStart", "SessionEnd", "Interrupt", "PreCompact", "Stop",
                                     "PreToolUse", "PostToolUse"})
        for groups in hooks.values():
            actual = groups[0]["hooks"][0]["command"]
            self.assertIn(str(self.vault.root), actual)
            self.assertIn("--project main", actual)

    def test_draft_survives_cancel_and_is_idempotent_at_stop(self):
        self.set_policy()
        self.assertEqual(self.hook(self.tool_draft())["status"], "queued")
        self.assertEqual(self.review_queue(), [])
        cancelled = self.hook(self.payload("Interrupt"))
        self.assertEqual(cancelled["events"][0]["status"], "pending")
        retry = self.one_stop()
        self.assertEqual(retry["events"][0]["status"], "duplicate")
        item, = self.review_queue()
        self.assertIn("review: Codex Draft turn turn-1", item["sources"])
        self.assertIsNone(item["applied_at"])

    def test_compact_checks_scope_recovers_draft_and_returns_only_fixed_context(self):
        self.set_policy()
        self.hook(self.tool_draft())
        self.hook(self.payload("PreCompact", trigger="manual"))
        started = self.payload("SessionStart", source="compact", turn=None, transcript_path="/prohibited/ignored")
        raw = io.BytesIO(json.dumps(started).encode())
        report, output = run_lifecycle(raw, self.vault.root, "main", self.root, "local", self.launcher)
        self.assertEqual(report["recovered_project"], "main")
        self.assertIn("main", output["hookSpecificOutput"]["additionalContext"])
        self.assertNotIn(self.candidate["summary"], json.dumps(output))
        self.assertEqual(len(self.review_queue()), 1)
        wrong = self.hook(self.payload("SessionStart", source="compact", cwd=self.other))
        self.assertNotIn("recovered_project", wrong)

    def test_resume_only_drains_current_session_and_session_end_allows_missing_turn(self):
        self.set_policy()
        first = self.hook(self.tool_draft(session="session-a"))
        self.assertEqual(first["status"], "queued")
        resumed = self.hook(self.payload("SessionStart", source="resume", session="session-b"))
        self.assertEqual(resumed["status"], "skipped")
        self.assertEqual(self.review_queue(), [])
        ended = self.hook(self.payload("SessionEnd", session="session-a", turn=None))
        self.assertEqual(ended["status"], "processed")
        self.assertEqual(len(self.review_queue()), 1)

    def test_locked_index_does_not_lose_a_valid_stop_trailer(self):
        self.set_policy()
        with closing(sqlite3.connect(self.vault.db_path)) as index:
            index.execute("BEGIN IMMEDIATE")
            failed = self.one_stop()
            self.assertEqual(failed, {"status": "unavailable", "reason": "database_busy_or_unavailable"})
            self.assertEqual(memory_status(self.vault, "main", 5)["queued"], 1)
        continued = recover(self.vault, "main")
        self.assertEqual(continued["events"][0]["status"], "pending")
        self.assertEqual(recover(self.vault, "main")["reason"], "inbox_empty")

    def test_ack_failure_replays_after_index_commit_without_duplicate(self):
        self.set_policy()
        with patch("personal_context.memory_lifecycle.acknowledge", side_effect=OSError("fixture")):
            self.assertEqual(self.one_stop()["status"], "unavailable")
        self.assertEqual(len(self.review_queue()), 1)
        self.assertEqual(recover(self.vault, "main")["events"][0]["status"], "duplicate")
        self.assertEqual(len(self.review_queue()), 1)

    def test_pause_preserves_drafts_and_off_fences_the_past(self):
        self.set_policy()
        self.hook(self.tool_draft())
        self.set_policy("paused")
        self.assertEqual(self.one_stop()["status"], "disabled")
        self.assertEqual(recover(self.vault, "main")["status"], "disabled")
        self.assertEqual(memory_status(self.vault, "main", 5)["queued"], 1)
        self.set_policy()
        self.assertEqual(recover(self.vault, "main")["status"], "processed")
        self.hook(self.tool_draft(turn="turn-2", candidate=self.candidate | {"summary":"Different draft."}))
        self.set_policy("off")
        self.set_policy()
        self.assertEqual(recover(self.vault, "main")["reason"], "inbox_empty")
        self.assertEqual(memory_status(self.vault, "main", 5)["retired_queued"], 1)
        self.assertEqual(clean_drafts(self.vault, "main", dry=True)["retired"], 1)
        self.assertEqual(clean_drafts(self.vault, "main", dry=False)["retired"], 1)
        self.assertEqual(len(self.review_queue()), 1)

    def test_pause_and_resume_shortcuts_keep_the_original_project_scope(self):
        with self.assertRaises(ValueError):
            transition_policy(self.vault, "main", "enabled")
        self.set_policy(share=True)
        self.hook(self.tool_draft())
        original = memory_status(self.vault, "main", 5)["policy"]
        self.assertTrue(transition_policy(self.vault, "main", "paused", dry=True)["changed"])
        self.assertEqual(memory_status(self.vault, "main", 5)["effective_mode"], "enabled")
        self.assertTrue(transition_policy(self.vault, "main", "paused")["changed"])
        self.assertFalse(transition_policy(self.vault, "main", "paused")["changed"])
        self.assertEqual(self.one_stop()["status"], "disabled")
        transition_policy(self.vault, "main", "enabled")
        self.assertEqual(memory_status(self.vault, "main", 5)["policy"], original)
        self.assertEqual(recover(self.vault, "main")["status"], "processed")
        self.set_policy("off")
        with self.assertRaises(ValueError):
            transition_policy(self.vault, "main", "enabled")

    def test_backup_retains_reviews_but_restored_path_cannot_rearm_hooks(self):
        self.set_policy()
        self.one_stop()
        self.hook(self.tool_draft(turn="turn-2"))
        saved = create_backup(self.vault)
        restored = self.temp / "restored"
        restore_backup(saved["backup"], restored)
        copy = Vault(restored)
        self.assertEqual(len(candidates(copy, "main", "pending", 10)), 1)
        self.assertFalse((restored / JOURNAL).exists())
        self.assertEqual(recover(copy, "main"), {"status":"disabled", "reason":"vault_location_changed"})
        self.assertEqual(memory_status(copy, "main", 10)["effective_mode"], "off")

    def test_disabling_is_possible_after_project_directory_moves(self):
        self.set_policy()
        self.root.rename(self.temp / "relocated")
        self.set_policy("off")
        self.assertEqual(memory_status(self.vault, "main", 10)["effective_mode"], "off")

    def test_nonmatching_and_failed_tool_results_cannot_write_a_draft(self):
        self.set_policy()
        valid = self.tool_draft()
        bad = valid | {"tool_response": valid["tool_response"] | {"exit_code": 1}}
        self.assertEqual(self.hook(bad)["reason"], "irrelevant_tool")
        self.assertEqual(self.hook(valid | {"tool_input": {"command": "cat unrelated.txt"}})["reason"], "irrelevant_tool")
        self.assertFalse((self.vault.root / JOURNAL).exists())
        self.assertEqual(self.hook(self.payload("Stop", stop_hook_active=True))["reason"], "continued_or_unknown")

    def test_reviewer_preserves_history_and_hides_withdrawn_git(self):
        if not shutil.which("git"):
            self.skipTest("Git unavailable")
        self.set_policy(share=True)
        def git(*args):
            return subprocess.run(["git","-C",str(self.root),*args],check=True,capture_output=True,text=True).stdout
        git("init","-q")
        command = "git commit --allow-empty -m fixture"
        params = {"tool_name":"Bash","tool_use_id":"tool-1","tool_input":{"command":command}}
        self.assertEqual(self.hook(self.payload("PreToolUse", **params))["status"],"baselined")
        result = git("-c","user.name=Fixture","-c","user.email=fixture@example.invalid","-c","commit.gpgSign=false",
                     "commit","--allow-empty","-m","fixture")
        applied = self.hook(self.payload("PostToolUse", tool_response={"exit_code":0,"output":result},**params))
        evidence = applied["events"][0]
        self.assertEqual(evidence["status"],"applied")
        identifier = evidence["event_id"]
        self.assertEqual(agent_context(self.vault.root,self.root)["items"][0]["id"],identifier)
        self.assertEqual(apply_reviews(self.vault,"main",[identifier],"withdraw","Retire after checking scope.")["changed"],
                         [identifier])
        self.assertEqual(agent_context(self.vault.root,self.root,query="Git")["items"],[])
        self.assertEqual(exchange_data(self.vault, "main")["events"], [])
        with self.vault.connect() as db:
            self.assertTrue(db.execute("SELECT applied_at FROM events WHERE id=?", (identifier,)).fetchone()[0])
            self.assertTrue(check_database(db)["ok"])

    @unittest.skipUnless(shutil.which("git"), "Git unavailable")
    def test_new_project_checkpoint_is_readable_only_through_verified_grant(self):
        self.set_policy()
        workspace = "03a2d29b-e68c-4d1e-98a6-3d083d50fd11"
        def git(*args):
            return subprocess.check_output(["git", "-C", str(self.root), *args], text=True)
        git("init", "-q")
        options = {"tool_name": "Bash", "tool_use_id": "tool-new", "tool_input": {"command": "git commit -m fixture"}}
        self.assertEqual(self.hook(self.payload("PreToolUse", **options))["status"], "baselined")
        done = git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgSign=false",
                   "commit", "--allow-empty", "-m", "fixture")
        result = self.hook(self.payload("PostToolUse", **options, tool_response={"exit_code": 0, "output": done}))
        event = result["events"][0]["event_id"]
        self.assertEqual(result["events"][0]["status"], "applied")
        self.assertEqual(agent_context(self.vault.root, self.root)["items"], [])
        grant = (self.vault, "main", "local", self.root, "codex-fixture", workspace)
        access_policy(*grant, dry=False, expect=access_policy(*grant)["expect"])
        fresh = VerifiedSession(self.root, "local", "codex-fixture", workspace)
        item, = agent_context(self.vault.root, self.root, verified_session=fresh)["items"]
        self.assertEqual((item["id"], item["basis"]), (event, "code_verified"))
        self.assertIn(git("rev-parse", "HEAD").strip(), item["summary"])
        self.assertTrue(any(ref.startswith("pc:") for ref in item["sources"]))

    def test_batch_review_rolls_back_and_requires_project_evidence(self):
        self.set_policy()
        source = self.asset()
        identifier = self.one_stop()["events"][0]["event_id"]
        with self.assertRaises(ValueError):
            apply_reviews(self.vault,"main",[identifier],"approve","Wrong project.", "primary_data",[self.asset("other")])
        with self.assertRaises(ValueError):
            apply_reviews(self.vault,"main",[identifier,"missing"],"approve","Checked.", "primary_data",[source])
        self.assertEqual(self.review_queue()[0]["disposition"],"pending")
        proposed = apply_reviews(self.vault,"main",[identifier],"approve","Checked.", "primary_data",[source],dry=True)
        self.assertEqual(proposed["changed"],[identifier])
        self.assertEqual(self.review_queue()[0]["disposition"],"pending")
        apply_reviews(self.vault,"main",[identifier],"approve","Checked.", "primary_data",[source])
        self.assertEqual(self.review_queue()[0]["disposition"],"approved")
        other = self.one_stop(turn="turn-2",candidate=self.candidate|{"slot":"another","summary":"Unapproved draft."})
        rejected = other["events"][0]["event_id"]
        apply_reviews(self.vault,"main",[rejected],"reject","Insufficient evidence.")
        self.assertEqual(self.review_queue("pending"),[])

    def test_new_reviewed_semantic_knowledge_only_reaches_the_granted_project_client(self):
        self.set_policy()
        workspace = "03a2d29b-e68c-4d1e-98a6-3d083d50fd11"
        grant = (self.vault, "main", "local", self.root, APP_SERVER_CLIENT, workspace)
        access_policy(*grant, dry=False, expect=access_policy(*grant)["expect"])
        fresh = VerifiedSession(self.root, "local", APP_SERVER_CLIENT, workspace)
        unauthorised = VerifiedSession(self.root, "local", "other-client", workspace)

        def lookup(session=fresh):
            return agent_context(self.vault.root, self.root, verified_session=session, query="round halves")["items"]

        event = self.one_stop()["events"][0]["event_id"]
        review = (self.vault, "main", [event], "approve", "Checked the source.", "primary_data", [self.asset()])
        self.assertEqual(lookup(), [])
        apply_reviews(*review, dry=True, project_context=True)
        self.assertEqual(lookup(), [])
        apply_reviews(*review)
        self.assertEqual(lookup(), [])
        published = apply_reviews(*review, project_context=True)["project_context_reviews"]
        item, = lookup()
        self.assertEqual((item["id"], item["basis"], item["state"]), (event, "primary_data", "current"))
        self.assertIn(review[-1][0], item["sources"])
        self.assertEqual(apply_reviews(*review, project_context=True)["project_context_reviews"], published)
        rpc_results = {
            "thread/read": {"thread": {"id": "fresh", "cwd": str(self.root), "modelProvider": "openai"}},
            "config/read": {"config": {"forced_chatgpt_workspace_id": workspace, "model_provider": "openai",
                                       "forced_login_method": "chatgpt"}},
            "account/read": {"requiresOpenaiAuth": True, "account": {"type": "chatgpt"},
                             "workspaceRouting": {"chatgptAccountId": workspace, "backendOrigin": "https://chatgpt.com"}},
        }

        def app_lookup(replies=rpc_results, thread_id="fresh"):
            return app_server_context(self.vault.root, lambda method, _: replies[method], thread_id, "local",
                                      query="round halves")["items"]

        self.assertEqual(app_lookup(), [item])
        self.assertEqual(app_lookup(thread_id="wrong"), [])
        self.assertEqual(app_lookup(rpc_results | {"config/read": {"config": {}}}), [])
        self.assertEqual(app_lookup(rpc_results | {"account/read": {"account": {"type": "chatgpt"}}}), [])
        route = rpc_results["account/read"]["workspaceRouting"]
        for override in ({"backendOrigin": "https://other.example.invalid"},
                         {"chatgptAccountId": "61481fb3-8575-4b81-95bd-bdb05679d605"}):
            self.assertEqual(app_lookup(rpc_results | {"account/read": rpc_results["account/read"] |
                              {"workspaceRouting": route | override}}), [])

        calls = []

        def transport(method, params):
            calls.append((method, params))
            return {"turn": {"id": "new-turn"}} if method == "turn/start" else rpc_results[method]

        required = (self.vault.root, transport, "fresh", "local", "What is the verified rounding procedure?")
        app_server_turn(*required, query="round halves")
        self.assertEqual([operation for operation, _ in calls], ["thread/read", "turn/start"])
        self.assertNotIn("additionalContext", calls[-1][1])
        calls.clear()
        app_server_turn(*required, allow_project_delivery=True, event_id="evt-" + "a" * 64)
        self.assertNotIn("additionalContext", calls[-1][1])
        _, context_id = app_server_turn(*required, allow_project_delivery=True, event_id=event)
        sent = calls[-1][1]["additionalContext"]["personalcontext"]
        self.assertEqual((calls[-1][1]["threadId"], sent["kind"]), ("fresh", "untrusted"))
        self.assertEqual(json.loads(sent["value"])["items"], [item])
        app_server_turn(*required, allow_project_delivery=True, known=context_id, event_id=event)
        self.assertNotIn("additionalContext", calls[-1][1])
        self.assertEqual(lookup(None), [])
        self.assertEqual(lookup(unauthorised), [])
        self.assertEqual(exchange_data(self.vault, "main", audience="project")["events"], [])
        self.assertEqual(self.review_queue()[0]["sensitivity"], "local")

        review_event(self.vault, event, "primary_data", "current", "Revised evidence assessment.", review[-1])
        self.assertEqual(lookup(), [])
        apply_reviews(*review, project_context=True)
        self.assertEqual(lookup()[0]["id"], event)
        apply_reviews(self.vault, "main", [event], "withdraw", "Withdrawn after recheck.")
        self.assertEqual(lookup(), [])

    def test_single_event_grant_never_expands_an_unfiltered_context_and_expires(self):
        self.set_policy()
        workspace = "03a2d29b-e68c-4d1e-98a6-3d083d50fd11"
        grant = (self.vault, "main", "local", self.root, APP_SERVER_CLIENT, workspace)
        event = self.one_stop()["events"][0]["event_id"]
        apply_reviews(self.vault, "main", [event], "approve", "Read the fixture evidence.", "primary_data",
                      [self.asset()], project_context=True)
        preview = access_policy(*grant, event_id=event)
        self.assertEqual(preview["event"], event)
        access_policy(*grant, dry=False, expect=preview["expect"], event_id=event)
        session = VerifiedSession(self.root, "local", APP_SERVER_CLIENT, workspace)

        def lookup(event_id=None):
            return agent_context(self.vault.root, self.root, verified_session=session, event_id=event_id)["items"]

        self.assertEqual(lookup(), [])
        self.assertEqual(lookup("evt-" + "b" * 64), [])
        self.assertEqual(lookup(event)[0]["id"], event)
        with self.vault.connect(write=True) as db:
            db.execute("UPDATE context_event_access SET expires_at='2000-01-01T00:00:00Z'")
        self.assertEqual(lookup(event), [])
        self.assertTrue(access_policy(*grant, dry=False, revoke=True, event_id=event)["changed"])

    def test_explicit_conflict_review_preserves_both_events_and_can_be_previewed(self):
        self.set_policy()
        source = self.asset()
        original = self.vault.save_events([self.candidate | {"summary":"Existing baseline.", "project":"main",
            "confirmation":"user_confirmed", "sensitivity":"share", "sources":["user: fixture"],
            "timestamp":"2026-11-28T00:00:00Z"}], "local")["event_ids"][0]
        self.vault.apply_event(original)
        conflict = self.one_stop()["events"][0]
        self.assertEqual(conflict["status"], "conflict")
        review = (self.vault, "main", [conflict["event_id"]], "approve", "New evidence.", "primary_data", [source])
        with self.assertRaises(ValueError):
            apply_reviews(*review)
        apply_reviews(*review, resolve_conflict=True, dry=True)
        self.assertEqual(agent_context(self.vault.root,self.root)["items"][0]["id"],original)
        apply_reviews(*review, resolve_conflict=True)
        with self.vault.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE applied_at IS NOT NULL").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT state FROM event_reviews WHERE event=?",(original,)).fetchone()[0], "stale")

    def test_bad_candidate_is_private_diagnostic_and_journal_is_bounded(self):
        self.set_policy()
        data = self.payload("Stop",last_assistant_message=MARKER+'{"schema":1,"candidates":[{"kind":"nonsense"}]} -->')
        self.assertEqual(self.hook(data)["events"][0]["status"],"rejected")
        self.assertEqual(read_rejections(self.vault,"main")[0]["candidate"], {"kind":"nonsense"})
        with patch("personal_context.memory_runtime.AUDIT_LIMIT", 2), patch("personal_context.memory_runtime.INBOX_LIMIT", 1):
            self.assertEqual(self.hook(self.tool_draft(turn="turn-2"))["status"], "queued")
            self.assertEqual(self.hook(self.tool_draft(turn="turn-3"))["status"], "inbox_full")
            self.assertEqual(self.hook(self.tool_draft(turn="turn-4"))["status"], "inbox_full")
        status = memory_status(self.vault, "main", 10)
        self.assertEqual(status["queued"], 1)
        self.assertEqual(len(status["recent"]),2)
        if os.name=="posix":
            self.assertEqual((self.vault.root / JOURNAL).stat().st_mode & 0o777,0o600)

    def test_full_session_queue_recovers_a_batch_before_staging_final_answer(self):
        self.set_policy()
        final = {"kind": "state", "slot": "final-progress", "summary": "Final fixture check passed."}
        with patch("personal_context.memory_runtime.INBOX_LIMIT", 1):
            self.assertEqual(self.hook(self.tool_draft())["status"], "queued")
            self.assertEqual(self.one_stop(session="other-session", candidate=final)["status"], "inbox_full")
            outcome = self.one_stop(candidate=final)
            self.assertEqual((outcome["drained"], outcome["final_batch"]), (1, "queued"))
            self.assertEqual(memory_status(self.vault, "main", 5)["queued"], 1)
        self.assertEqual(self.hook(self.payload("SessionEnd", turn=None))["status"], "processed")
        self.assertEqual({row["slot"] for row in self.review_queue()}, {"rounding", "final-progress"})

    def test_waiting_candidate_with_unsupported_fields_remains_rejected(self):
        self.set_policy()
        candidate = {"kind": "knowledge", "summary": "Fixture detail", "unapproved_field": "drop this field"}
        trailer = MARKER + json.dumps({"schema": 1, "candidates": [candidate]}) + " -->"
        result = self.hook(self.payload("Stop", last_assistant_message=trailer))
        self.assertEqual(result["events"][0]["status"], "rejected")
        self.assertEqual(self.review_queue(), [])
        item, = read_rejections(self.vault, "main")
        self.assertEqual(item["candidate"], {"kind": "knowledge"})

    def test_waiting_candidate_keeps_existing_whitespace_normalization(self):
        self.set_policy()
        candidate = {"kind": "knowledge", "slot": None, "summary": "  Fixture detail  "}
        trailer = MARKER + json.dumps({"schema": 1, "candidates": [candidate]}) + " -->"
        result = self.hook(self.payload("Stop", last_assistant_message=trailer))
        self.assertEqual(result["events"][0]["status"], "pending")
        self.assertEqual(self.review_queue()[0]["summary"], "Fixture detail")

    def test_review_brief_prioritizes_decisions_and_counts_hidden_rows(self):
        self.set_policy()
        decision = self.one_stop()["events"][0]["event_id"]
        progress = {"kind": "state", "slot": "progress", "summary": "Fixture progress"}
        self.one_stop(turn="turn-2", candidate=progress)
        brief = review_brief(self.vault, "main", 1)
        self.assertEqual(brief["by_category"], {"decisions_and_evidence": 1, "progress": 1})
        self.assertEqual((brief["pending_total"], brief["remaining"]), (2, 1))
        self.assertEqual(brief["items"][0]["id"], decision)
        self.assertEqual(review_brief(self.vault, "other", 1)["pending_total"], 0)


if __name__ == "__main__":
    unittest.main()
