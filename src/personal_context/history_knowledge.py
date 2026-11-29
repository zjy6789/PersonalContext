"""Bounded local discovery and source-checked staging of historical knowledge."""

from collections import defaultdict
import heapq
import os
from pathlib import Path
import re
from unicodedata import normalize

from .collect import secret_text
from .history import (JSONStream, READ_ERRORS, export_shards, history_record, history_source, progress_row,
                      require_signature, safe_id, source_fingerprint, stat_signature)
from .memory import competing_event
from .quality import review_event
from .store import digest, entity, now, one_line


TOPICS = {
    "research": re.compile(r"研究|实验|复算|误差|\b(?:research|experiment|validation|measurement)\b", re.I),
    "progress": re.compile(r"项目|进展|交付|实现|\b(?:project|implemented|milestone|integration)\b", re.I),
    "decision": re.compile(r"决定|定案|权衡|方案|\b(?:decision|decided|tradeoff|architecture)\b", re.I),
    "learning": re.compile(r"学习|笔记|原理|\b(?:learning|studied|theory|notes)\b", re.I),
    "preference": re.compile(r"偏好|更倾向|习惯|\b(?:prefer|preference|usually)\b", re.I),
    "goal": re.compile(r"长期|目标|计划|\b(?:goal|roadmap|long.term|plan)\b", re.I),
}
KINDS = {"background", "state", "decision", "experiment", "knowledge", "preference", "goal", "todo", "hypothesis"}
FRAMES = {"historical", "current", "stale", "hypothesis", "plan"}
FORMAT = "personalcontext.history-candidates"
SHA256 = re.compile(r"^[a-f0-9]{64}$")
KNOWLEDGE = """CREATE TABLE IF NOT EXISTS history_knowledge_events(
    event TEXT PRIMARY KEY REFERENCES events(id), dedupe TEXT UNIQUE NOT NULL, frame TEXT NOT NULL)"""
EVIDENCE = """CREATE TABLE IF NOT EXISTS history_knowledge_evidence(
    event TEXT NOT NULL REFERENCES history_knowledge_events(event),
    asset TEXT NOT NULL, node TEXT NOT NULL, version TEXT NOT NULL, source_version TEXT NOT NULL,
    PRIMARY KEY(event,asset,node,version,source_version),
    FOREIGN KEY(asset,node,version) REFERENCES history_nodes(asset,node_id,version))"""


def text_sample(message):
    content = (message or {}).get("content")
    parts = content.get("parts") if isinstance(content, dict) else None
    if not isinstance(parts, list):
        return ""
    return " ".join(" ".join(part[:4096].split()) for part in parts[:8] if isinstance(part, str))[:4096]


def conversation_id(row):
    return (row.get("conversation_id") or row.get("id")) if isinstance(row, dict) else None


def registered_rows(vault, root, project, counts):
    with vault.connect() as db:
        db.execute("BEGIN")
        vault.project(db, project)
        registered = defaultdict(set)
        for row in db.execute("SELECT o.locator,o.device,a.identity FROM assets a JOIN asset_projects p ON p.asset=a.id "
                              "JOIN observations o ON o.asset=a.id WHERE a.kind='chatgpt' AND p.project=?", (project,)):
            registered[row["locator"]].add((row["device"], row["identity"]))
        fingerprints = {}
        for locator, _, kind, opener, signature_at_open in export_shards(root):
            if locator not in registered:
                counts["unindexed_shards"] += 1
                continue
            path = Path(locator.rsplit("#", 1)[0] if kind == "zip_json" else locator)
            if path not in fingerprints:
                fingerprints[path] = source_fingerprint(path)
            fingerprint, signature = fingerprints[path]
            require_signature(path, signature)
            if signature_at_open is not None and signature_at_open != signature:
                raise ValueError("ZIP 容器在打开后发生变化")
            devices = {device for device, _ in registered[locator]}
            complete = {device for device in devices if progress_row(
                db, digest("chatgpt-resume-v1", device, project, str(root), locator, fingerprint))[1]}
            if not complete:
                counts["unindexed_shards"] += 1
                continue
            identities = {identity for device, identity in registered[locator] if device in complete}
            source_version = digest("history-knowledge-source-v1", locator, fingerprint)
            with opener() as stream:
                if kind == "json" and stat_signature(os.fstat(stream.fileno())) != signature:
                    raise ValueError("无法确认打开的 JSON 文件版本")
                for row in JSONStream(stream).conversations():
                    yield row, locator, identities, source_version
            require_signature(path, signature)
            counts["indexed_shards"] += 1


def discovery_plan(vault, path, project, limit=15, *, include_excerpts=False, after=None):
    if not 1 <= limit <= 50:
        raise ValueError("每批需要 1 至 50 个会话")
    if after is not None:
        if not isinstance(after, str) or not re.fullmatch(r"[0-9]{1,2}:[1-9][0-9]{0,9}", after):
            raise ValueError("继续浏览需要上一批的 next_cursor")
        prior_score, prior_position = map(int, after.split(":"))
        after = (prior_score, -prior_position)
    root = history_source(vault, path)
    try:
        return rank_discovery(vault, root, project, limit, include_excerpts, after)
    except READ_ERRORS:
        raise ValueError("历史发现预检失败，请核对项目、源文件及导入状态") from None


