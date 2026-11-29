"""Read ChatGPT export graphs in bounded batches, retaining metadata and locators."""

from collections import Counter
from functools import partial
from hashlib import file_digest
import io
import json
import os
from pathlib import Path, PurePosixPath
import sqlite3
import zipfile

from . import features
from .collect import EXPORT_NAME, ID, MAX_JSON, chatgpt_rows, linked, safe_label, secret_text, source_path, timestamp, walk
from .paths import outside_git
from .quality import review_event
from .store import digest, now, one_line


PROGRESS_TABLE = """CREATE TABLE IF NOT EXISTS history_import_progress(
    id TEXT PRIMARY KEY, device TEXT NOT NULL REFERENCES devices(id), project TEXT REFERENCES projects(id),
    source_root TEXT NOT NULL, cursor INTEGER NOT NULL, complete INTEGER NOT NULL, updated_at TEXT NOT NULL)"""
READ_ERRORS = (OSError, RuntimeError, zipfile.BadZipFile, ValueError, RecursionError, sqlite3.Error)


class JSONStream:
    def __init__(self, stream):
        self.stream = stream
        self.buffer = ""
        self.pos = 0
        self.eof = False
        self.decoder = json.JSONDecoder()

    def read_more(self, amount=65536):
        if not self.eof:
            chunk = self.stream.read(amount)
            self.buffer = self.buffer[self.pos:] + chunk
            self.pos = 0
            self.eof = not chunk

    def peek(self):
        while True:
            while self.pos < len(self.buffer):
                char = self.buffer[self.pos]
                if char not in " \t\r\n":
                    return char
                self.pos += 1
            if self.eof:
                return ""
            self.read_more()

    def take(self, expected):
        if self.peek() != expected:
            raise ValueError("ChatGPT JSON 容器损坏或不兼容")
        self.pos += 1

    def value(self):
        self.peek()
        step = 65536
        while True:
            try:
                value, end = self.decoder.raw_decode(self.buffer, self.pos)
            except json.JSONDecodeError:
                if self.eof:
                    raise ValueError("ChatGPT JSON 分片包含损坏记录") from None
            else:
                # A scalar ending at the buffer boundary may be split across chunks.
                if end < len(self.buffer) or self.eof or isinstance(value, (dict, list, str)):
                    if end - self.pos > MAX_JSON:
                        raise ValueError("单条 ChatGPT JSON 记录超过解析上限")
                    self.pos = end
                    return value
            remaining = MAX_JSON + 1 - (len(self.buffer) - self.pos)
            if remaining <= 0:
                raise ValueError("单条 ChatGPT JSON 记录超过解析上限")
            self.read_more(min(step, remaining))
            step = min(step * 2, 8 * 1024 * 1024)

    def array(self):
        self.take("[")
        if self.peek() != "]":
            while True:
                if self.peek() != "{":
                    raise ValueError("ChatGPT 会话条目须为对象")
                yield self.value()
                if self.peek() == "]":
                    break
                self.take(",")
        self.take("]")

    def conversations(self):
        if self.peek() == "[":
            yield from self.array()
        elif self.peek() == "{":
            self.take("{")
            fields = {}
            wrapped = False
            keys = set()
            if self.peek() != "}":
                while True:
                    key = self.value()
                    if not isinstance(key, str) or key in keys:
                        raise ValueError("ChatGPT JSON 对象字段无效或重复")
                    keys.add(key)
                    self.take(":")
                    if key == "conversations":
                        wrapped = True
                        fields.clear()
                        yield from self.array()
                    else:
                        value = self.value()
                        if not wrapped:
                            fields[key] = value
                    if self.peek() == "}":
                        break
                    self.take(",")
            self.take("}")
            if not wrapped:
                yield fields
        else:
            raise ValueError("ChatGPT 导出须为 JSON 会话、列表或带 conversations 的对象")
        if self.peek():
            raise ValueError("ChatGPT JSON 根对象后有多余数据")


def chat_files(root):
    if root.is_dir():
        return [folder / name for folder, names in walk(root, 4, 500) for name in names
                if EXPORT_NAME.fullmatch(name)]
    return [root]


def exported_rows(root, sizes):
    for locator, size, _, open_shard, _ in export_shards(root):
        sizes.append(size)
        with open_shard() as stream:
            yield from ((row, locator) for row in JSONStream(stream).conversations())


def zip_text(archive, info):
    return io.TextIOWrapper(archive.open(info), encoding="utf-8-sig")


