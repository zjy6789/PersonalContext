from concurrent.futures import ThreadPoolExecutor
import contextlib
import io
import json
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from personal_context.cli import main, validate
from personal_context.collect import collect
from personal_context.context import context, export
from personal_context.remote import probe
from personal_context.store import Vault


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")
    return path


class AppTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.vault = Vault(self.root / "vault")
        self.vault.initialize("UTC")
        self.platform = platform.system().lower()
        self.launcher = "windows-py" if self.platform == "windows" else "posix"
        self.vault.save_device("work", self.platform, None, self.launcher, "online")
        self.vault.save_project("demo", "Research", "research", "active", ["maybe"])
        self.source = self.root / "research"
        self.source.mkdir()
        self.vault.save_location("demo", "work", str(self.source), "github.com/example/research")

    def command(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(["--vault", str(self.vault.root), *args])
        return code, out.getvalue(), err.getvalue()

    def saved(self, **changes):
        return {"project": "demo", "kind": "decision", "summary": "Preserve the baseline",
                "timestamp": "2026-11-23T10:00:00+08:00", "confirmation": "verified",
                "sensitivity": "share", "sources": ["review: paired runs"], **changes}

    def test_idempotent_init_and_registration(self):
        self.vault.initialize("UTC")
        self.vault.save_project("demo", "Research", "research", "active", ["maybe"])
        self.vault.save_location("demo", "work", str(self.source), "github.com/example/research")
        code, output, _ = self.command("project", "list")
        self.assertEqual(code, 0)
        self.assertEqual(len(json.loads(output)), 1)
        self.assertTrue(validate(self.vault)["ok"])

    def test_dry_run_and_explicit_detection(self):
        code, _, err = self.command("project", "register", "preview", "--title", "Preview", "--dry-run")
        self.assertEqual((code, err), (0, ""))
        self.assertNotIn("preview", self.command("project", "list")[1])
        result = json.loads(self.command("project", "detect", "--id", "demo")[1])
        self.assertEqual(result["method"], "explicit")

    def test_cross_device_location_and_alias_candidates(self):
        win = r"G:\code\research"
        self.vault.save_device("win", "windows", "win-alias", "windows-py", "online")
        self.vault.save_location("demo", "win", win, "")
        self.vault.save_location("demo", "win", win.upper(), "")
        with self.vault.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM locations").fetchone()[0], 2)
            self.assertEqual(self.vault.matches(db, "win", r"\\?\g:\CODE\research\part"), ("path", ["demo"]))
            self.assertEqual(self.vault.matches(db, "win", r"G:\no\maybe"), ("alias", ["demo"]))
            self.assertEqual(self.vault.matches(db, "win", r"G:\code\other", "github.com/example/research"),
                             ("git", ["demo"]))

    def test_codex_families_corruption_and_deduplication(self):
        root = self.root / ".codex"
        record = {"timestamp": "2026-11-23T10:00:00Z", "type": "session_meta",
                  "payload": {"id": "session-demo", "cwd": str(self.source), "base_instructions": "sensitive prompt"}}
        write(root / "archived_sessions" / "rollout-one.jsonl", json.dumps(record) + "\n")
        write(root / "sessions" / "rollout-damaged.jsonl", "{")
        write(root / "session_index.jsonl", '{"id":"session-demo","thread_name":"raw title"}\n')
        with contextlib.closing(sqlite3.connect(root / "state_5.sqlite")) as db, db:
            db.execute("CREATE TABLE threads (id,cwd,updated_at,archived)")
            db.execute("INSERT INTO threads VALUES (?,?,?,?)", ("session-demo", str(self.source), 1760000000, 1))
        with contextlib.closing(sqlite3.connect(root / "thread_history_1.sqlite")) as db, db:
            db.execute("CREATE TABLE thread_turns (thread_id,started_at,completed_at)")
            db.execute("INSERT INTO thread_turns VALUES (?,?,?)", ("session-demo", 1760000000, 1760000200))
        manifest = collect("codex", root)
        self.assertEqual(len(manifest["records"]), 4)
        self.assertTrue(manifest["notes"])
        self.assertNotIn("sensitive prompt", json.dumps(manifest))
        self.assertNotIn("raw title", json.dumps(manifest))
        self.assertTrue(any(r.get("archived") for r in manifest["records"]))
        first = self.vault.ingest(manifest, "work", "demo", dry=True)
        self.assertEqual((first["assets_added"], first["observations_added"]), (1, 4))
        self.assertEqual(validate(self.vault)["ok"], True)
        first = self.vault.ingest(manifest, "work", "demo")
        self.assertEqual((first["assets_added"], first["project_links_added"]), (1, 1))
        self.assertEqual(self.vault.ingest(manifest, "work", "demo")["observations_added"], 0)

    def test_chatgpt_zip_multipart_and_incremental(self):
        primary = {"id": "conversation-a", "create_time": 1760000000,
                   "mapping": {"message": {"content": "private text"}}, "title": "private name"}
        second = {"id": "conversation-b", "mapping": {}}
        z = self.root / "export.zip"
        synthetic_private_value = "test-private-data"
        with zipfile.ZipFile(z, "w") as archive:
            archive.writestr("../conversations.json", json.dumps([{"id":"wrong"}]))
            archive.writestr("package/conversations-000.json", json.dumps([primary]))
            archive.writestr("package/conversations-999.json", "{")
            archive.writestr("package/conversations-001.json", json.dumps({"conversations": [primary, second]}))
            archive.writestr("user.json", json.dumps({"password": synthetic_private_value}))
        manifest = collect("chatgpt", z)
        self.assertEqual(len(manifest["records"]), 3)
        self.assertTrue(any("conversations-999.json" in note for note in manifest["notes"]))
        for excluded in ("private text", "private name", synthetic_private_value):
            self.assertNotIn(excluded, json.dumps(manifest))
        self.assertEqual(self.vault.ingest(manifest, "work")["assets_added"], 2)
        path = write(self.root / "conversations.json", json.dumps([primary, {"id": "conversation-c"}]))
        self.assertEqual(self.vault.ingest(collect("chatgpt", path), "work")["assets_added"], 1)

    def test_corrupted_chatgpt_json_creates_diagnostic(self):
        file = write(self.root / "conversations.json", "{")
        manifest = collect("chatgpt", file)
        self.assertFalse(manifest["records"])
        self.assertTrue(manifest["notes"])

    def test_credentials_and_symlinks_are_excluded(self):
        write(self.source / ".env", "PASSWORD=test")
        write(self.source / "credentials.json", "{}")
        outside = write(self.root / "external.csv", "title\nX")
        write(self.source / "results.csv", "title\nY")
        with contextlib.suppress(OSError, NotImplementedError):
            (self.source / "alias.csv").symlink_to(outside)
        manifest = collect("files", self.source)
        self.assertEqual([row["relative"] for row in manifest["records"]], ["results.csv"])
        with self.assertRaises(ValueError):
            collect("chatgpt", self.source / "credentials.json")
        with self.assertRaises(ValueError):
            self.vault.save_events([self.saved(summary="password: sample-password")], "work")

    def test_malicious_manifest_outside_root_and_remote_scope(self):
        manifest = collect("files", self.source)
        manifest["records"].append({"kind": "file", "locator": str(self.root / "elsewhere.csv"),
                                    "external_id": str(self.root / "elsewhere.csv")})
        with self.assertRaisesRegex(ValueError, "采集范围"):
            self.vault.ingest(manifest, "work")
        self.vault.save_device("win", "windows", "win-alias", "windows-py", "unknown")
        self.vault.set_scope("win", "files", r"G:\scope")
        code, _, error = self.command("import", "files", r"G:\scope-other", "--device", "win", "--remote")
        self.assertEqual(code, 2)
        self.assertIn("超出", error)

    def test_import_summary_pending_then_apply_and_reapply(self):
        summary = write(self.root / "summary.json", json.dumps({"schema": 1, "events": [self.saved()]}))
        args = ("import", "summary", str(summary), "--device", "work")
        code, output, _ = self.command(*args)
        self.assertEqual(code, 0)
        event_id = json.loads(output)["event_ids"][0]
        self.assertNotIn("Preserve", context(self.vault, "demo", "brief", "share", 2500))
        self.assertTrue(self.vault.apply_event(event_id, dry=True)["newly_applied"])
        self.assertTrue(self.vault.apply_event(event_id)["newly_applied"])
        self.assertFalse(self.vault.apply_event(event_id)["newly_applied"])
        self.assertEqual(json.loads(self.command(*args)[1])["added"], 0)
        self.assertIn("Preserve", context(self.vault, "demo", "brief", "share", 2500))

    def test_concurrent_event_retry(self):
        item = self.saved()
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.vault.save_events([item], "work"), range(8)))
        self.assertEqual(sum(item["added"] for item in results), 1)
        self.assertEqual(len({row["event_ids"][0] for row in results}), 1)

    def test_context_budget_visibility_and_authority(self):
        events = [
            self.saved(slot="policy"),
            self.saved(slot="policy", timestamp="2026-11-24T10:00:00Z",
                       summary="Recovered weaker evidence", confirmation="recovered"),
            self.saved(sensitivity="local", summary="Local only detail"),
            self.saved(kind="experiment", summary="x"*900),
            self.saved(kind="gap", confirmation="missing", summary="Raw data still missing"),
        ]
        for event_id in self.vault.save_events(events, "work")["event_ids"]:
            self.vault.apply_event(event_id)
        brief = context(self.vault, "demo", "brief", "share", 400)
        self.assertLessEqual(len(brief), 400)
        self.assertIn("Preserve the baseline", brief)
        self.assertIn("已达到字符上限", brief)
        self.assertNotIn("Recovered weaker evidence", brief)
        self.assertNotIn("Local only detail", brief)
        detail = context(self.vault, "demo", "detail", "local", 3000)
        self.assertIn("Local only detail", detail)
        self.assertIn("Recovered weaker evidence", detail)
        self.assertIn("**缺失**", detail)

    def test_output_replacement_is_scoped(self):
        output = self.vault.root / "exports" / "project.md"
        export(self.vault, "first", output, True)
        self.assertEqual(output.read_text(), "first")
        export(self.vault, "second", output, True)
        self.assertEqual(output.read_text(), "second")
        with self.assertRaises(ValueError):
            export(self.vault, "third", self.source / "README.md", True)
        with self.assertRaises(ValueError):
            export(self.vault, "third", output, False)

    def test_ssh_timeout_keeps_useful_state(self):
        self.vault.save_device("win", "windows", "win-alias", "windows-py", "unknown")
        with patch("personal_context.remote.subprocess.run", side_effect=subprocess.TimeoutExpired("ssh", 3)):
            with self.assertRaisesRegex(ValueError, "超时"):
                probe({"target": "win-alias", "launcher": "windows-py"}, 3)
            self.assertEqual(self.command("device", "check", "win", "--timeout", "3")[0], 2)
        self.assertIn("unverified", self.command("device", "list")[1])
        self.assertTrue(validate(self.vault)["ok"])

    def test_integrity_check_detects_source_reference_corruption(self):
        item = self.saved(sources=["pc:" + "a"*64])
        with self.assertRaisesRegex(ValueError, "未知"):
            self.vault.save_events([item], "work")
        event_id = self.vault.save_events([self.saved()], "work")["event_ids"][0]
        with self.vault.connect(write=True) as db:
            db.execute("UPDATE events SET sources=? WHERE id=?", (json.dumps(item["sources"]), event_id))
        self.assertFalse(validate(self.vault)["ok"])

    @unittest.skipUnless(__import__("shutil").which("git"), "Git unavailable")
    def test_git_metadata_and_incremental_commits(self):
        env = dict(os.environ, GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.org",
                   GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.org")
        def git(*args):
            subprocess.run(["git", "-C", str(self.source), *args], check=True, env=env, capture_output=True)
        git("init")
        git("remote", "add", "origin", "https://user@example.org/owner/repo.git")
        git("commit", "--allow-empty", "-m", "omitted subject 1")
        manifest = collect("git", self.source)
        self.assertEqual(manifest["records"][0]["git"], "example.org/owner/repo")
        self.assertNotIn("omitted subject", json.dumps(manifest))
        self.assertEqual(self.vault.ingest(manifest, "work")["assets_added"], 1)
        git("commit", "--allow-empty", "-m", "omitted subject 2")
        self.assertEqual(self.vault.ingest(collect("git", self.source), "work")["assets_added"], 1)


if __name__ == "__main__":
    unittest.main()