def rank_discovery(vault, root, project, limit, include_excerpts, after):
    shortlist = []
    seen = set()
    eligible = 0
    counts = dict.fromkeys(("indexed_shards", "unindexed_shards", "scanned", "outside_project", "invalid",
                           "low_signal", "duplicates"), 0)
    for row, locator, identities, source_version in registered_rows(vault, root, project, counts):
        counts["scanned"] += 1
        identity = conversation_id(row)
        if not isinstance(identity, str) or identity not in identities:
            counts["outside_project"] += 1
            continue
        try:
            _, _, nodes = history_record(row, locator)
        except (ValueError, TypeError, RecursionError):
            counts["invalid"] += 1
            continue
        samples = []
        for node, message, parent, role, created in nodes:
            if role not in {"user", "assistant"} or not message:
                continue
            raw = row["mapping"][node]["message"]
            value = text_sample(raw)
            if len(value) < 80 or secret_text(value):
                continue
            categories = [name for name, pattern in TOPICS.items() if pattern.search(value)]
            if categories:
                evidence = {"conversation": identity, "node": node, "version": digest(message, parent, role, created),
                            "source_version": source_version}
                score = len(categories) * 2 + (role == "user")
                samples.append((score, node, digest(normalize("NFKC", value).casefold()),
                                {"topics": categories, "evidence": evidence} |
                                ({"excerpt": value[:360]} if include_excerpts else {})))
                samples = heapq.nlargest(2, samples, key=lambda item: (item[0], item[1]))
        if not samples:
            counts["low_signal"] += 1
            continue
        signature = digest(sorted(sample[2] for sample in samples))
        if signature in seen:
            counts["duplicates"] += 1
            continue
        seen.add(signature)
        score = sum(sample[0] for sample in samples)
        candidate = {"conversation": identity, "priority": score, "messages": [sample[3] for sample in samples]}
        position = -counts["scanned"]
        if after is not None and (score, position) >= after:
            continue
        eligible += 1
        ranked = (score, position, candidate)
        if len(shortlist) < limit:
            heapq.heappush(shortlist, ranked)
        elif ranked[:2] > shortlist[0][:2]:
            heapq.heapreplace(shortlist, ranked)
    ordered = sorted(shortlist, reverse=True)
    picks = [candidate for _, _, candidate in ordered]
    clusters = defaultdict(list)
    for item in picks:
        for topic in sorted({topic for message in item["messages"] for topic in message["topics"]}):
            clusters[topic].append(item["conversation"])
    return {"project": project, "selected": picks, "clusters": dict(clusters), "counts": counts,
            "next_cursor": f"{ordered[-1][0]}:{-ordered[-1][1]}" if eligible > limit else None,
            "contains_excerpts": include_excerpts, "model_requests": 0}


def evidence_key(ref):
    if not isinstance(ref, dict) or set(ref) != {"conversation", "node", "version", "source_version"}:
        raise ValueError("证据须包含会话、消息节点、节点版本及源版本")
    conversation = safe_id(ref["conversation"], required=True)
    node = safe_id(ref["node"], required=True)
    version, source_version = ref["version"], ref["source_version"]
    if any(not isinstance(value, str) or not SHA256.fullmatch(value) for value in (version, source_version)):
        raise ValueError("证据版本无效")
    return conversation, node, version, source_version


def verify_source_evidence(vault, root, project, refs):
    """A shared conversation ID alone cannot prove a node was in this project's source."""
    wanted = {(ref[0], ref[3]) for ref in refs}
    missing = set(refs)
    counts = dict.fromkeys(("unindexed_shards", "indexed_shards"), 0)
    try:
        for row, locator, identities, source_version in registered_rows(vault, root, project, counts):
            identity = conversation_id(row)
            if not isinstance(identity, str) or (identity, source_version) not in wanted or identity not in identities:
                continue
            _, _, nodes = history_record(row, locator)
            missing.difference_update((identity, node, digest(message, parent, role, stamp), source_version)
                                      for node, message, parent, role, stamp in nodes
                                      if message and role in {"user", "assistant"})
    except READ_ERRORS:
        raise ValueError("无法验证项目源文件与候选消息的关联") from None
    if missing:
        raise ValueError("候选消息不在该项目当前已索引的源文件版本中")


def evidence_row(db, project, key):
    conversation, node, version, source_version = key
    match = db.execute("SELECT a.id,n.created_at FROM assets a JOIN asset_projects p ON p.asset=a.id JOIN history_nodes "
                       "n ON n.asset=a.id WHERE p.project=? AND a.kind='chatgpt' AND a.identity=? "
                       "AND n.node_id=? AND n.version=? AND n.message_id IS NOT NULL",
                       (project, conversation, node, version)).fetchone()
    if match is None:
        raise ValueError("证据不属于当前项目或消息版本未导入")
    return (match[0], node, version, source_version), match[1]