def export_shards(root):
    """Yield readers for each shard while its archive is still open."""
    for path in chat_files(root):
        if linked(path) or not path.is_file() or not safe_label(str(path)):
            continue
        if path.suffix.lower() == ".json":
            yield str(path), path.stat().st_size, "json", partial(path.open, encoding="utf-8-sig"), None
        elif path.suffix.lower() == ".zip":
            try:
                archive = zipfile.ZipFile(path)
            except zipfile.BadZipFile:
                raise ValueError("ChatGPT ZIP 容器损坏或不兼容") from None
            with archive:
                opened_signature = stat_signature(os.fstat(archive.fp.fileno()))
                seen = set()
                for info in sorted(archive.infolist(), key=lambda item: item.filename):
                    name = info.filename
                    part = PurePosixPath(name)
                    if (not EXPORT_NAME.fullmatch(part.name) or part.is_absolute() or "\\" in name
                            or "#" in name or not safe_label(name) or name in seen or info.is_dir()):
                        continue
                    seen.add(name)
                    yield (f"{path}#{name}", info.file_size, "zip_json", partial(zip_text, archive, info),
                           opened_signature)


def safe_id(value, *, required=False):
    if value is None and not required:
        return None
    if not isinstance(value, str) or not ID.fullmatch(value) or secret_text(value):
        raise ValueError("历史记录含无效 ID 或角色")
    return value


def history_record(row, locator):
    metadata = []
    chatgpt_rows(row, locator, metadata, [], 1)
    mapping = row.get("mapping") if isinstance(row, dict) else None
    if len(metadata) != 1 or not isinstance(mapping, dict):
        raise ValueError("ChatGPT 会话缺少可用的原始 ID 或 mapping")
    current = safe_id(row.get("current_node"))
    parent = safe_id(row.get("parent_conversation_id"))
    nodes = []
    for node_id, entry in mapping.items():
        if not isinstance(entry, dict):
            raise ValueError("ChatGPT mapping 节点须为对象")
        message = entry.get("message")
        parent_node = safe_id(entry.get("parent"))
        if message is None:
            message_id = role = created = None
        else:
            if not isinstance(message, dict):
                raise ValueError("ChatGPT message 字段须为对象")
            author = message.get("author")
            if author is not None and not isinstance(author, dict):
                raise ValueError("ChatGPT author 字段须为对象")
            message_id = safe_id(message.get("id"))
            role = safe_id((author or {}).get("role"))
            created = timestamp(message.get("create_time")) or None
        nodes.append((safe_id(node_id, required=True), message_id, parent_node, role, created))
    return metadata[0], (current, parent), nodes


def graph_diagnostics(current, nodes):
    parents = {node: parent for node, _, parent, _, _ in nodes}
    children = Counter(parent for parent in parents.values() if parent in parents)
    issue = Counter(branch_points=sum(count > 1 for count in children.values()),
                    missing_parent_links=sum(parent is not None and parent not in parents for parent in parents.values()),
                    missing_current_nodes=int(current is not None and current not in parents), cycles=0)
    checked = set()
    for node in parents:
        trail = set()
        while node in parents and node not in checked and node not in trail:
            trail.add(node)
            node = parents[node]
        if node in trail:
            issue["cycles"] += 1
        checked.update(trail)
    return issue


def history_source(vault, path):
    root = outside_git(source_path(path))
    if root.is_relative_to(vault.root) or root.is_dir() and vault.root.is_relative_to(root):
        raise ValueError("原始历史导出与 Vault 必须分开存放")
    return root


def inspect_history_diagnostics(vault, path):
    """Report parse and graph issues without exposing text or creating a Vault."""
    root = history_source(vault, path)
    shards = []
    for locator, size, kind, open_shard, _ in export_shards(root):
        report = {"ordinal": len(shards) + 1, "format": kind, "bytes": size, "valid_records": 0,
                  "invalid_records": 0, "nodes": 0, "status": "readable"}
        issues = Counter(branch_points=0, missing_parent_links=0, missing_current_nodes=0, cycles=0)
        try:
            with open_shard() as stream:
                for row in JSONStream(stream).conversations():
                    try:
                        _, (current, _), nodes = history_record(row, locator)
                    except (ValueError, TypeError, RecursionError):
                        report["invalid_records"] += 1
                        continue
                    report["valid_records"] += 1
                    report["nodes"] += len(nodes)
                    issues.update(graph_diagnostics(current, nodes))
        except (OSError, RuntimeError, ValueError, zipfile.BadZipFile, RecursionError):
            report["status"] = "unreadable_tail"
        shards.append(report | {"graph": dict(issues)})
    if not shards:
        raise ValueError("未找到受支持的 ChatGPT 会话 JSON 分片")
    return {"dry_run": True, "shards": shards,
            "valid_records": sum(shard["valid_records"] for shard in shards),
            "invalid_records": sum(shard["invalid_records"] for shard in shards),
            "unreadable_shards": sum(shard["status"] != "readable" for shard in shards)}


