"""Integration checks for production entry points with disposable Vaults."""

from io import BytesIO
import json
from pathlib import Path
import platform
import plistlib
import tempfile
import unittest
from xml.etree.ElementTree import fromstring

from personal_context.agent_context import agent_context
from personal_context.context import context
from personal_context.history import import_history
from personal_context.history_knowledge import discovery_plan, history_review, stage_extraction
from personal_context.history_merge import merge_history
from personal_context.mcp import META_CAPABILITIES, META_VERSION, MODERN, serve
from personal_context.product import packet, schedule_preview
from personal_context.quality import review_event
from personal_context.store import Vault
from personal_context.sync import feed_name, keygen, sync


class ProductTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.left = self.make_vault("left", "mac", "Research Local")
        self.right = self.make_vault("right", "win", "Research Windows")

    def make_vault(self, name, device, title):
        vault = Vault(self.root / name)
        vault.initialize("UTC")
        system = platform.system().lower()
        vault.save_device(device, system, None, "windows-py" if system == "windows" else "posix", "online")
        vault.save_project("study", title, "test", "active", [])
        return vault

    def event(self, vault, device, project, summary, sensitivity="share", *, slot="sample", applied=True):
        row = {"project": project, "kind": "decision" if project else "background", "slot": slot,
               "summary": summary, "timestamp": "2026-04-15T00:00:00Z", "sources": ["user: synthetic"],
               "confirmation": "user_confirmed", "sensitivity": sensitivity}
        event = vault.save_events([row], device)["event_ids"][0]
        if applied:
            vault.apply_event(event)
        return event

    def test_mcp_legacy_and_current_scope_are_fixed_at_launch(self):
        self.left.save_project("other", "Other", "test", "active", [])
        self.event(self.left, "mac", "study", "Project published checkpoint")
        self.event(self.left, "mac", "study", "Project private checkpoint", "project")
        self.event(self.left, "mac", "study", "Project pending checkpoint", applied=False)
        self.event(self.left, "mac", "other", "Other published checkpoint")
        self.event(self.left, "mac", None, "Global published checkpoint")
        specs = [
            (1, "initialize", {"protocolVersion": "2025-11-25"}),
            (None, "notifications/initialized", {}),
            (2, "tools/list", {}),
            (3, "tools/call", {"name": "context_search", "arguments": {"query": "checkpoint"}}),
            (4, "tools/call", {"name": "context_resolve", "arguments": {"project": "other"}}),
            (5, "server/discover", {}),
            (6, "tools/call", {"_meta": {META_VERSION: MODERN, META_CAPABILITIES: {}}, "name": "context_resolve"}),
        ]
        wire = BytesIO()
        for identifier, method, params in specs:
            request = {"jsonrpc": "2.0", "method": method, "params": params}
            if identifier is not None:
                request["id"] = identifier
            wire.write(json.dumps(request).encode() + b"\n")
        wire.seek(0)
        output = BytesIO()
        serve(self.left, "study", wire, output)
        responses = {row["id"]: row for row in map(json.loads, output.getvalue().splitlines())}
        self.assertEqual(responses[1]["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual(len(responses[2]["result"]["tools"]), 2)
        for request in (3, 6):
            items = responses[request]["result"]["structuredContent"]["items"]
            self.assertEqual([r["summary"] for r in items], ["Project published checkpoint"])
        self.assertEqual(responses[4]["error"]["code"], -32602)
        self.assertIn(MODERN, responses[5]["result"]["supportedVersions"])

    def test_sync_authenticated_replay_tamper_and_withdrawal(self):
        folder = self.root / "transport"
        folder.mkdir()
        key = self.root / "pairing"
        keygen(key)
        pair = {"version": 1, "folder": str(folder), "key": str(key), "project": "study"}
        left = pair | {"local": "mac", "peer": "win"}
        right = pair | {"local": "win", "peer": "mac"}
        event = self.event(self.left, "mac", "study", "Shared verified checkpoint")
        self.event(self.left, "mac", "study", "Private checkpoint", "local", slot="private")
        preview = sync(self.left, left, operation="push", dry=True)
        self.assertEqual(preview["outgoing"]["events"], 1)
        self.assertEqual(list(folder.iterdir()), [])
        sync(self.left, left, operation="push")
        feed = folder / feed_name("mac", "win", "study")
        first = feed.read_bytes()
        feed.write_bytes(first.replace(b"Shared verified checkpoint", b"Tampered checkpoint"))
        with self.assertRaisesRegex(ValueError, "认证失败"):
            sync(self.right, right, operation="pull")
        feed.write_bytes(first)
        received = sync(self.right, right, operation="pull")
        self.assertEqual(received["incoming"]["events"], 1)
        read = agent_context(self.right.root, self.root, project="study")["items"]
        self.assertEqual([(i["id"], i["basis"]) for i in read], [(event, "peer_reviewed")])
        self.assertIn("同步对端已复核", context(self.right, "study", "brief", "share", 2400))
        self.assertEqual(sync(self.right, right, operation="pull")["incoming"]["status"], "unchanged")
        self.assertEqual(sync(self.right, right, operation="push")["outgoing"]["events"], 0)
        other = self.event(self.right, "win", "study", "Local competing checkpoint")
        self.assertEqual(sync(self.right, right)["blocked_conflicts"], [event])
        self.assertEqual([i["id"] for i in agent_context(self.right.root, self.root, project="study")["items"]], [other])
        review_event(self.left, event, "user_explicit", "stale", "Superseded by a later check")
        sync(self.left, left, operation="push")
        self.assertEqual(sync(self.right, right, operation="pull")["incoming"]["withdrawn"], 1)
        feed.write_bytes(first)
        with self.assertRaisesRegex(ValueError, "旧的"):
            sync(self.right, right, operation="pull")
        with self.right.connect() as db:
            self.assertEqual(db.execute("SELECT title FROM projects WHERE id='study'").fetchone()[0], "Research Windows")

    def test_history_merge_requires_receipt_and_preserves_local_provenance(self):
        identity = "test-conversation"
        export = self.root / "conversations.json"
        export.write_text(json.dumps([{"id": identity, "current_node": "node", "mapping": {"node": {"message": {
            "id": "test-prompt", "author": {"role": "user"}, "create_time": 1700000000,
            "content": {"parts": ["We decided the project architecture after independent experiment validation and circuit tests."]},
        }}}}]))
        import_history(self.left, export, "mac", "study", resume=True)
        ref = discovery_plan(self.left, export, "study")["selected"][0]["messages"][0]["evidence"]
        doc = {"format": "personalcontext.history-candidates", "version": 1, "project": "study", "candidates": [
            {"topic": "validation", "kind": "decision", "frame": "historical", "summary": "A historical design decision",
             "evidence": [ref]},
        ]}
        stage_extraction(self.left, "mac", "study", doc, export)
        event = history_review(self.left, "study")[0]["id"]
        decisions = {"version": 1, "accepted": [{"event": event, "project": "study", "note": "Checked the historical statement"}]}
        args = (self.right, self.left, export, "study", "win", decisions)
        preview = merge_history(*args)
        self.assertEqual(preview["would_add"], 1)
        with self.right.connect() as db:
            self.assertFalse(db.execute("SELECT 1 FROM events").fetchone())
        with self.assertRaisesRegex(ValueError, "回执"):
            merge_history(*args, dry=False, expect="wrong")
        self.assertEqual(merge_history(*args, dry=False, expect=preview["receipt"])["added"], 1)
        self.assertEqual(merge_history(*args, dry=False, expect=preview["receipt"])["added"], 0)
        self.assertIn("A historical design decision", context(self.right, "study", "detail", "local", 3000))
        self.assertNotIn("A historical design decision", context(self.right, "study", "detail", "share", 3000))
        with self.right.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM history_knowledge_evidence").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT record_count FROM sources WHERE kind='chatgpt'").fetchone()[0], 1)

    def test_global_sync_and_portable_packet_use_disjoint_scopes(self):
        folder = self.root / "shared"
        folder.mkdir()
        key = self.root / "pairing"
        keygen(key)
        opts = {"version": 1, "folder": str(folder), "key": str(key), "project": None}
        left = opts | {"local": "mac", "peer": "win"}
        right = opts | {"local": "win", "peer": "mac"}
        self.event(self.left, "mac", "study", "Project checkpoint event")
        self.event(self.left, "mac", None, "Global verified background")
        self.event(self.left, "mac", None, "Global private background", sensitivity="local")
        self.assertEqual(sync(self.left, left, operation="push")["outgoing"]["events"], 1)
        self.assertEqual(sync(self.right, right, operation="pull")["incoming"]["events"], 1)
        self.assertIn("Global verified background", packet(self.right, None, None, 2400, None))
        self.assertNotIn("Global verified background", packet(self.right, "study", None, 2400, None))
        global_doc = packet(self.left, None, None, 2400, None)
        self.assertNotIn("Global private background", global_doc)
        self.assertNotIn("Project checkpoint event", global_doc)

    def test_native_schedule_is_an_operator_preview(self):
        config = self.root / "sync-plan.json"
        xml = schedule_preview(self.left, config, "mac", "daily", 15)
        job = plistlib.loads(xml.encode("utf-8"))
        self.assertEqual(job["StartInterval"], 900)
        self.assertEqual(job["ProgramArguments"][-4:], ["sync", "run", "--config", str(config)])
        win = fromstring(schedule_preview(self.right, config, "windows", "daily", 15))
        ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
        self.assertEqual(win.findtext(".//t:LogonType", namespaces=ns), "InteractiveToken")
        self.assertEqual(win.findtext(".//t:Interval", namespaces=ns), "PT15M")
        self.assertFalse(config.exists())
