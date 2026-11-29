"""Move explicitly accepted, traceable history into existing projects."""

from collections import Counter
import os
import re

from .context_access import table_exists
from .history import history_record, history_source
from .history_knowledge import EVIDENCE, KNOWLEDGE, conversation_id, registered_rows, verify_source_evidence
from .quality import review_event
from .store import digest, entity, one_line


EVENT_ID = re.compile(r"evt-[0-9a-f]{64}")


def accepted_history(staging, project, decisions):
    if (not isinstance(decisions, dict) or set(decisions) != {"version", "accepted"}
            or type(decisions["version"]) is not int or decisions["version"] != 1
            or not isinstance(decisions["accepted"], list) or not 1 <= len(decisions["accepted"]) <= 100):
        raise ValueError("历史合并清单需要 version=1 及 1–100 条 accepted 记录")
    accepted, seen = [], set()
    with staging.connect() as db:
        db.execute("BEGIN")
        staging.project(db, project)
        if not table_exists(db, "history_knowledge_evidence"):
            raise ValueError("隔离 Vault 没有可合并的历史候选")
        for decision in decisions["accepted"]:
            if not isinstance(decision, dict) or set(decision) != {"event", "project", "note"}:
                raise ValueError("每条合并决定须有 event、project 和 note")
            source_id, destination, note = decision["event"], entity(decision["project"]), one_line(decision["note"], 600)
            if not isinstance(source_id, str) or not EVENT_ID.fullmatch(source_id) or source_id in seen:
                raise ValueError("候选 ID 无效或重复")
            seen.add(source_id)
            row = db.execute("SELECT e.*,h.frame FROM events e JOIN history_knowledge_events h ON h.event=e.id "
                             "WHERE e.id=? AND e.project=? AND e.sensitivity='local'", (source_id, project)).fetchone()
            latest = db.execute("SELECT basis,state FROM event_reviews WHERE event=? ORDER BY sequence DESC LIMIT 1",
                                (source_id,)).fetchone()
            if not row or not latest or latest["state"] == "conflict" or row["confirmation"] in {"hypothesis", "missing"}:
                raise ValueError("候选不存在、证据仍是推测或存在未解决冲突")
            if row["frame"] == "current":
                raise ValueError("当前事实须另外核对独立证据，本入口只接纳历史记录")
            refs = [tuple(r) for r in db.execute(
                "SELECT a.identity,n.node,n.version,n.source_version,n.asset,m.message_id,m.parent_node,m.role,m.created_at "
                "FROM history_knowledge_evidence n JOIN assets a ON a.id=n.asset "
                "JOIN history_nodes m ON (m.asset,m.node_id,m.version)=(n.asset,n.node,n.version) "
                "WHERE n.event=? AND a.kind='chatgpt' ORDER BY n.asset,n.node,n.version,n.source_version", (source_id,))]
            if not refs or len(refs) > 8:
                raise ValueError("候选须有 1–8 条消息级来源")
            accepted.append((dict(row), destination, note, refs))
    return sorted(accepted, key=lambda item: item[0]["id"])


def matching_source_rows(staging, source, project, refs):
    wanted = {(ref[0], ref[3]) for ref in refs}
    observed = {}
    for raw, locator, identities, version in registered_rows(staging, source, project, Counter()):
        identity = conversation_id(raw)
        if isinstance(identity, str) and (identity, version) in wanted and identity in identities:
            metadata, graph, nodes = history_record(raw, locator)
            observed[(identity, version)] = (metadata, graph, nodes)
    if set(observed) != wanted:
        raise ValueError("原始历史来源定位已变化")
    return observed