def flush_batch(vault, root, device, project, pending, *, checkpoint=None):
    manifest = {"schema": 1, "kind": "chatgpt", "root": str(root),
                "records": [record for record, _, _ in pending], "notes": []}
    added_nodes = added_conversations = 0
    with vault.connect(write=True) as db:
        result = vault.ingest(manifest, device, project, session=db) if pending else {"assets_added": 0}
        for record, (current, parent), nodes in pending:
            aid = "pc:" + digest("chatgpt", record["external_id"])
            added_conversations += db.execute("INSERT OR IGNORE INTO history_conversations VALUES (?,?,?,?)",
                                               (aid, digest(current, parent), current, parent)).rowcount
            for nid, mid, parent_node, role, created in nodes:
                added_nodes += db.execute("INSERT OR IGNORE INTO history_nodes VALUES (?,?,?,?,?,?,?)",
                                          (aid, nid, digest(mid, parent_node, role, created),
                                           mid, parent_node, role, created)).rowcount
        if checkpoint is not None:
            checkpoint(db)
    return result["assets_added"], added_conversations, added_nodes


def import_history(vault, path, device=None, project=None, batch_size=100, *, dry=False, resume=False):
    if not 1 <= batch_size <= 1000:
        raise ValueError("批大小须在 1–1000 之间")
    root = history_source(vault, path)
    if device is not None:
        with vault.connect() as db:
            host = vault.device(db, device)
            if host["target"]:
                raise ValueError("历史导入使用本地文件和本机设备 ID")
            if project:
                vault.project(db, project)
    elif not dry:
        raise ValueError("历史导入需要本机设备 ID")
    if resume:
        if dry:
            raise ValueError("断点续跑只用于正式导入，预检请使用 history inspect")
        return resume_history(vault, root, device, project, batch_size)
    sizes, pending = [], []
    years, roles = Counter(), Counter()
    conversations = node_count = batch_nodes = batches = assets_added = graph_added = nodes_added = 0
    oldest = newest = None
    try:
        for row, locator in exported_rows(root, sizes):
            record, relations, nodes = history_record(row, locator)
            conversations += 1
            node_count += len(nodes)
            for _, _, _, role, _ in nodes:
                if role:
                    roles[role] += 1
            if record["created"]:
                stamp = record["created"]
                years[stamp[:4]] += 1
                oldest = min(oldest or stamp, stamp)
                newest = max(newest or stamp, stamp)
            if not dry:
                pending.append((record, relations, nodes))
                batch_nodes += len(nodes)
                if len(pending) >= batch_size or batch_nodes >= 20_000:
                    a, g, n = flush_batch(vault, root, device, project, pending)
                    assets_added += a
                    graph_added += g
                    nodes_added += n
                    batches += 1
                    pending.clear()
                    batch_nodes = 0
        if pending:
            a, g, n = flush_batch(vault, root, device, project, pending)
            assets_added += a
            graph_added += g
            nodes_added += n
            batches += 1
    except READ_ERRORS as exc:
        detail = str(exc) if isinstance(exc, ValueError) and not isinstance(exc, UnicodeError) else "格式损坏或读取失败"
        raise ValueError(f"ChatGPT 历史读取中止，已提交 {batches} 批。{detail}") from None
    if not sizes:
        raise ValueError("未找到受支持的 ChatGPT 会话 JSON 分片")
    if not dry and batches:
        with vault.connect(write=True) as db:
            db.execute("UPDATE sources SET record_count=?, scanned_at=? WHERE device=? AND kind='chatgpt' AND root=?",
                       (conversations, now(), device, str(root)))
    return {"dry_run": dry, "shards": len(sizes), "uncompressed_bytes": sum(sizes),
            "conversation_records": conversations, "nodes": node_count, "roles": dict(sorted(roles.items())),
            "created_by_year": dict(sorted(years.items())), "first_created": oldest, "last_created": newest,
            "committed_batches": batches, "assets_added": assets_added, "conversation_graphs_added": graph_added,
            "nodes_added": nodes_added}


def file_signature(path):
    return stat_signature(path.stat())


