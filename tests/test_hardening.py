import contextlib
import hashlib
import io
import json
from pathlib import Path
import platform
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from personal_context.backup import DB_MEMBER, create_backup, restore_backup
from personal_context.cli import main, validate
from personal_context.collect import collect
from personal_context.context import context, export
from personal_context.exchange import export_exchange
from personal_context.store import Vault


REPO = Path(__file__).resolve().parents[1]
STAMP = "2026-11-28T10:00:00+08:00"


class BackupTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.vault = Vault(self.root / "original")
        self.vault.initialize("UTC")
        system = platform.system().lower()
        launcher = "windows-py" if system == "windows" else "posix"
        self.vault.save_device("work", system, None, launcher, "online")
        self.vault.save_project("demo", "Research", "research", "active", [])
        self.vault.save_project("other", "Other project", "research", "active", [])
        self.source = self.root / "raw-project"
        self.source.mkdir()
        (self.source / "raw.csv").write_text("value\n1\n")
        self.vault.save_location("demo", "work", str(self.source), "")
        self.vault.ingest(collect("files", self.source), "work", "demo")
        with self.vault.connect() as db:
            self.asset = db.execute("SELECT id FROM assets").fetchone()[0]
        base = {"project": "demo", "kind": "decision", "timestamp": STAMP,
                "sources": [self.asset, "review: internal evidence location"],
                "confirmation": "verified", "sensitivity": "share"}
        self.events = [
            base | {"summary": "Public result"},
            base | {"summary": "Local only result", "sensitivity": "local"},
            base | {"summary": "Pending result"},
        ]
        ids = self.vault.save_events(self.events, "work")["event_ids"]
        for event_id in ids[:2]:
            self.vault.apply_event(event_id)
        imports = self.vault.root / "imports"
        imports.mkdir()
        self.summary = imports / "reviewed-summary.json"
        self.summary.write_text(json.dumps({"schema": 1, "events": self.events}), encoding="utf-8")
        (imports / "conversations.json").write_text("[]", encoding="utf-8")
        (imports / "unexpected-summary.json").write_text('{"schema":1,"events":[],"unexpected":true}', encoding="utf-8")
        (self.vault.root / "exports" / "existing.md").write_text("existing export", encoding="utf-8")

    def command(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            status = main(["--vault", str(self.vault.root), *map(str, args)])
        return status, stdout.getvalue(), stderr.getvalue()

    def test_online_backup_integrity_with_live_wal(self):
        with contextlib.closing(sqlite3.connect(self.vault.db_path)) as writer:
            self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute("UPDATE projects SET title='Committed in WAL' WHERE id='demo'")
            writer.commit()
            self.assertGreater(Path(str(self.vault.db_path) + "-wal").stat().st_size, 0)
            writer.execute("UPDATE projects SET title='Uncommitted' WHERE id='demo'")
            saved = create_backup(self.vault)
            db_path = Path(saved["backup"]) / DB_MEMBER
            with contextlib.closing(sqlite3.connect(db_path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
                self.assertEqual(db.execute("SELECT title FROM projects WHERE id='demo'").fetchone()[0],
                                 "Committed in WAL")
            self.assertFalse(Path(str(db_path) + "-wal").exists())

    def test_backup_restore_cli_counts_materials_and_dry_run(self):
        code, output, error = self.command("backup")
        self.assertEqual((code, error), (0, ""))
        result = json.loads(output)
        backup = Path(result["backup"])
        self.assertEqual(set(result["files"]), {DB_MEMBER, "INDEX.md", "imports/reviewed-summary.json"})
        self.assertEqual(result["skipped_imports"], 2)
        self.assertEqual(json.loads(self.command("backup", "list")[1])["backups"][0]["backup"], str(backup))
        output = self.root / "restored"
        code, preview, _ = self.command("restore", backup, "--to", output, "--dry-run")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(preview)["dry_run"])
        self.assertFalse(output.exists())
        code, restored, error = self.command("restore", backup, "--to", output)
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(json.loads(restored)["counts"], result["counts"])
        self.assertEqual(result["counts"], {"projects": 2, "locations": 1, "assets": 1,
                                           "observations": 1, "sources": 1, "events": 3})
        self.assertEqual((output / "imports" / self.summary.name).read_bytes(), self.summary.read_bytes())
        self.assertEqual(list((output / "exports").iterdir()), [])
        self.assertTrue(validate(Vault(output))["ok"])
        with Vault(output).connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE applied_at IS NOT NULL").fetchone()[0], 2)

    def test_restored_markdown_matches_original_at_same_generation_time(self):
        saved = create_backup(self.vault)
        target = self.root / "restored"
        restore_backup(saved["backup"], target)
        with patch("personal_context.context.now", return_value=STAMP):
            for mode, audience in (("brief", "share"), ("detail", "local")):
                with self.subTest(mode=mode, audience=audience):
                    before = context(self.vault, "demo", mode, audience, 8000)
                    after = context(Vault(target), "demo", mode, audience, 8000)
                    self.assertEqual(after, before)
                    self.assertIn("Public result", after)

    def test_restore_rejects_checksum_and_database_corruption(self):
        saved = create_backup(self.vault)
        backup = Path(saved["backup"])
        path = backup / DB_MEMBER
        with path.open("r+b") as stream:
            old = stream.read(1)
            stream.seek(0)
            stream.write(bytes((old[0] ^ 1,)))
        target = self.root / "invalid"
        with self.assertRaisesRegex(ValueError, "校验失败"):
            restore_backup(backup, target)
        self.assertFalse(target.exists())
        manifest = backup / "manifest.json"
        metadata = json.loads(manifest.read_text())
        metadata["files"][DB_MEMBER]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        manifest.write_text(json.dumps(metadata), encoding="utf-8")
        with self.assertRaises(sqlite3.DatabaseError):
            restore_backup(backup, target, dry=True)
        self.assertFalse(target.exists())

    def test_restore_rejects_schema_and_unapproved_member_paths(self):
        saved = create_backup(self.vault)
        backup = Path(saved["backup"])
        manifest = backup / "manifest.json"
        metadata = json.loads(manifest.read_text())
        invalid = metadata | {"db_schema": 2}
        manifest.write_text(json.dumps(invalid), encoding="utf-8")
        target = self.root / "invalid"
        with self.assertRaisesRegex(ValueError, "版本"):
            restore_backup(backup, target)
        metadata["files"]["../outside"] = {"size": 0, "sha256": "a" * 64}
        manifest.write_text(json.dumps(metadata), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "无效成员"):
            restore_backup(backup, target)
        db_path = backup / DB_MEMBER
        with contextlib.closing(sqlite3.connect(db_path)) as db:
            db.execute("DROP TABLE settings")
        metadata["files"].pop("../outside")
        data = db_path.read_bytes()
        metadata["files"][DB_MEMBER] = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        manifest.write_text(json.dumps(metadata), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "所需结构"):
            restore_backup(backup, target, dry=True)
        self.assertFalse(target.exists())

    def test_publish_failure_and_existing_target_leave_original_intact(self):
        saved = create_backup(self.vault)
        original = self.vault.db_path.read_bytes()
        with self.assertRaisesRegex(ValueError, "目标已存在"):
            restore_backup(saved["backup"], self.vault.root)
        target = self.root / "new-vault"
        real_rename = Path.rename

        def fail_at_database(path, destination):
            if path.name == ".state":
                raise OSError("synthetic publish failure")
            return real_rename(path, destination)

        with patch.object(Path, "rename", fail_at_database):
            with self.assertRaisesRegex(OSError, "synthetic publish failure"):
                restore_backup(saved["backup"], target)
        self.assertFalse(target.exists())
        self.assertEqual(self.vault.db_path.read_bytes(), original)
        self.assertTrue(validate(self.vault)["ok"])

    def test_exchange_independent_json_source_relationship_and_visibility(self):
        path = self.root / "exchange.json"
        code, stats, error = self.command("export", "--project", "demo", "--output", path)
        self.assertEqual((code, error), (0, ""))
        payload = path.read_text(encoding="utf-8")
        parsed = json.loads(payload)
        self.assertEqual((parsed["format"], parsed["version"]), ("personalcontext.exchange", 1))
        self.assertEqual([p["id"] for p in parsed["projects"]], ["demo"])
        self.assertEqual([event["summary"] for event in parsed["events"]], ["Public result"])
        self.assertEqual(parsed["events"][0]["sources"], [{"type": "asset", "id": self.asset}, {"type": "review"}])
        self.assertEqual(parsed["sources"], [{"id": self.asset, "kind": "file", "project_ids": ["demo"]}])
        self.assertEqual(json.loads(stats)["events"], 1)
        for forbidden in ("Local only result", "Pending result", "internal evidence location", "raw.csv"):
            self.assertNotIn(forbidden, payload)
        with self.assertRaisesRegex(ValueError, "目标已存在"):
            export_exchange(self.vault, path)
        self.assertEqual(path.read_text(encoding="utf-8"), payload)

    def test_private_paths_are_rejected_inside_git_worktree(self):
        repo = self.root / "worktree"
        repo.mkdir()
        (repo / ".git").write_text("gitdir: ../alternate-root\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Git 工作树"):
            Vault(repo / "nested" / "vault")
        with self.assertRaisesRegex(ValueError, "Git 工作树"):
            create_backup(self.vault, repo / "backups")
        with self.assertRaisesRegex(ValueError, "Git 工作树"):
            export_exchange(self.vault, repo / "private.json")
        with self.assertRaisesRegex(ValueError, "Git 工作树"):
            export(self.vault, "private", repo / "private.md", False)


@unittest.skipUnless(shutil.which("git"), "Git unavailable")
class GitGuardTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.git("init", "-q")
        shutil.copyfile(REPO / ".gitignore", self.root / ".gitignore")

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, text=True, capture_output=True, check=True).stdout

    def put(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def guard(self, *args):
        return subprocess.run([sys.executable, "-B", str(REPO / "scripts" / "check_git.py"), *args],
                              cwd=self.root, text=True, capture_output=True)

    def test_commit_candidate_ignores_private_paths_and_keeps_normal_fixtures(self):
        for name in (".env.local", "experiment/vault/index.json", "scratch/auth.json", "scratch/my.pem",
                     "ChatGPT Data Export.zip", "docs/.DS_Store", "scratch/index.sqlite3-wal"):
            self.put(name, "ignored synthetic file")
        self.put(".env.example", "OPENAI_API_KEY=your_api_key_here\n")
        self.put("tests/sample.json", '{"example": true}')
        self.put("src/research.py", "VALUE = 1\n")
        approved = {".gitignore", ".env.example", "tests/sample.json", "src/research.py", "commit-list.txt"}
        self.put("commit-list.txt", "\n".join(sorted(approved)))
        visible = set(self.git("ls-files", "--others", "--exclude-standard").splitlines())
        self.assertEqual(visible, approved)
        self.assertEqual(self.guard("--files-from", "commit-list.txt", "--require-complete").returncode, 0)
        self.git("add", "--", *sorted(approved))
        self.assertEqual(self.guard().returncode, 0)

    def test_staged_check_rejects_forced_and_renamed_private_data_without_leaking_values(self):
        self.put("scratch/.env.local", "synthetic ignored file")
        with ZipFile(self.root / "opaque.zip", "w") as stream:
            stream.writestr("bundle/conversations-001.json", "[]")
        dummy = "gh" + "p_" + "3x" * 18
        self.put("ordinary.txt", dummy)
        self.git("add", "-f", "--", "scratch/.env.local")
        self.git("add", "--", "opaque.zip", "ordinary.txt")
        self.put("ordinary.txt", "worktree no longer contains the staged value")
        result = self.guard()
        self.assertEqual(result.returncode, 1)
        self.assertIn("scratch/.env.local", result.stderr)
        self.assertIn("opaque.zip", result.stderr)
        self.assertIn("ordinary.txt", result.stderr)
        self.assertNotIn(dummy, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