def stage_extraction(vault, device, project, document, source, *, dry=False):
    if (not isinstance(document, dict) or set(document) != {"format", "version", "project", "candidates"}
            or document["format"] != FORMAT or type(document["version"]) is not int or document["version"] != 1
            or document["project"] != project or not isinstance(document["candidates"], list)
            or not 1 <= len(document["candidates"]) <= 30):
        raise ValueError("候选包须为指定项目的 history-candidates v1，含 1 至 30 条候选")
    selections = []
    for item in document["candidates"]:
        if not isinstance(item, dict) or set(item) != {"topic", "kind", "frame", "summary", "evidence"}:
            raise ValueError("不支持的历史候选字段")
        topic = entity(item["topic"])
        kind, frame = item["kind"], item["frame"]
        if (not isinstance(kind, str) or kind not in KINDS or not isinstance(frame, str) or frame not in FRAMES
                or (kind == "hypothesis") != (frame == "hypothesis") or (kind == "todo") != (frame == "plan")):
            raise ValueError("历史候选类型或时效分类不兼容")
        text = one_line(item["summary"], 1600)
        evidence = item["evidence"]
        if not isinstance(evidence, list) or not 1 <= len(evidence) <= 8:
            raise ValueError("每条历史候选须有 1 至 8 个消息来源")
        selections.append((topic, kind, frame, text, {evidence_key(ref) for ref in evidence}))
    root = history_source(vault, source)
    verify_source_evidence(vault, root, project, {ref for selection in selections for ref in selection[-1]})
    result = {"dry_run": dry, "added": 0, "duplicates": 0, "conflicts": 0, "evidence_links": 0}
    with vault.connect(write=True) as db:
        vault.project(db, project)
        if vault.device(db, device)["target"]:
            raise ValueError("历史候选收集需要本机设备 ID")
        db.execute(KNOWLEDGE)
        db.execute(EVIDENCE)
        for topic, kind, frame, text, evidence in selections:
            validated = dict(evidence_row(db, project, key) for key in evidence)
            refs = sorted(validated)
            key = digest(project, topic, kind, frame, " ".join(normalize("NFKC", text).casefold().split()))
            previous = db.execute("SELECT event FROM history_knowledge_events WHERE dedupe=?", (key,)).fetchone()
            if previous:
                event = previous[0]
                result["duplicates"] += 1
            else:
                sources = sorted({r[0] for r in refs})
                stamp = max((stamp for stamp in validated.values() if stamp), default=None) or now()
                data = {"project": project, "slot": topic, "kind": kind, "timestamp": stamp, "summary": text,
                        "confirmation": "hypothesis" if frame == "hypothesis" else "recovered",
                        "sources": sources + [f"review: history frame {frame}"], "sensitivity": "local"}
                conflict = competing_event(db, data) if frame in {"historical", "current"} else None
                state = "stale" if frame == "stale" else "conflict" if conflict else "pending"
                event = vault.save_events([data], device, session=db)["event_ids"][0]
                db.execute("INSERT INTO history_knowledge_events VALUES (?,?,?)", (event, key, frame))
                review_event(vault, event, "ai_unverified", state, "历史知识候选，待人工核对", sources,
                             related=conflict["id"] if conflict else None, session=db)
                result["added"] += 1
                result["conflicts"] += bool(conflict)
            result["evidence_links"] += db.executemany("INSERT OR IGNORE INTO history_knowledge_evidence VALUES (?,?,?,?,?)",
                                                       [(event, *ref) for ref in refs]).rowcount
        if dry:
            db.rollback()
    return result


def history_review(vault, project, limit=20, *, event_id=None):
    if not 1 <= limit <= 100:
        raise ValueError("审核摘要须显示 1 至 100 条记录")
    with vault.connect() as db:
        vault.project(db, project)
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='history_knowledge_events'").fetchone():
            return []
        rows = db.execute("SELECT e.id,e.kind,e.slot,e.summary,e.applied_at,h.frame,r.basis,r.state,r.related FROM events e JOIN "
                          "history_knowledge_events h ON h.event=e.id JOIN event_reviews r ON r.sequence="
                          "(SELECT MAX(sequence) FROM event_reviews WHERE event=e.id) WHERE e.project=? "
                          "AND ((? IS NULL AND e.applied_at IS NULL) OR e.id=?) "
                          "ORDER BY (r.state='conflict') DESC,e.created_at DESC,e.id LIMIT ?",
                          (project, event_id, event_id, limit)).fetchall()
        return [dict(row) | {"evidence": [dict(r) for r in db.execute(
            "SELECT a.identity AS conversation,n.node,n.version,n.source_version,a.id AS source_id,m.message_id,m.role,m.created_at "
            "FROM history_knowledge_evidence n JOIN assets a ON a.id=n.asset JOIN history_nodes m "
            "ON (m.asset,m.node_id,m.version)=(n.asset,n.node,n.version) WHERE n.event=? "
            "ORDER BY a.identity,n.node,n.version,n.source_version", (row["id"],))]}
                for row in rows]
