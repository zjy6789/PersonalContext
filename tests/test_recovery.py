import contextlib
from copy import deepcopy
import io
import json
from pathlib import Path
import platform
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from personal_context.backup import create_backup, restore_backup
from personal_context.cli import main, validate
from personal_context.collect import collect
from personal_context.context import context
from personal_context.exchange import exchange_data, import_exchange
from personal_context.history import history_status, import_history, list_history, stage_history_summary
from personal_context.history_knowledge import discovery_plan, history_review, stage_extraction
from personal_context.quality import review_event, review_history
from personal_context.store import Vault


TIME = "2026-01-02T08:00:00Z"


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.origin = self.vault("origin")
        self.receiver = self.vault("receiver")

    def vault(self, name):
        vault = Vault(self.root / name)
        vault.initialize("UTC")
        system = platform.system().lower()
        launcher = "windows-py" if system == "windows" else "posix"
        vault.save_device("device", system, None, launcher, "online")
        return vault

    def command(self, vault, *args):
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            status = main(["--vault", str(vault.root), *map(str, args)])
        return status, output.getvalue(), errors.getvalue()

    def project(self, vault, pid="study"):
        vault.save_project(pid, "Study " + pid, "research", "active", [])

    def seed(self):
        self.project(self.origin)
        folder = self.root / "evidence"
        folder.mkdir()
        (folder / "results.csv").write_text("x,value\n1,99\n", encoding="utf-8")
        self.origin.save_location("study", "device", str(folder), "")
        self.origin.ingest(collect("files", folder), "device", "study")
        with self.origin.connect() as db:
            self.source = db.execute("SELECT id FROM assets").fetchone()[0]
        self.event = self.make_event(self.origin, "Verified from a synthetic CSV",
                                     confirmation="verified", sources=[self.source, "review: private citation"])
        review_event(self.origin, self.event, "experiment_verified", "current",
                     "Synthetic independent calculation", [self.source])

    def make_event(self, vault, summary, **changes):
        item = {"project": "study", "kind": "decision", "timestamp": TIME, "summary": summary,
                "confirmation": "recovered", "sensitivity": "share", "sources": ["review: synthetic"], **changes}
        event = vault.save_events([item], "device")["event_ids"][0]
        vault.apply_event(event)
        return event

    def test_exchange_export_import_validate_export_roundtrip(self):
        self.seed()
        bundle = self.root / "exchange.json"
        self.assertEqual(self.command(self.origin, "export", "--project", "study", "--output", bundle)[0], 0)
        code, result, error = self.command(self.receiver, "import", "exchange", bundle, "--device", "device", "--preview")
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(json.loads(result)["added"], {"projects": 1, "sources": 1, "events": 1, "source_links": 1})
        self.assertEqual(exchange_data(self.receiver)["projects"], [])
        self.assertEqual(self.command(self.receiver, "import", "exchange", bundle, "--device", "device")[0], 0)
        self.assertTrue(validate(self.receiver)["ok"])
        second_path = self.root / "reexport.json"
        self.assertEqual(self.command(self.receiver, "export", "--project", "study", "--output", second_path)[0], 0)
        first, second = (json.loads(path.read_text()) for path in (bundle, second_path))
        for key in ("format", "version", "audience", "projects", "events", "sources"):
            self.assertEqual(first[key], second[key])
        details = context(self.receiver, "study", "detail", "share", 8000)
        self.assertIn("交换声明，待本地复核", details)
        self.assertNotIn("Verified from", context(self.receiver, "study", "brief", "share", 8000))
        source = json.loads(self.command(self.receiver, "source", "show", self.source)[1])
        self.assertEqual(source["observations"], [])
        self.assertTrue(source["exchange_package"])

    def test_exchange_v1_sources_can_later_resolve_against_local_evidence(self):
        self.seed()
        legacy = exchange_data(self.origin)
        legacy["events"][0].pop("quality")
        import_exchange(self.receiver, legacy, "device")
        with self.assertRaisesRegex(ValueError, "缺少本地观测"):
            review_event(self.receiver, self.event, "experiment_verified", "current",
                         "Synthetic recheck", [self.source])
        folder = self.root / "evidence"
        self.receiver.save_location("study", "device", str(folder), "")
        result = self.receiver.ingest(collect("files", folder), "device", "study")
        self.assertEqual((result["assets_added"], result["observations_added"]), (0, 1))
        item = json.loads(self.command(self.receiver, "source", "show", self.source)[1])
        self.assertEqual(len(item["observations"]), 1)
        self.assertTrue(item["exchange_package"])
        review_event(self.receiver, self.event, "experiment_verified", "current",
                     "Synthetic recheck", [self.source])
        self.assertIn("Verified from", context(self.receiver, "study", "brief", "share", 8000))

    def test_exchange_retries_are_idempotent(self):
        self.seed()
        data = exchange_data(self.origin)
        import_exchange(self.receiver, data, "device")
        for dry in (False, True):
            result = import_exchange(self.receiver, data | {"exported_at": TIME}, "device", dry)
            self.assertFalse(any(result["added"].values()))
        self.assertTrue(validate(self.receiver)["ok"])

    def test_exchange_rejects_schema_and_missing_relation_without_writes(self):
        self.seed()
        data = exchange_data(self.origin)
        for invalid in (data | {"version": 2}, data | {"sources": []},
                        data | {"projects": []}, data | {"audience": "unknown"}):
            with self.assertRaises(ValueError):
                import_exchange(self.receiver, invalid, "device")
        self.assertEqual(exchange_data(self.receiver)["events"], [])
        self.assertEqual(exchange_data(self.receiver)["projects"], [])

    def test_exchange_late_conflict_rolls_back_new_projects_and_links(self):
        self.seed()
        base = exchange_data(self.origin)
        import_exchange(self.receiver, base, "device")
        conflict = deepcopy(base)
        conflict["projects"].append({"id": "extra", "title": "Extra", "category": "test", "status": "active"})
        conflict["sources"][0]["project_ids"].append("extra")
        conflict["events"][0]["summary"] = "Different text at the same ID"
        with self.assertRaisesRegex(ValueError, "事件 ID.*冲突"):
            import_exchange(self.receiver, conflict, "device")
        after = exchange_data(self.receiver)
        for group in ("projects", "sources", "events"):
            self.assertEqual(after[group], base[group])
        self.assertTrue(validate(self.receiver)["ok"])

    def conversation(self, number, padding=""):
        return {
            "conversation_id": f"sample-{number}", "create_time": 1767340800 + number,
            "parent_conversation_id": "sample-0" if number else None,
            "current_node": "answer", "title": "Do not store this title",
            "mapping": {"root": {"parent": None, "message": None},
                        "question": {"parent": "root", "message": {"id": f"prompt-{number}",
                            "author": {"role": "user"}, "create_time": 1767340801,
                            "content": {"parts": ["Raw conversation content " + padding]}}},
                        "answer": {"parent": "question", "message": {"id": f"response-{number}",
                            "author": {"role": "assistant"}, "create_time": 1767340802}}}
        }

    def test_chatgpt_streams_large_files_and_reimports_without_duplicate_nodes(self):
        self.project(self.origin)
        archive = self.root / "sample.zip"
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zipf:
            zipf.writestr("data/conversations-000.json", json.dumps([self.conversation(i, "x" * 100_000) for i in range(4)]))
            zipf.writestr("data/conversations-001.json", json.dumps({"meta": 1, "conversations":
                        [self.conversation(i, "x" * 100_000) for i in range(4, 7)], "after": True}))
            zipf.writestr("data/account.json", "ignored fixture")
        with patch("personal_context.history.MAX_JSON", 128 * 1024):
            inspect = json.loads(self.command(self.origin, "history", "inspect", archive)[1])
            self.assertGreater(inspect["uncompressed_bytes"], 700_000)
            self.assertEqual((inspect["shards"], inspect["conversation_records"], inspect["nodes"]), (2, 7, 21))
            self.assertEqual(list_history(self.origin), [])
            first = import_history(self.origin, archive, "device", "study", 2)
            self.assertEqual((first["committed_batches"], first["assets_added"], first["nodes_added"]), (4, 7, 21))
            again = import_history(self.origin, archive, "device", "study", 3)
            self.assertEqual((again["assets_added"], again["conversation_graphs_added"], again["nodes_added"]), (0, 0, 0))
        raw = self.origin.db_path.read_bytes()
        self.assertNotIn(b"Raw conversation content", raw)
        self.assertNotIn(b"Do not store this title", raw)
        self.assertTrue(validate(self.origin)["ok"])

    def test_chatgpt_preserves_identity_time_role_branch_and_explicit_project(self):
        self.project(self.origin)
        self.project(self.origin, "other")
        path = self.root / "conversations.json"
        path.write_text(json.dumps(self.conversation(1)))
        import_history(self.origin, path, "device", "study", 4)
        item = list_history(self.origin, "study")[0]
        self.assertEqual((item["conversation_id"], item["current_node"], item["parent_conversation"]),
                         ("sample-1", "answer", "sample-0"))
        records = list_history(self.origin, "study", "sample-1")
        self.assertEqual(len(records), 3)
        answer = next(row for row in records if row["node_id"] == "answer")
        self.assertEqual((answer["message_id"], answer["parent_node"], answer["role"]),
                         ("response-1", "question", "assistant"))
        self.assertTrue(answer["created_at"].endswith("+00:00"))
        self.assertEqual(list_history(self.origin, "other", "sample-1"), [])

    def test_chatgpt_failed_later_batch_keeps_completed_and_can_retry(self):
        self.project(self.origin)
        path = self.root / "conversations.json"
        path.write_text("[" + json.dumps(self.conversation(0)) + ", {")
        with self.assertRaisesRegex(ValueError, "已提交 1 批"):
            import_history(self.origin, path, "device", "study", 1)
        self.assertEqual(len(list_history(self.origin, "study")), 1)
        path.write_text(json.dumps([self.conversation(0), self.conversation(1)]))
        result = import_history(self.origin, path, "device", "study", 1)
        self.assertEqual((result["assets_added"], result["nodes_added"]), (1, 3))

    def test_history_diagnostics_counts_partial_shards_and_graph_issues_without_writing(self):
        arc = self.root / "diagnostics.zip"
        broken = self.conversation(1)
        broken["current_node"] = "not-present"
        broken["mapping"].update({"branch": {"parent": "question"}, "orphan": {"parent": "missing"},
                                  "loop-a": {"parent": "loop-b"}, "loop-b": {"parent": "loop-a"}})
        with zipfile.ZipFile(arc, "w") as archive:
            archive.writestr("conversations-1.json", "[" + json.dumps(self.conversation(0)) + ", {")
            archive.writestr("conversations-2.json", json.dumps([{"title":"Sensitive invalid fixture"}, broken]))
            archive.writestr("account.json", "Do not inspect this file")
        destination = Vault(self.root / "not-created")
        code, text, errors = self.command(destination, "history", "inspect", arc, "--diagnostics")
        self.assertEqual((code, errors), (0, ""))
        report = json.loads(text)
        self.assertEqual((report["valid_records"], report["invalid_records"], report["unreadable_shards"]), (2, 1, 1))
        self.assertEqual(report["shards"][1]["graph"], {
            "branch_points": 1, "missing_parent_links": 1, "missing_current_nodes": 1, "cycles": 1,
        })
        self.assertNotIn("Raw conversation content", text)
        self.assertNotIn("Sensitive invalid fixture", text)
        self.assertNotIn(str(arc), text)
        self.assertFalse(destination.root.exists())

    def test_resume_keeps_graph_and_cursor_in_one_transaction_and_skips_completed_shards(self):
        self.project(self.origin)
        archive = self.root / "resume.zip"
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr("conversations-1.json", json.dumps([self.conversation(0)]))
            z.writestr("conversations-2.json", json.dumps([self.conversation(1), self.conversation(2)]))
        from personal_context.history import persist_progress
        def interrupt(db, key, device, project, root, old, cursor, complete):
            if not complete and cursor == 2:
                raise OSError("synthetic interrupted checkpoint")
            persist_progress(db, key, device, project, root, old, cursor, complete)
        with patch("personal_context.history.persist_progress", side_effect=interrupt):
            with self.assertRaisesRegex(ValueError, "本次已提交 2 批"):
                import_history(self.origin, archive, "device", "study", 1, resume=True)
        self.assertEqual(len(list_history(self.origin, "study")), 2)
        resumed = import_history(self.origin, archive, "device", "study", 1, resume=True)
        self.assertEqual((resumed["skipped_shards"], resumed["previously_committed_records"],
                          resumed["parsed_records"], resumed["assets_added"], resumed["nodes_added"]), (1, 2, 1, 1, 3))
        with patch("personal_context.history.zip_text", side_effect=AssertionError("completed shard decompressed")):
            skipped = import_history(self.origin, archive, "device", "study", 2, resume=True)
        self.assertEqual((skipped["skipped_shards"], skipped["parsed_records"]), (2, 0))
        self.assertTrue(validate(self.origin)["ok"])

    def test_changed_export_restarts_without_reusing_its_previous_cursor(self):
        self.project(self.origin)
        path = self.root / "conversations.json"
        path.write_text(json.dumps([self.conversation(0)]))
        import_history(self.origin, path, "device", "study", 1, resume=True)
        path.write_text(json.dumps([self.conversation(0), self.conversation(1)]))
        result = import_history(self.origin, path, "device", "study", 2, resume=True)
        self.assertEqual((result["previously_committed_records"], result["parsed_records"], result["assets_added"]),
                         (0, 2, 1))
        self.assertEqual(len(list_history(self.origin, "study")), 2)

    def test_resume_rejects_version_drift_during_batch_publication(self):
        self.project(self.origin)
        path = self.root / "conversations.json"
        path.write_text(json.dumps([self.conversation(0)]))
        ingest = self.origin.ingest
        def change_input(*args, **kwargs):
            result = ingest(*args, **kwargs)
            path.write_text(json.dumps([self.conversation(1), self.conversation(2)]))
            return result
        with patch.object(self.origin, "ingest", side_effect=change_input):
            with self.assertRaisesRegex(ValueError, "读取期间发生变化"):
                import_history(self.origin, path, "device", "study", 1, resume=True)
        self.assertEqual(list_history(self.origin, "study"), [])
        self.assertEqual(history_status(self.origin, "study")["shard_versions"], {"complete": 0, "partial": 0})

    def test_history_summary_is_project_linked_local_and_pending(self):
        self.project(self.origin)
        self.project(self.origin, "other")
        path = self.root / "conversations.json"
        path.write_text(json.dumps([self.conversation(0)]))
        import_history(self.origin, path, "device", "study", 1, resume=True)
        self.assertEqual(history_status(self.origin, "study"), {
            "conversations": 1, "graph_versions": 1, "node_versions": 3,
            "shard_versions": {"complete": 1, "partial": 0},
        })
        self.assertEqual(history_status(self.origin, "other")["conversations"], 0)
        args = (self.origin, "device", "study", "sample-0", "rounding", "Structured synthetic note")
        with self.assertRaises(ValueError):
            stage_history_summary(self.origin, "device", "other", "sample-0", "rounding", "Wrong project")
        preview = stage_history_summary(*args, dry=True)
        self.assertEqual(preview["added"], 1)
        with self.origin.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events").fetchone()[0], 0)
        result = stage_history_summary(*args)
        event, = result["event_ids"]
        self.assertEqual(stage_history_summary(*args)["added"], 0)
        source = list_history(self.origin, "study")[0]["source_id"]
        quality = review_history(self.origin, event)[0]
        self.assertEqual((quality["basis"], quality["state"], quality["sources"]), ("ai_unverified", "pending", [source]))
        with self.origin.connect() as db:
            row = db.execute("SELECT sensitivity,applied_at FROM events WHERE id=?", (event,)).fetchone()
            self.assertEqual(tuple(row), ("local", None))
        self.assertEqual(exchange_data(self.origin, "study", project_only=True)["events"], [])
        self.origin.apply_event(event)
        review_event(self.origin, event, "primary_data", "current", "Checked independently", [source])
        conflict = stage_history_summary(*args[:-1], "An incompatible synthetic summary")
        self.assertEqual(conflict["related"], event)
        self.assertEqual(review_history(self.origin, conflict["event_ids"][0])[0]["state"], "conflict")

    def knowledge_fixture(self):
        self.project(self.origin)
        self.project(self.origin, "other")
        decision = "We decided the project architecture after reviewing the experiment validation results and error budget."
        learning = "These learning notes explain the measurement baseline and how to compare successive experiment runs."
        preference = "My preference is to group design reviews around the project milestone and keep the working notes together."
        private = "This project experiment included measurements and a detailed validation record for a different project."
        path = self.root / "conversations.json"
        path.write_text(json.dumps([self.conversation(1, decision), self.conversation(2, decision),
                                    self.conversation(3, "Thanks!"), self.conversation(4, learning),
                                    self.conversation(5, preference)]))
        other = self.root / "other.json"
        other.write_text(json.dumps([self.conversation(6, private)]))
        for source, project in ((path, "study"), (other, "other")):
            import_history(self.origin, source, "device", project, resume=True)
        return path, other, decision

    def test_discovery_plan_prioritizes_filters_paginates_and_requires_indexed_snapshot(self):
        path, other, decision = self.knowledge_fixture()
        status, output, errors = self.command(self.origin, "history", "discovery-plan", path, "--project", "study",
                                              "--limit", 1)
        self.assertEqual((status, errors), (0, ""))
        first = json.loads(output)
        self.assertEqual(first["model_requests"], 0)
        self.assertFalse(first["contains_excerpts"])
        self.assertNotIn(decision, output)
        self.assertEqual(first["selected"][0]["conversation"], "sample-1")
        self.assertEqual(first["counts"]["duplicates"], 1)
        self.assertEqual(first["counts"]["low_signal"], 1)
        second = discovery_plan(self.origin, path, "study", 2, after=first["next_cursor"], include_excerpts=True)
        self.assertEqual({item["conversation"] for item in second["selected"]}, {"sample-4", "sample-5"})
        self.assertTrue(second["contains_excerpts"])
        self.assertIsNone(second["next_cursor"])
        self.assertEqual(discovery_plan(self.origin, other, "study")["selected"], [])
        path.write_text(path.read_text().replace("error budget", "other claims"))
        changed = discovery_plan(self.origin, path, "study", include_excerpts=True)
        self.assertEqual(changed["selected"], [])
        self.assertEqual(changed["counts"]["unindexed_shards"], 1)

    def test_history_extraction_cli_source_provenance_dedup_and_after_review(self):
        path, _, _ = self.knowledge_fixture()
        plan = discovery_plan(self.origin, path, "study")
        refs = [item["messages"][0]["evidence"] for item in plan["selected"]]
        item = {"topic": "measurement", "kind": "decision", "frame": "current",
                "summary": "A synthetic current method", "evidence": refs[:2]}
        package = {"format": "personalcontext.history-candidates", "version": 1, "project": "study", "candidates": [item]}
        payload = self.root / "proposals.json"
        payload.write_text(json.dumps(package))
        args = ("history", "stage-extraction", payload, "--project", "study", "--device", "device", "--source", path)
        status, output, errors = self.command(self.origin, *args, "--dry-run")
        self.assertEqual((status, errors, json.loads(output)["added"]), (0, "", 1))
        self.assertEqual(history_review(self.origin, "study"), [])
        status, output, errors = self.command(self.origin, *args)
        self.assertEqual((status, errors, json.loads(output)["evidence_links"]), (0, "", 2))
        item.update(summary="a SYNTHETIC current method", evidence=refs[2:])
        self.assertEqual(stage_extraction(self.origin, "device", "study", package, path),
                         {"dry_run": False, "added": 0, "duplicates": 1, "conflicts": 0, "evidence_links": 1})
        status, output, errors = self.command(self.origin, "history", "review-queue", "--project", "study")
        self.assertEqual((status, errors), (0, ""))
        record, = json.loads(output)
        self.assertEqual((record["basis"], record["state"]), ("ai_unverified", "pending"))
        self.assertEqual({value["message_id"] for value in record["evidence"]}, {"prompt-1", "prompt-4", "prompt-5"})
        event = record["id"]
        with self.assertRaises(ValueError):
            self.origin.apply_event(event)
        sources = [ref["source_id"] for ref in record["evidence"]]
        review_event(self.origin, event, "primary_data", "current", "Synthetic user reviewed sources", sources)
        self.origin.apply_event(event)
        self.assertEqual(history_review(self.origin, "study"), [])
        self.assertEqual(len(history_review(self.origin, "study", event_id=event)[0]["evidence"]), 3)
        self.assertIn("A synthetic current method", context(self.origin, "study", "brief", "local", 3000))
        self.assertNotIn("A synthetic current method", context(self.origin, "study", "detail", "share", 3000))
        self.assertEqual(exchange_data(self.origin, "study", project_only=True)["events"], [])

    def test_history_extraction_rejects_cross_project_and_invalid_packages_atomically(self):
        path, other, _ = self.knowledge_fixture()
        own = discovery_plan(self.origin, path, "study")["selected"][0]["messages"][0]["evidence"]
        foreign = discovery_plan(self.origin, other, "other")["selected"][0]["messages"][0]["evidence"]
        good = {"topic": "validation", "kind": "experiment", "frame": "current",
                "summary": "Synthetic result requiring review", "evidence": [own]}
        package = {"format": "personalcontext.history-candidates", "version": 1, "project": "study"}
        for invalid in (good | {"evidence": [foreign]}, good | {"evidence": [own | {"version": "0" * 64}]},
                        good | {"status": "verified"}, good | {"frame": "hypothesis"}):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    stage_extraction(self.origin, "device", "study", package | {"candidates": [good, invalid]}, path)
        self.assertEqual(history_review(self.origin, "study"), [])
        with self.origin.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM events").fetchone()[0], 0)

    def test_history_evidence_rejects_shared_conversation_nodes_and_previous_raw_snapshot(self):
        path, other, _ = self.knowledge_fixture()
        original = discovery_plan(self.origin, path, "study")["selected"][0]["messages"][0]["evidence"]
        altered = self.conversation(1, "We decided the project architecture after independently checking the new experiment.")
        altered["mapping"]["question"]["message"]["id"] = "other-project-message"
        other.write_text(json.dumps([altered]))
        import_history(self.origin, other, "device", "other", resume=True)
        foreign = discovery_plan(self.origin, other, "other")["selected"][0]["messages"][0]["evidence"]
        self.assertEqual(foreign["conversation"], original["conversation"])
        package = {"format": "personalcontext.history-candidates", "version": 1, "project": "study", "candidates": [
            {"topic": "validation", "kind": "experiment", "frame": "current",
             "summary": "Synthetic result requiring review", "evidence": [foreign]}]}
        for file in (other, path):
            with self.assertRaisesRegex(ValueError, "当前已索引"):
                stage_extraction(self.origin, "device", "study", package, file)
        path.write_text(path.read_text().replace("error budget", "other claims"))
        import_history(self.origin, path, "device", "study", resume=True)
        fresh = discovery_plan(self.origin, path, "study")["selected"][0]["messages"][0]["evidence"]
        self.assertEqual(original["version"], fresh["version"])
        self.assertNotEqual(original["source_version"], fresh["source_version"])
        package["candidates"][0]["evidence"] = [original]
        with self.assertRaisesRegex(ValueError, "当前已索引"):
            stage_extraction(self.origin, "device", "study", package, path)

    def test_history_frames_are_separate_and_conflicts_do_not_replace_current_context(self):
        path, _, _ = self.knowledge_fixture()
        own = discovery_plan(self.origin, path, "study")["selected"][0]["messages"][0]["evidence"]
        current = self.make_event(self.origin, "Existing confirmed method", slot="validation")
        item = {"topic": "validation", "kind": "decision", "frame": "current",
                "summary": "Synthetic alternative method", "evidence": [own]}
        package = {"format": "personalcontext.history-candidates", "version": 1, "project": "study",
                   "candidates": [item, item | {"frame": "historical"}, item | {"frame": "stale"},
                                  item | {"frame": "hypothesis", "kind": "hypothesis"},
                                  item | {"frame": "plan", "kind": "todo"}]}
        result = stage_extraction(self.origin, "device", "study", package, path)
        self.assertEqual((result["added"], result["conflicts"]), (5, 2))
        queue = {event["frame"]: event for event in history_review(self.origin, "study")}
        self.assertEqual(queue["current"]["related"], current)
        self.assertEqual(queue["stale"]["state"], "stale")
        self.assertEqual(queue["plan"]["state"], "pending")
        hypothesis = queue["hypothesis"]
        with self.assertRaises(ValueError):
            review_event(self.origin, hypothesis["id"], "primary_data", "current", "Synthetic check",
                         [hypothesis["evidence"][0]["source_id"]])
        historical = queue["historical"]
        review_event(self.origin, historical["id"], "primary_data", "current", "Verified as a past decision",
                     [historical["evidence"][0]["source_id"]])
        self.origin.apply_event(historical["id"])
        brief = context(self.origin, "study", "brief", "local", 3000)
        self.assertIn("Existing confirmed method", brief)
        self.assertNotIn(item["summary"], brief)
        detail = context(self.origin, "study", "detail", "local", 3000)
        self.assertIn("历史记录", detail)
        self.assertIn(item["summary"], detail)

    def test_one_project_handoff_preserves_receiver_location_and_rejects_extra_scope(self):
        self.seed()
        self.project(self.origin, "other")
        self.make_event(self.origin, "Synthetic global context", project=None, kind="background")
        self.make_event(self.origin, "Synthetic other context", project="other")
        self.make_event(self.origin, "Synthetic statement awaiting verification")
        self.make_event(self.origin, "Synthetic local-only fact", sensitivity="local", confirmation="verified")
        self.receiver.save_device("windows", "windows", None, "windows-py", "online")
        self.project(self.receiver)
        location = r"D:\fixture\study"
        self.receiver.save_location("study", "windows", location, "")
        output = self.root / "study-handoff.json"
        self.assertEqual(self.command(self.origin, "export", "--project", "study", "--project-only", "--output", output)[0], 0)
        package = json.loads(output.read_text())
        self.assertEqual([e["id"] for e in package["events"]], [self.event])
        self.assertEqual(package["sources"][0]["project_ids"], ["study"])
        self.assertNotIn(str(self.root), output.read_text())
        with self.assertRaisesRegex(ValueError, "超出预期"):
            import_exchange(self.receiver, exchange_data(self.origin, "study"), "windows", True, expected_project="study")
        for dry in (True, False):
            self.assertEqual(import_exchange(self.receiver, package, "windows", dry, expected_project="study")["added"]["events"], 1)
        self.assertEqual(import_exchange(self.receiver, package, "windows", expected_project="study")["added"]["events"], 0)
        self.assertEqual(exchange_data(self.receiver, "study", project_only=True)["events"], [])
        new = self.make_event(self.origin, "A new reviewed fact for the next handoff", confirmation="verified",
                              sources=[self.source])
        delta = self.root / "study-delta.json"
        invalid = self.root / "invalid-base.json"
        invalid.write_text("null")
        self.assertEqual(self.command(self.origin, "export", "--project", "study", "--project-only", "--since-package",
                                      invalid, "--output", delta)[0], 2)
        self.assertFalse(delta.exists())
        self.assertEqual(self.command(self.origin, "export", "--project", "study", "--project-only", "--since-package",
                                      output, "--output", delta)[0], 0)
        increment = json.loads(delta.read_text())
        self.assertEqual([e["id"] for e in increment["events"]], [new])
        self.assertEqual([s["id"] for s in increment["sources"]], [self.source])
        self.assertEqual(import_exchange(self.receiver, increment, "windows", expected_project="study")["added"]["events"], 1)
        with self.receiver.connect() as db:
            self.assertEqual(db.execute("SELECT path FROM locations WHERE project='study' AND device='windows'").fetchone()[0], location)
        self.assertTrue(validate(self.receiver)["ok"])

    def test_stale_and_conflicted_reviews_are_traceable_and_excluded_from_brief(self):
        self.seed()
        alternative = self.make_event(self.origin, "Synthetic conflicting account")
        with self.assertRaises(ValueError):
            review_event(self.origin, alternative, "ai_unverified", "current", "No evidence")
        with self.assertRaises(ValueError):
            review_event(self.origin, alternative, "primary_data", "current", "No source")
        result = review_event(self.origin, alternative, "ai_unverified", "conflict", "Needs reconciliation",
                              related=self.event)
        self.assertTrue(result["added"])
        self.assertFalse(review_event(self.origin, alternative, "ai_unverified", "conflict", "Needs reconciliation",
                                      related=self.event)["added"])
        review_event(self.origin, self.event, "experiment_verified", "stale", "The sample changed", [self.source])
        brief = context(self.origin, "study", "brief", "share", 8000)
        detail = context(self.origin, "study", "detail", "local", 8000)
        self.assertNotIn("Verified from", brief)
        self.assertNotIn("conflicting account", brief)
        self.assertIn("已过时 · 实验复算", detail)
        self.assertIn("有冲突 · AI 提取待复核", detail)
        self.assertIn("Needs reconciliation", detail)
        self.assertEqual([row["state"] for row in review_history(self.origin, self.event)], ["stale", "current"])
        self.assertEqual(review_history(self.origin, alternative)[0]["related"], self.event)
        self.assertTrue(validate(self.origin)["ok"])

    def test_v02_backup_preserves_portable_sources_and_history_graph(self):
        self.seed()
        import_exchange(self.receiver, exchange_data(self.origin), "device")
        path = self.root / "conversations.json"
        path.write_text(json.dumps([self.conversation(0)]))
        import_history(self.receiver, path, "device", "study", 1)
        snapshot = create_backup(self.receiver)
        restored = Vault(self.root / "restored")
        restore_backup(snapshot["backup"], restored.root)
        self.assertTrue(validate(restored)["ok"])
        self.assertEqual(list_history(self.receiver, "study", "sample-0"),
                         list_history(restored, "study", "sample-0"))
        self.assertEqual(exchange_data(self.receiver)["events"], exchange_data(restored)["events"])

    def test_legacy_vault_reads_then_adds_schema_extension_on_write(self):
        with contextlib.closing(sqlite3.connect(self.origin.db_path)) as db, db:
            for name in ("exchange_sources", "exchange_events", "event_reviews", "history_nodes",
                         "history_conversations", "pctx_features"):
                db.execute(f"DROP TABLE {name}")
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
        self.assertTrue(validate(self.origin)["ok"])
        self.project(self.origin)
        with self.origin.connect() as db:
            self.assertEqual(db.execute("SELECT version FROM pctx_features").fetchone()[0], 1)
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
