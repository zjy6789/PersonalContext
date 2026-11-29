"""A shell client can onboard and stage knowledge without a Codex runtime."""

from io import BytesIO
import json
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from personal_context.agent_context import agent_context
from personal_context.codex_integration import codex_integration
from personal_context.memory_lifecycle import policy, submit, transition_policy
from personal_context.memory_review import candidates
from personal_context.store import Vault, packed


class ClientProtocolTest(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.area = Path(area.name).resolve()
        self.root, self.child, self.unknown = (self.area / label for label in ("study", "study/nested", "unlisted"))
        for directory in (self.root, self.child, self.unknown):
            directory.mkdir()
        self.vault = self.new_vault("register", nested=True)
        self.batch = {"format": "personalcontext.memory-candidates", "version": 1, "session_id": "native-session",
                      "turn_id": "turn-1", "candidates": [{"kind": "decision", "slot": "sample",
                                                            "summary": "Keep a frozen baseline before comparison."}]}

    def new_vault(self, name, *, nested=False):
        vault = Vault(self.area / name)
        vault.initialize("UTC")
        vault.save_device("local", platform.system().lower(), None, "posix", "online")
        for project, root in [("study", self.root)] + ([("nested", self.child)] if nested else []):
            vault.save_project(project, project, "fixture", "current", [])
            vault.save_location(project, "local", str(root), "")
        return vault

    def enable(self, vault=None):
        args = (vault or self.vault, "study", "local", self.root, "enabled", False)
        policy(*args, dry=False, expected=policy(*args, dry=True)["expect"])

    def resolve(self, cwd=None, **kwargs):
        return agent_context(self.vault.root, cwd or self.root, **kwargs)

    def send(self, batch=None, cwd=None, *, dry=False):
        stream = BytesIO(packed(batch if batch is not None else self.batch).encode())
        return submit(stream, self.vault, "study", "local", self.root, cwd or self.root, "example-agent", dry=dry)

    def asset(self, project, root, name):
        locator = str(root / name)
        self.vault.ingest({"schema": 1, "kind": "files", "root": str(root),
                           "records": [{"kind": "file", "external_id": locator, "locator": locator}]},
                          "local", project)
        with self.vault.connect() as db:
            return db.execute("SELECT asset FROM asset_projects WHERE project=?", (project,)).fetchone()[0]

    def cli(self, *args, input=None):
        entry = Path(__file__).resolve().parents[1] / "pctx"
        return json.loads(subprocess.check_output([sys.executable, "-B", str(entry), "--vault", str(self.vault.root),
                                                   *args], cwd=self.root, input=input))

    def test_substantive_action_and_policy_are_read_only(self):
        before = self.vault.db_path.read_bytes()
        with patch("personal_context.onboarding.temporary", return_value=False):
            self.assertNotIn("onboarding", self.resolve())
            self.assertEqual(self.resolve(work="substantive")["onboarding"]["action"], "ask_enable")
            unknown = self.resolve(self.unknown, work="substantive")
            self.assertEqual((unknown["project_id"], unknown["onboarding"]["action"]), (None, "ask_register"))
            self.assertEqual(self.resolve(project="study", work="substantive")["onboarding"]["action"], "none")
        self.assertEqual(self.vault.db_path.read_bytes(), before)
        self.enable()
        self.assertEqual(self.resolve(work="substantive")["onboarding"]["reason"], "enabled")
        transition_policy(self.vault, "study", "paused")
        self.assertEqual(self.resolve(work="substantive")["onboarding"]["reason"], "paused")
        policy(self.vault, "study", "local", self.root, "off", False, dry=False)
        self.assertEqual(self.resolve(work="substantive")["onboarding"]["reason"], "disabled_by_operator")

    def test_routine_temporary_test_and_unavailable_never_prompt(self):
        for work in ("routine", "temporary", "test", "substantive"):
            with self.subTest(work=work):
                self.assertEqual(self.resolve(self.unknown, work=work)["onboarding"]["action"], "none")
        missing = agent_context(self.area / "missing", self.root, work="substantive")
        self.assertEqual((missing["status"], missing["onboarding"]["action"]), ("unavailable", "none"))

    def test_cli_onboarding_passes_registered_identity_and_suppresses_test_prompts(self):
        self.enable()
        result = self.cli("context", "resolve", "--cwd", str(self.root), "--onboarding", "substantive")
        self.assertEqual((result["project_id"], result["onboarding"]["reason"]), ("study", "enabled"))
        test = self.cli("context", "resolve", "--cwd", str(self.unknown), "--onboarding", "test")
        self.assertEqual((test["project_id"], test["onboarding"]["action"]), (None, "none"))

    def test_split_vault_checks_only_binding_and_preserves_context_budget(self):
        capture = self.new_vault("capture")
        self.enable(capture)
        path = str(capture.root)
        result = self.resolve(work="substantive", maintenance_vaults=[path], budget=360)
        self.assertEqual(result["onboarding"], {"action": "none", "reason": "enabled", "maintenance": "enabled"})
        self.assertLessEqual(len(packed(result)) + 1, 360)
        self.assertEqual(self.resolve(self.child, work="substantive", maintenance_vaults=[path])["project_id"], "nested")
        unchanged = self.resolve(work="substantive", maintenance_vaults=[path], known=result["context_id"], budget=360)
        self.assertTrue(unchanged["unchanged"])
        transition_policy(capture, "study", "paused")
        self.assertFalse(self.resolve(work="substantive", maintenance_vaults=[path], known=result["context_id"],
                                      budget=360)["unchanged"])
        broken = self.resolve(work="substantive", maintenance_vaults=[str(self.area / "missing")])
        self.assertEqual(broken["onboarding"]["reason"], "maintenance_vault_unavailable")
        with self.assertRaises(ValueError):
            self.resolve(work="substantive", maintenance_vaults=["relative/vault"])

    def test_scope_and_packet_validation(self):
        self.assertEqual(self.send()["status"], "disabled")
        self.enable()
        for path in (self.unknown, self.child):
            self.assertEqual(self.send(cwd=path)["status"], "disabled")
        file = self.root / "baseline.md"
        file.touch()
        with self.assertRaisesRegex(ValueError, "须为目录"):
            self.send(cwd=file)
        for wrong in (self.batch | {"version": 2}, self.batch | {"project_id": "nested"},
                      self.batch | {"candidates": [{}] * 5}):
            with self.assertRaises(ValueError):
                self.send(wrong)
        source = self.asset("nested", self.child, "note.md")
        with self.assertRaisesRegex(ValueError, "当前项目"):
            self.send(self.batch | {"source_ids": [source]})
        self.assertFalse(candidates(self.vault, "study", "all", 8))

    def test_cli_round_trip_dry_run_dedup_and_operator_review(self):
        self.enable()
        source = self.asset("study", self.root, "note.md")
        message = packed(self.batch | {"source_ids": [source]}).encode()
        args = ("memory", "submit", "--project", "study", "--device", "local", "--project-root", str(self.root),
                "--cwd", str(self.root), "--client", "example-agent")
        self.assertEqual(self.cli(*args, "--dry-run", input=message)["events"][0]["status"], "pending")
        self.assertEqual(self.cli("memory", "review-brief", "--project", "study")["pending_total"], 0)
        saved = self.cli(*args, input=message)["events"][0]
        self.assertEqual(self.cli(*args, input=message)["events"], [saved | {"status": "duplicate"}])
        item = self.cli("memory", "review-brief", "--project", "study")["items"][0]
        self.assertEqual(item["basis"], "ai_unverified")
        self.assertIn(source, item["sources"])
        self.assertIn("review: example-agent turn turn-1", item["sources"])
        self.assertFalse(self.resolve()["items"])
        self.cli("memory", "approve", "--project", "study", saved["event_id"], "--basis", "code_verified",
                 "--source", source, "--note", "Compared the baseline in the fixture")
        self.assertEqual(candidates(self.vault, "study", "approved", 8)[0]["sensitivity"], "local")
        self.assertFalse(self.resolve()["items"])

    def test_cannot_self_certify_or_turn_a_conflict_into_a_fact(self):
        self.enable()
        good = self.batch["candidates"][0]
        forged = self.batch | {"candidates": [good | {"sensitivity": "share"}]}
        self.assertEqual(self.send(forged)["events"][0]["status"], "rejected")
        source = self.asset("study", self.root, "note.md")
        saved = self.send()["events"][0]["event_id"]
        self.cli("memory", "approve", "--project", "study", saved, "--basis", "code_verified",
                 "--source", source, "--note", "Verified local evidence")
        competing = self.batch | {"candidates": [good | {"summary": "Replace the fixed baseline with a rolling one."}]}
        self.assertEqual(self.send(competing)["events"][0]["status"], "conflict")
        self.assertEqual(candidates(self.vault, "study", "approved", 8)[0]["id"], saved)

    def test_codex_preview_delegates_decision_without_installing(self):
        home = self.area / "codex-home"
        preview = codex_integration("install", home, self.vault.root, command=["pctx"], dry=True,
                                   maintenance_vaults=[self.area / "capture vault"])
        self.assertIn("--onboarding substantive", preview["managed_block"])
        self.assertIn("--maintenance-vault", preview["managed_block"])
        self.assertIn("onboarding.action", preview["managed_block"])
        self.assertFalse(home.exists())