def merge_history(target, staging, source_path, intake, device, decisions, *, dry=True, expect=None):
    if target.root == staging.root:
        raise ValueError("历史暂存库和接收入库必须分开")
    staged = accepted_history(staging, intake, decisions)
    source = history_source(staging, source_path)
    history_source(target, source_path)
    refs = {ref for _, _, _, refs in staged for ref in refs}
    verify_source_evidence(staging, source, intake, {ref[:4] for ref in refs})
    observed = matching_source_rows(staging, source, intake, refs)
    prefix = str(source) + (os.sep if source.is_dir() else "#")
    summary = []
    with target.connect(write=True) as db:
        if target.device(db, device)["target"]:
            raise ValueError("历史合并需要本机设备 ID")
        plan = []
        for event, destination, note, refs in staged:
            project = target.project(db, destination)
            collisions = [tuple(row) for row in db.execute(
                "SELECT id,summary FROM events WHERE project=? AND kind=? AND slot IS ? AND applied_at IS NOT NULL "
                "AND sensitivity IN ('share','project','local') AND summary<>? ORDER BY id",
                (destination, event["kind"], event["slot"], event["summary"]))]
            plan.append((event, tuple(project), note, refs, collisions))
            summary.append({"candidate": event["id"], "project": destination, "sources": len(refs),
                            "related_existing_events": len(collisions), "frame": event["frame"]})
        receipt = digest("history-merge-v1", device, plan)
        if not dry and expect != receipt:
            raise ValueError("写入需要完全相同的合并预览回执")
        db.execute(KNOWLEDGE)
        db.execute(EVIDENCE)
        added = 0
        for event, project, note, refs, _ in plan:
            destination = project[0]
            sources = sorted({ref[4] for ref in refs})
            records = {(ref[0], ref[3]): observed[(ref[0], ref[3])] for ref in refs}
            for metadata, (current, parent), nodes in records.values():
                target.ingest({"schema": 1, "kind": "chatgpt", "root": str(source),
                               "records": [metadata], "notes": []}, device, destination, session=db)
                asset = "pc:" + digest("chatgpt", metadata["external_id"])
                db.execute("INSERT OR IGNORE INTO history_conversations VALUES (?,?,?,?)",
                           (asset, digest(current, parent), current, parent))
                db.executemany("INSERT OR IGNORE INTO history_nodes VALUES (?,?,?,?,?,?,?)",
                               [(asset, node, digest(mid, p, role, stamp), mid, p, role, stamp)
                                for node, mid, p, role, stamp in nodes])
            frame = event["frame"]
            copy = {key: event[key] for key in ("kind", "slot", "summary", "timestamp", "confirmation")}
            copy.update(project=destination, sensitivity="local", sources=sources + [f"review: history frame {frame}"])
            already = db.execute("SELECT event FROM history_knowledge_events WHERE dedupe=?",
                                 (digest("history-merge-v1", event["id"], destination),)).fetchone()
            if already:
                continue
            result = target.save_events([copy], device, session=db)
            new_id = result["event_ids"][0]
            if not result["added"]:
                raise ValueError("同一历史记录已通过另一途径登记，应先人工合并")
            db.execute("INSERT INTO history_knowledge_events VALUES (?,?,?)",
                       (new_id, digest("history-merge-v1", event["id"], destination), frame))
            db.executemany("INSERT INTO history_knowledge_evidence VALUES (?,?,?,?,?)",
                           [(new_id, ref[4], ref[1], ref[2], ref[3]) for ref in refs])
            review_event(target, new_id, "primary_data", "stale" if frame == "stale" else "current",
                         note, sources, session=db)
            target.apply_event(new_id, session=db)
            added += 1
        db.execute("UPDATE sources SET record_count=(SELECT COUNT(DISTINCT o.asset) FROM observations o "
                   "JOIN assets a ON a.id=o.asset WHERE o.device=? AND a.kind='chatgpt' "
                   "AND (o.locator=? OR substr(o.locator,1,?)=?)) WHERE device=? AND kind='chatgpt' AND root=?",
                   (device, str(source), len(prefix), prefix, device, str(source)))
        if dry:
            db.rollback()
    return {"dry_run": dry, "receipt": receipt, "events": summary, "would_add" if dry else "added": added}