def stat_signature(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def source_fingerprint(path):
    if linked(path):
        raise ValueError("无法确认原始导出文件版本")
    signature = file_signature(path)
    with path.open("rb") as file:
        if stat_signature(os.fstat(file.fileno())) != signature:
            raise ValueError("无法确认原始导出文件版本")
        fingerprint = file_digest(file, "sha256").hexdigest()
    require_signature(path, signature)
    return fingerprint, signature


def require_signature(path, signature):
    if linked(path) or file_signature(path) != signature:
        raise ValueError("导出文件在读取期间发生变化，请重新预检该文件")


def progress_row(db, key):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='history_import_progress'").fetchone():
        return 0, False
    row = db.execute("SELECT cursor,complete FROM history_import_progress WHERE id=?", (key,)).fetchone()
    return tuple(row) if row else (0, False)


def persist_progress(db, key, device, project, root, old, cursor, complete):
    db.execute(PROGRESS_TABLE)
    if progress_row(db, key) != old:
        raise ValueError("另一进程已更新相同导入断点，请重新续跑")
    db.execute("INSERT INTO history_import_progress VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
               "cursor=excluded.cursor,complete=excluded.complete,updated_at=excluded.updated_at",
               (key, device, project, str(root), cursor, complete, now()))


def resume_history(vault, root, device, project, batch_size):
    fingerprints = {}
    counts = dict.fromkeys(("shards", "skipped_shards", "previously_committed_records", "parsed_records",
                            "committed_batches", "assets_added", "conversation_graphs_added", "nodes_added"), 0)
    try:
        for locator, _, kind, open_shard, opened_signature in export_shards(root):
            path = Path(locator.rsplit("#", 1)[0] if kind == "zip_json" else locator)
            if path not in fingerprints:
                fingerprints[path] = source_fingerprint(path)
            fingerprint, signature = fingerprints[path]
            require_signature(path, signature)
            if opened_signature is not None and opened_signature != signature:
                raise ValueError("ZIP 容器在打开后发生变化")
            key = digest("chatgpt-resume-v1", device, project, str(root), locator, fingerprint)
            with vault.connect() as db:
                previous = progress_row(db, key)
            counts["shards"] += 1
            counts["previously_committed_records"] += previous[0]
            if previous[1]:
                counts["skipped_shards"] += 1
                continue
            pending, nodes_in_batch, cursor = [], 0, 0

            def flush(complete):
                nonlocal previous, nodes_in_batch
                require_signature(path, signature)

                def checkpoint(db):
                    require_signature(path, signature)
                    persist_progress(db, key, device, project, root, previous, cursor, complete)

                a, g, n = flush_batch(vault, root, device, project, pending, checkpoint=checkpoint)
                counts["assets_added"] += a
                counts["conversation_graphs_added"] += g
                counts["nodes_added"] += n
                counts["committed_batches"] += bool(pending)
                previous = cursor, complete
                pending.clear()
                nodes_in_batch = 0

            with open_shard() as stream:
                if kind == "json" and stat_signature(os.fstat(stream.fileno())) != signature:
                    raise ValueError("无法确认打开的 JSON 文件版本")
                for cursor, row in enumerate(JSONStream(stream).conversations(), start=1):
                    if cursor <= previous[0]:
                        continue
                    record = history_record(row, locator)
                    pending.append(record)
                    nodes_in_batch += len(record[2])
                    counts["parsed_records"] += 1
                    if len(pending) >= batch_size or nodes_in_batch >= 20_000:
                        flush(False)
            if cursor < previous[0]:
                raise ValueError("断点超出分片范围，请检查导出文件")
            flush(True)
    except READ_ERRORS as exc:
        detail = str(exc) if isinstance(exc, ValueError) and not isinstance(exc, UnicodeError) else "格式或读写错误"
        raise ValueError(f"ChatGPT 历史续跑中止，本次已提交 {counts['committed_batches']} 批。{detail}") from None
    if not counts["shards"]:
        raise ValueError("未找到受支持的 ChatGPT 会话 JSON 分片")
    with vault.connect(write=True) as db:
        db.execute("UPDATE sources SET record_count=?, scanned_at=? WHERE device=? AND kind='chatgpt' AND root=?",
                   (counts["previously_committed_records"] + counts["parsed_records"], now(), device, str(root)))
    return {"mode": "resume", "dry_run": False, **counts}


def history_status(vault, project=None):
    counts = {"conversations": 0, "graph_versions": 0, "node_versions": 0,
              "shard_versions": {"complete": 0, "partial": 0}}
    with vault.connect() as db:
        db.execute("BEGIN")
        if project:
            vault.project(db, project)
        if not features.enabled(db):
            return counts
        linked_project = (" WHERE EXISTS (SELECT 1 FROM asset_projects p WHERE p.asset=h.asset AND p.project=?)"
                          if project else "")
        filters = (project,) if project else ()
        counts["conversations"], counts["graph_versions"] = db.execute(
            "SELECT COUNT(DISTINCT h.asset),COUNT(*) FROM history_conversations h" + linked_project, filters).fetchone()
        counts["node_versions"] = db.execute("SELECT COUNT(*) FROM history_nodes h" + linked_project, filters).fetchone()[0]
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='history_import_progress'").fetchone():
            complete, partial = db.execute("SELECT COUNT(CASE WHEN complete=1 THEN 1 END),"
                                          "COUNT(CASE WHEN complete=0 THEN 1 END) FROM history_import_progress "
                                          "WHERE (? IS NULL OR project=?)", (project, project)).fetchone()
            counts["shard_versions"] = {"complete": complete, "partial": partial}
    return counts


def stage_history_summary(vault, device, project, conversation, topic, summary, *, dry=False):
    identifier = safe_id(conversation, required=True)
    summary = one_line(summary, 1600)
    with vault.connect(write=not dry) as db:
        vault.project(db, project)
        if vault.device(db, device)["target"]:
            raise ValueError("历史摘要需要本机设备 ID")
        source = db.execute("SELECT DISTINCT a.id FROM assets a JOIN asset_projects p ON p.asset=a.id "
                            "JOIN history_conversations h ON h.asset=a.id "
                            "WHERE p.project=? AND a.kind='chatgpt' AND a.identity=?", (project, identifier)).fetchone()
        if source is None:
            raise ValueError("摘要须引用本项目已经导入的会话")
        previous = db.execute("SELECT id FROM events WHERE project=? AND kind='knowledge' AND slot=? "
                              "AND summary=? AND sensitivity='local' AND EXISTS "
                              "(SELECT 1 FROM json_each(events.sources) WHERE value=?) ORDER BY id LIMIT 1",
                              (project, topic, summary, source[0])).fetchone()
        if previous is not None:
            return {"event_ids": [previous[0]], "added": 0, "dry_run": dry}
        related = db.execute("SELECT id FROM events WHERE project=? AND kind='knowledge' AND slot=? AND summary<>? "
                             "AND applied_at IS NOT NULL AND COALESCE((SELECT state FROM event_reviews WHERE "
                             "event=events.id ORDER BY sequence DESC LIMIT 1),'current')='current' "
                             "ORDER BY timestamp DESC,id LIMIT 1", (project, topic, summary)).fetchone()
        result = vault.save_events([{"project": project, "kind": "knowledge", "slot": topic, "summary": summary,
                                     "timestamp": now(), "sources": [source[0]], "confirmation": "recovered",
                                     "sensitivity": "local"}], device, dry, session=db)
        if not dry:
            review_event(vault, result["event_ids"][0], "ai_unverified", "conflict" if related else "pending",
                         "历史会话摘要待独立核对", [source[0]], related=related[0] if related else None, session=db)
    return result | {"related": related[0] if related else None}


def list_history(vault, project=None, conversation=None, limit=100):
    if not 1 <= limit <= 5000:
        raise ValueError("查询条数须在 1–5000 之间")
    if conversation:
        safe_id(conversation, required=True)
    with vault.connect() as db:
        if project:
            vault.project(db, project)
        if not features.enabled(db):
            return []
        condition = (" (? IS NULL OR a.identity=?) AND "
                     "(? IS NULL OR EXISTS (SELECT 1 FROM asset_projects p WHERE p.asset=a.id AND p.project=?)) ")
        params = (conversation, conversation, project, project, limit)
        if conversation:
            return [dict(row) for row in db.execute(
                "SELECT a.identity AS conversation_id,n.node_id,n.message_id,n.parent_node,n.role,n.created_at "
                "FROM history_nodes n JOIN assets a ON a.id=n.asset WHERE " + condition +
                "ORDER BY n.created_at,n.node_id,n.version LIMIT ?", params
            )]
        return [dict(row) for row in db.execute(
            "SELECT a.id AS source_id,a.identity AS conversation_id,h.current_node,h.parent_conversation "
            "FROM history_conversations h JOIN assets a ON a.id=h.asset WHERE " + condition +
            "ORDER BY a.identity,h.version LIMIT ?", params
        )]
