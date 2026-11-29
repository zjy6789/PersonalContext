from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch

from personal_context.agent_context import agent_context
from personal_context.backup import create_backup, restore_backup
from personal_context.codex_integration import AGENTS, END, OVERRIDE, START, codex_integration
from personal_context.context_access import VerifiedSession, access_policy
from personal_context.store import Vault, packed


PCTX = Path(__file__).resolve().parents[1] / "pctx"
STAMP = "2026-11-28T02:00:00+00:00"
WORKSPACE = "03a2d29b-e68c-4d1e-98a6-3d083d50fd11"
OTHER_WORKSPACE = "61481fb3-8575-4b81-95bd-bdb05679d605"


class CodexContextTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.vault = Vault(self.root / "vault")
        self.vault.initialize("UTC")
        system = platform.system().lower()
        self.vault.save_device("local", system, None, "windows-py" if system == "windows" else "posix", "online")
        self.repo = self.root / "work one"
        self.repo.mkdir()
        self.other = self.root / "unregistered"
        self.other.mkdir()
        for project, aliases in (("alpha", ["same"]), ("beta", ["same"])):
            self.vault.save_project(project, project, "research", "active", aliases)
        self.vault.save_location("alpha", "local", str(self.repo), "github.com/example/study")
        self.event(None, "background", "Public global context")
        self.event(None, "preference", "Private global context", "local")
        self.event("alpha", "decision", "Reviewed optical decision")
        self.event("alpha", "experiment", "Optical project-only experiment", "project")
        self.event("alpha", "state", "Optical confidential note", "local")
        self.event("beta", "experiment", "Optical other project material")

    def event(self, pid, kind, summary, sensitivity="share", confirmation="user_confirmed"):
        entry = {"project": pid, "timestamp": STAMP, "kind": kind, "summary": summary,
                 "confirmation": confirmation, "sources": ["user: synthetic private reference"],
                 "sensitivity": sensitivity}
        result = self.vault.save_events([entry], "local")
        self.vault.apply_event(result["event_ids"][0])

    def resolve(self, cwd, **kwargs):
        return agent_context(self.vault.root, cwd, **kwargs)

    def test_registered_path_and_explicit_project_priority(self):
        sub = self.repo / "src"
        sub.mkdir()
        result = self.resolve(sub)
        self.assertEqual((result["status"], result["method"], result["project_id"]), ("matched", "path", "alpha"))
        self.assertEqual({item["project_id"] for item in result["items"]}, {None, "alpha"})
        event = next(item for item in result["items"] if item["project_id"])
        self.assertEqual(event["sources"], ["user"])
        self.assertEqual(event["confirmation"], "user_confirmed")
        self.assertTrue(event["updated_at"].endswith("+00:00"))
        explicit = self.resolve(sub, project="beta")
        self.assertEqual((explicit["method"], explicit["project_id"]), ("explicit", "beta"))
        self.vault.save_location("beta", "local", str(sub), "")
        nested = self.resolve(sub)
        self.assertEqual((nested["method"], nested["project_id"]), ("path", "beta"))

    def test_path_signature_ambiguity_and_unregistered_fallback(self):
        named = self.root / "same"
        named.mkdir()
        actual = self.resolve(named)
        self.assertEqual((actual["status"], actual["project_id"], actual["candidates"]),
                         ("ambiguous", None, ["alpha", "beta"]))
        self.assertEqual([item["summary"] for item in actual["items"]], ["Public global context"])
        for cwd in (self.other, self.root / "missing"):
            result = self.resolve(cwd)
            self.assertEqual(result["status"], "global")
            self.assertIsNone(result["project_id"])
            self.assertEqual([item["summary"] for item in result["items"]], ["Public global context"])

    @unittest.skipUnless(shutil.which("git"), "Git unavailable")
    def test_git_identity_matches_unique_and_refuses_multiple(self):
        subprocess.run(["git", "init", "-q", str(self.other)], check=True)
        subprocess.run(["git", "-C", str(self.other), "remote", "add", "origin",
                        "https://example-user@github.com/example/study.git"], check=True)
        result = self.resolve(self.other)
        self.assertEqual((result["method"], result["project_id"]), ("git", "alpha"))
        beta = self.root / "beta-home"
        beta.mkdir()
        self.vault.save_location("beta", "local", str(beta), "github.com/example/study")
        result = self.resolve(self.other)
        self.assertEqual((result["status"], result["method"], result["candidates"]),
                         ("ambiguous", "git", ["alpha", "beta"]))
        self.assertTrue(all(item["project_id"] is None for item in result["items"]))

    def test_budget_and_same_payload_skips_context(self):
        self.event("alpha", "state", "Long " + "保" * 900)
        budget = 680
        result = self.resolve(self.repo, budget=budget)
        self.assertLessEqual(len(packed(result)) + 1, budget)
        self.assertTrue(result["truncated"])
        self.assertIn("Public global context", packed(result))
        repeat = self.resolve(self.repo, budget=budget, known=result["context_id"])
        self.assertTrue(repeat["unchanged"])
        self.assertEqual(repeat["items"], [])
        self.event("alpha", "state", "New brief state")
        changed = self.resolve(self.repo, budget=budget, known=result["context_id"])
        self.assertFalse(changed["unchanged"])

    def test_search_does_not_expose_other_project_or_private_refs(self):
        self.event(None, "background", "Optical public global")
        self.event(None, "gap", "Optical global out of scope", confirmation="missing")
        self.event(None, "preference", "Optical private global", sensitivity="local")
        default = self.resolve(self.repo, query="optical")
        self.assertEqual({item["summary"] for item in default["items"]},
                         {"Reviewed optical decision", "Optical public global"})
        scoped = self.resolve(self.repo, query="optical", audience="project")
        self.assertEqual({item["summary"] for item in scoped["items"]},
                         {"Reviewed optical decision", "Optical project-only experiment", "Optical public global"})
        named = self.root / "same"
        named.mkdir()
        for cwd, status in ((self.other, "global"), (named, "ambiguous")):
            for audience in ("share", "project"):
                result = self.resolve(cwd, query="optical", audience=audience)
                self.assertEqual(result["status"], status)
                self.assertEqual([item["summary"] for item in result["items"]], ["Optical public global"])
        self.assertNotIn("private reference", packed(scoped))

    def test_verified_session_grant_requires_path_client_and_workspace(self):
        self.event("beta", "decision", "Optical other scoped decision", "project")
        settings = (self.vault, "alpha", "local", self.repo, "codex-fixture", WORKSPACE)
        preview = access_policy(*settings)
        self.assertFalse(preview["previously_authorized"])
        with self.assertRaises(ValueError):
            access_policy(*settings, dry=False)
        access_policy(*settings, dry=False, expect=preview["expect"])
        verified = VerifiedSession(self.repo, "local", "codex-fixture", WORKSPACE)
        good = self.resolve(self.other, verified_session=verified)
        self.assertIn("Optical project-only experiment", packed(good))
        self.assertNotIn("Optical confidential note", packed(good))
        self.assertNotIn("other scoped decision", packed(good))
        for session in (VerifiedSession(self.repo, "local", "other-client", WORKSPACE),
                        VerifiedSession(self.repo, "local", "codex-fixture", OTHER_WORKSPACE),
                        VerifiedSession(self.other, "local", "codex-fixture", WORKSPACE)):
            self.assertNotIn("Optical project-only experiment", packed(self.resolve(self.repo, verified_session=session)))
        with self.assertRaises(ValueError):
            self.resolve(self.repo, project="beta", verified_session=verified)
        with self.assertRaises(ValueError):
            self.resolve(self.repo, verified_session={"workspace": WORKSPACE})
        same_named = self.root / "same"
        same_named.mkdir()
        ambiguous = self.resolve(self.repo, verified_session=VerifiedSession(same_named, "local", "codex-fixture", WORKSPACE))
        self.assertEqual(ambiguous["status"], "ambiguous")
        self.assertNotIn("Optical project-only experiment", packed(ambiguous))
        backup = create_backup(self.vault)
        restored = self.root / "restored"
        restore_backup(backup["backup"], restored)
        self.assertNotIn("Optical project-only experiment", packed(agent_context(restored, self.repo, verified_session=verified)))
        access_policy(*settings, revoke=True, dry=False)
        self.assertNotIn("Optical project-only experiment", packed(self.resolve(self.repo, verified_session=verified)))

    def test_scoped_access_only_returns_applied_current_project_knowledge(self):
        ev = {"project":"alpha", "kind":"state", "slot":"pilot", "summary":"Optical pending record",
              "timestamp":STAMP, "confirmation":"recovered", "sensitivity":"project", "sources":["review: fixture"]}
        event = self.vault.save_events([ev], "local")["event_ids"][0]
        self.event("alpha", "hypothesis", "Optical proposed result", "project", "hypothesis")
        settings = (self.vault, "alpha", "local", self.repo, "codex-fixture", WORKSPACE)
        access_policy(*settings, dry=False, expect=access_policy(*settings)["expect"])
        reading = lambda: self.resolve(self.repo, query="optical", verified_session=
                                       VerifiedSession(self.repo, "local", "codex-fixture", WORKSPACE))
        self.assertNotIn("Optical pending record", packed(reading()))
        self.assertNotIn("Optical proposed result", packed(reading()))
        self.vault.apply_event(event)
        received = next(item for item in reading()["items"] if item["id"] == event)
        self.assertEqual(received["sources"], ["review"])

    def test_missing_vault_does_not_create_directories(self):
        absent = self.root / "missing-vault"
        result = agent_context(absent, self.repo)
        self.assertEqual((result["status"], result["items"]), ("unavailable", []))
        self.assertFalse(absent.exists())

    def test_parallel_sessions_search_with_their_own_matched_project(self):
        beta = self.root / "second project"
        beta.mkdir()
        self.vault.save_location("beta", "local", str(beta), "")
        both_resolved = Barrier(2, timeout=5)

        def session(project_dir):
            first = self.resolve(project_dir)
            both_resolved.wait()
            return self.resolve(self.other, project=first["project_id"], query="optical")

        with ThreadPoolExecutor(max_workers=2) as executor:
            alpha_result, beta_result = executor.map(session, (self.repo, beta))

        for result, project, summary in (
            (alpha_result, "alpha", "Reviewed optical decision"),
            (beta_result, "beta", "Optical other project material"),
        ):
            self.assertEqual((result["status"], result["method"], result["project_id"]),
                             ("matched", "explicit", project))
            self.assertEqual([item["summary"] for item in result["items"]], [summary])

    def test_explicit_project_switch_replaces_previous_session_identity(self):
        old = self.resolve(self.repo)
        changed = self.resolve(self.other, project="beta")
        self.assertEqual((old["project_id"], changed["project_id"]), ("alpha", "beta"))
        result = self.resolve(self.repo, project=changed["project_id"], query="optical")
        self.assertEqual([item["summary"] for item in result["items"]], ["Optical other project material"])

    def test_recover_project_after_context_loss_or_data_update(self):
        first = self.resolve(self.repo)
        previous = self.resolve(self.other, project=first["project_id"], query="optical")
        self.event("alpha", "decision", "Updated optical decision")
        unknown = self.resolve(self.other)
        self.assertEqual((unknown["status"], unknown["project_id"]), ("global", None))
        recovered = self.resolve(self.repo)
        result = self.resolve(self.other, project=recovered["project_id"], query="optical",
                              known=previous["context_id"])
        self.assertEqual(recovered["project_id"], first["project_id"])
        self.assertFalse(result["unchanged"])
        self.assertIn("Updated optical decision", [item["summary"] for item in result["items"]])

    def test_simulated_first_prompt_reads_from_working_directory(self):
        if os.name == "nt":
            self.skipTest("Simulates the POSIX shell guidance")
        home = self.root / "isolated Codex"
        home.mkdir()
        command = [sys.executable, "-B", str(PCTX)]
        codex_integration("install", home, self.vault.root, command=command)
        line = (home / AGENTS).read_text()
        startup = re.search(r"\x60([^\x60]+ context resolve --audience share)\x60", line).group(1)
        before = hashlib.sha256(self.vault.db_path.read_bytes()).digest()
        def run(cwd, args=None):
            return json.loads(subprocess.check_output(args or shlex.split(startup), cwd=cwd, text=True))
        resolved = run(self.repo)
        self.assertEqual((resolved["status"], resolved["project_id"]), ("matched", "alpha"))
        self.assertTrue(all(row["project_id"] is None for row in run(self.other)["items"]))
        search = re.search(r"\x60([^\x60]+ context search [^\x60]+)\x60", line).group(1)
        values = {"本会话已确认的项目ID": resolved["project_id"], "核心主题词": "optical"}
        result = run(self.other, [values.get(arg, arg) for arg in shlex.split(search)])
        self.assertEqual((result["method"], result["project_id"]), ("explicit", "alpha"))
        self.assertEqual([item["summary"] for item in result["items"]], ["Reviewed optical decision"])
        self.assertEqual(before, hashlib.sha256(self.vault.db_path.read_bytes()).digest())

    @unittest.skipIf(os.name == "nt", "POSIX executable archive")
    def test_packaged_launcher_runs_from_project_without_path_or_checkout(self):
        runtime = self.root / "python3"
        runtime.symlink_to(sys.executable)
        builder = PCTX.parent / "scripts" / "build_codex_launcher.py"
        bundle = self.root / "build"
        subprocess.run([sys.executable, str(builder), "--python", str(runtime), "--output", str(bundle)], check=True)
        entry = self.root / "stable entry"
        bundle.rename(entry)
        home = self.root / "codex"
        env = {**os.environ, "PATH": "", "PYTHONPATH": str(self.other)}

        def run(*args, **kwargs):
            return subprocess.run([str(entry), "--vault", str(self.vault.root), *args], cwd=self.repo,
                                  env=env, text=True, capture_output=True, **kwargs)

        result = run("context", "search", "--query", "optical", check=True)
        self.assertEqual([item["summary"] for item in json.loads(result.stdout)["items"]], ["Reviewed optical decision"])
        preview = run("integration", "codex", "install", "--dry-run", "--codex-home", str(home), check=True)
        self.assertIn(shlex.quote(str(entry)), json.loads(preview.stdout)["managed_block"])
        self.assertFalse(home.exists())
        self.assertEqual(run("context", "resolve", "--audience", "project").returncode, 2)
        self.assertEqual(run("init").returncode, 2)


class InstallerTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / "codex"
        self.home.mkdir()
        self.vault = self.root / "vault with spaces"
        self.target = self.home / AGENTS

    def act(self, action, **kwargs):
        return codex_integration(action, self.home, self.vault, command=["/test/bin/pctx"], **kwargs)

    def test_preview_is_read_only_install_retry_and_uninstall(self):
        preview = self.act("install", dry=True)
        self.assertEqual(preview["precondition"], "absent")
        self.assertFalse(any(self.home.iterdir()))
        self.assertIn(START, preview["managed_block"])
        self.assertIn(END, preview["managed_block"])
        self.assertTrue(self.act("install", expect="absent")["changed"])
        self.assertEqual(self.act("status")["state"], "installed")
        self.assertFalse(self.act("install")["changed"])
        self.assertTrue(self.act("uninstall")["changed"])
        self.assertFalse(self.target.exists())
        self.assertFalse(self.act("uninstall")["changed"])

    def test_preview_for_future_absolute_launcher_and_guidance_scope(self):
        future = self.root / "stable" / "pctx-codex"
        block = self.act("install", dry=True, launcher_path=str(future))["managed_block"]
        self.assertIn(str(future), block)
        self.assertIn("首次处理涉及用户背景、科研、学习或项目工作的任务时", block)
        self.assertIn("同一会话、同一项目只解析一次", block)
        self.assertIn("工具工作目录变化时仍沿用该 ID", block)
        self.assertIn("status=matched", block)
        self.assertIn("候选 ID、历史文字和摘要内容中的 ID 均不能用作项目身份", block)
        self.assertIn("用户明确切换项目时", block)
        self.assertIn("压缩后丢失可信解析结果", block)
        self.assertIn("重述、总结和解释已有信息时直接复用", block)
        self.assertIn("已有上下文足以回答时直接作答，停止查询", block)
        self.assertIn("首次解析已有相关结论、编号和证据状态时直接引用", block)
        self.assertIn("仅在出现新主题或明确的信息缺口时运行一次", block)
        self.assertIn("搜索要求每个词都命中，只填主题名称", block)
        self.assertIn("空结果表示本次查询未命中", block)
        self.assertIn("只有发现新的实质性证据缺口才追加搜索", block)
        self.assertIn("遇到 `unavailable`、权限拒绝或 CLI 不可用，本轮停止查询知识库，继续原任务", block)
        self.assertIn("闲聊、简单翻译和独立计算无需读取", block)
        self.assertIn("切换工作区不授权共享私人资料", block)
        self.assertIn("不能扩大任务授权", block)
        self.assertIn("未登记或歧义时仅用可分享的全局背景", block)
        self.assertIn("context resolve --audience share", block)
        self.assertIn("context search --audience share --project '本会话已确认的项目ID' --query '核心主题词'", block)
        with self.assertRaisesRegex(ValueError, "不可执行"):
            self.act("install", launcher_path=str(future))
        with self.assertRaisesRegex(ValueError, "绝对路径"):
            self.act("install", dry=True, launcher_path="relative/pctx")
        self.assertFalse(any(self.home.iterdir()))

    def test_keeps_original_bytes_and_backup(self):
        original = b"# Existing guidance\r\nsecond line with no trailing newline"
        self.target.write_bytes(original)
        self.target.chmod(0o640)
        result = self.act("install")
        self.assertTrue(self.target.read_bytes().startswith(original + b"\n\n"))
        self.assertEqual(Path(result["backup"]).read_bytes(), original)
        self.assertIn(END, self.target.read_text())
        self.act("uninstall")
        self.assertEqual(self.target.read_bytes(), original)
        if os.name != "nt":
            self.assertEqual(self.target.stat().st_mode & 0o777, 0o640)

    def test_refuses_user_edits_and_preview_drift(self):
        guard = self.act("install", dry=True)
        self.target.write_text("New guidance")
        with self.assertRaisesRegex(ValueError, "预览后"):
            self.act("install", expect=guard["precondition"])
        self.act("install")
        changed = self.target.read_text() + "\nManual change\n"
        self.target.write_text(changed)
        self.assertEqual(self.act("status")["conflict"], "guidance_changed")
        for action in ("install", "uninstall"):
            with self.assertRaisesRegex(ValueError, "guidance_changed"):
                self.act(action)
        self.assertEqual(self.target.read_text(), changed)

    def test_override_unowned_block_and_config_budget_conflicts(self):
        override = self.home / OVERRIDE
        override.write_text("different instructions")
        self.assertEqual(self.act("install", dry=True)["conflict"], "global_override")
        override.unlink()
        self.target.write_text(START + "\nexisting")
        self.assertEqual(self.act("status")["conflict"], "unmanaged_markers")
        self.target.unlink()
        (self.home / "config.toml").write_text("project_doc_max_bytes = 10\n")
        self.assertEqual(self.act("install", dry=True)["conflict"], "instruction_budget")
        self.assertFalse(self.target.exists())

    def test_failed_atomic_install_preserves_original_and_allows_retry(self):
        from personal_context.codex_integration import atomic_write

        self.target.write_text("original")
        def fail_once(path, *args, **kw):
            if path == self.target:
                raise OSError("simulated publication failure")
            return atomic_write(path, *args, **kw)
        with patch("personal_context.codex_integration.atomic_write", side_effect=fail_once):
            with self.assertRaises(OSError):
                self.act("install")
        self.assertEqual(self.target.read_text(), "original")
        self.assertEqual(self.act("status")["state"], "not_installed")
        self.assertTrue(self.act("install")["changed"])


if __name__ == "__main__":
    unittest.main()
