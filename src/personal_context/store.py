"""SQLite registry, source observations and reviewed memory."""

from contextlib import contextmanager, nullcontext
import datetime as dt
import hashlib
import json
import os
from pathlib import PurePosixPath, PureWindowsPath
import re
import sqlite3
from zoneinfo import ZoneInfo

from . import features
from .collect import ID, safe_label, secret_text, timestamp
from .paths import outside_git, plain_path


SCHEMA_VERSION = 1
ENTITY = re.compile(r"[a-z0-9][a-z0-9-]{0,62}", re.ASCII)
REF = re.compile(r"pc:[0-9a-f]{64}", re.ASCII)
STATUS = {"recovered", "user_confirmed", "verified", "hypothesis", "missing"}
SENSITIVITY = {"share", "project", "local"}
SECTIONS = {
    "background": "个人背景", "preference": "协作偏好", "goal": "项目目标", "state": "当前状态",
    "decision": "技术决策", "experiment": "实验结果", "knowledge": "研究背景与经验",
    "todo": "待办", "hypothesis": "尚待验证", "gap": "缺失资料",
}
COLLECTION_KINDS = {
    "inventory": "directory", "files": "file", "git": "git", "codex": "codex", "chatgpt": "chatgpt",
}
ASSET_FIELDS = {"kind", "external_id", "locator", "markers", "created", "updated", "cwd", "format", "turns",
                "nodes", "archived", "archived_at", "parents", "git", "relative", "size"}
FORMATS = {"codex-state-sqlite", "codex-history-sqlite", "codex-rollout-jsonl", "codex-index-jsonl", "chatgpt-export-json"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY, value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS devices (
    id TEXT PRIMARY KEY, os TEXT NOT NULL, target TEXT, launcher TEXT NOT NULL,
    status TEXT NOT NULL, checked_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS scopes (
    device TEXT NOT NULL REFERENCES devices(id), kind TEXT NOT NULL,
    path TEXT NOT NULL, PRIMARY KEY(device, kind, path)
);
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, category TEXT NOT NULL,
    status TEXT NOT NULL, aliases TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS locations (
    project TEXT NOT NULL REFERENCES projects(id), device TEXT NOT NULL REFERENCES devices(id),
    path TEXT NOT NULL, git TEXT NOT NULL, PRIMARY KEY(device, path)
);
CREATE TABLE IF NOT EXISTS assets (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, identity TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS observations (
    id TEXT PRIMARY KEY, asset TEXT NOT NULL REFERENCES assets(id),
    device TEXT NOT NULL REFERENCES devices(id), locator TEXT NOT NULL,
    payload TEXT NOT NULL, captured_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS observations_asset ON observations(asset);
CREATE TABLE IF NOT EXISTS asset_projects (
    asset TEXT NOT NULL REFERENCES assets(id), project TEXT NOT NULL REFERENCES projects(id),
    PRIMARY KEY(asset, project)
);
CREATE TABLE IF NOT EXISTS sources (
    device TEXT NOT NULL REFERENCES devices(id), kind TEXT NOT NULL,
    root TEXT NOT NULL, record_count INTEGER NOT NULL, notes TEXT NOT NULL,
    scanned_at TEXT NOT NULL, PRIMARY KEY(device,kind,root)
);
CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY, project TEXT REFERENCES projects(id), device TEXT NOT NULL REFERENCES devices(id),
    session_id TEXT, timestamp TEXT NOT NULL, kind TEXT NOT NULL, slot TEXT, summary TEXT NOT NULL,
    sources TEXT NOT NULL, confirmation TEXT NOT NULL, sensitivity TEXT NOT NULL,
    applied_at TEXT, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_project ON events(project, timestamp);
"""


def time_zone(zone):
    return dt.timezone.utc if zone == "UTC" else ZoneInfo(zone)


def now(zone=dt.timezone.utc):
    return dt.datetime.now(zone).isoformat(timespec="seconds")


def packed(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(*values):
    return hashlib.sha256(packed(values).encode()).hexdigest()


def entity(value):
    if not isinstance(value, str) or not ENTITY.fullmatch(value):
        raise ValueError("ID 仅支持 1–63 位小写英数字和连字符")
    return value


def one_line(value, maximum=240):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum or any(
        ord(char) < 32 or ord(char) == 127 for char in value
    ) or secret_text(value):
        raise ValueError("字段为空、超长、包含控制字符或疑似凭据")
    return value.strip()


def platform_path(value, platform):
    if platform == "windows":
        if value.startswith("\\\\?\\UNC\\"):
            value = "\\\\" + value[8:]
        elif value.startswith("\\\\?\\"):
            value = value[4:]
        path = PureWindowsPath(value)
        if not path.is_absolute() or not safe_label(str(path)):
            raise ValueError("需要 Windows 绝对路径")
        return path
    path = PurePosixPath(value)
    if not path.is_absolute() or not safe_label(str(path)):
        raise ValueError("需要 POSIX 绝对路径")
    return path


def within(path, parent, platform):
    try:
        return platform_path(path, platform).is_relative_to(platform_path(parent, platform))
    except (TypeError, ValueError):
        return False


class Vault:
    def __init__(self, root):
        self.root = outside_git(root)
        self.db_path = self.root / ".state" / "index.sqlite3"

    @contextmanager
    def connect(self, *, write=False, create=False, timeout=12):
        outside_git(self.root)
        for suffix in ("", "-wal", "-shm", "-journal"):
            plain_path(self.root, ".state/index.sqlite3" + suffix)
        options = "" if create else "?mode=rw" if write else "?mode=ro"
        try:
            db = sqlite3.connect(self.db_path.as_uri() + options, timeout=timeout, uri=True)
        except sqlite3.OperationalError:
            raise ValueError("无法打开 Vault，可先运行 pctx init") from None
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        try:
            with db:
                if not create:
                    version = db.execute("PRAGMA user_version").fetchone()[0]
                    if version != SCHEMA_VERSION:
                        raise ValueError(f"不支持的 Vault 数据库版本 {version}")
                if write:
                    db.execute("BEGIN IMMEDIATE")
                    if not create:
                        features.initialize(db)
                elif not create:
                    features.enabled(db)
                yield db
        finally:
            db.close()

    def initialize(self, zone):
        time_zone(zone)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        for directory in (".state", "exports"):
            plain_path(self.root, directory).mkdir(exist_ok=True, mode=0o700)
        plain_path(self.root, ".state/index.sqlite3")
        try:
            fd = os.open(self.db_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
        with self.connect(write=True, create=True) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            tables = db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()
            if version not in {0, SCHEMA_VERSION} or (version == 0 and tables):
                raise ValueError("已有数据库的版本或结构不受支持")
            for statement in SCHEMA.strip().split(";"):
                if statement.strip():
                    db.execute(statement)
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            db.execute("INSERT OR IGNORE INTO settings VALUES ('timezone', ?)", (zone,))
            features.initialize(db)
        index = plain_path(self.root, "INDEX.md")
        try:
            with index.open("x", encoding="utf-8") as stream:
                stream.write("# PersonalContext Vault\n\n使用 `pctx status` 查看来源和待审事项。"
                             "\n正式记忆和索引保存在 `.state/index.sqlite3`，可通过 CLI 导出。\n")
        except FileExistsError:
            pass
        return {"vault": str(self.root), "schema": SCHEMA_VERSION}

    @staticmethod
    def device(db, device):
        row = db.execute("SELECT * FROM devices WHERE id=?", (entity(device),)).fetchone()
        if row is None:
            raise ValueError(f"未知设备 {device}")
        return row

    @staticmethod
    def project(db, project):
        row = db.execute("SELECT * FROM projects WHERE id=?", (entity(project),)).fetchone()
        if row is None:
            raise ValueError(f"未知项目 {project}")
        return row

    def save_device(self, device, platform, target, launcher, status, dry=False):
        entity(device)
        if target and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}", target, re.ASCII):
            raise ValueError("SSH 目标应为已有本地 SSH 配置中的 Host 别名")
        if (platform == "windows") != (launcher.startswith("windows-")):
            raise ValueError("远程 Python 启动器与设备系统不匹配")
        with self.connect(write=not dry) as db:
            old = db.execute("SELECT os,target,launcher FROM devices WHERE id=?", (device,)).fetchone()
            if old and tuple(old) != (platform, target, launcher):
                raise ValueError("设备身份已注册并被用于来源定位")
            if not dry:
                db.execute("""INSERT INTO devices VALUES (?,?,?,?,?,?)
                          ON CONFLICT(id) DO UPDATE SET status=excluded.status, checked_at=excluded.checked_at""",
                       (device, platform, target, launcher, status, now()))
        return {"device": device, "status": status, "dry_run": dry}

    def set_scope(self, device, kind, path, dry=False):
        with self.connect(write=not dry) as db:
            host = self.device(db, device)
            path = str(platform_path(path, host["os"]))
            if not dry:
                db.execute("INSERT OR IGNORE INTO scopes VALUES (?,?,?)", (device, kind, path))
        return {"device": device, "kind": kind, "path": path, "dry_run": dry}

    @staticmethod
    def assert_scope(db, device, kind, root):
        host = Vault.device(db, device)
        for row in db.execute("SELECT path FROM scopes WHERE device=? AND kind=?", (device, kind)):
            if within(root, row["path"], host["os"]):
                return
        raise ValueError("远端来源超出已登记的采集范围")

    def save_project(self, project, title, category, status, aliases, dry=False):
        entity(project)
        fields = (one_line(title), one_line(category), one_line(status))
        aliases = sorted({one_line(alias) for alias in aliases}, key=str.casefold)
        with self.connect(write=not dry) as db:
            if not dry:
                db.execute("""INSERT INTO projects VALUES (?,?,?,?,?)
                          ON CONFLICT(id) DO UPDATE SET title=excluded.title, category=excluded.category,
                          status=excluded.status, aliases=excluded.aliases""",
                       (project, *fields, packed(aliases)))
        return {"project": project, "dry_run": dry}

    def save_location(self, project, device, path, git, dry=False):
        if git and (re.fullmatch(r"[\w.-]+/[\w./-]+", git) is None or not safe_label(git)):
            raise ValueError("Git 身份应为 host/owner/repo，省略认证及传输字段")
        with self.connect(write=not dry) as db:
            self.project(db, project)
            host = self.device(db, device)
            path = str(platform_path(path, host["os"]))
            rows = db.execute("SELECT project,path FROM locations WHERE device=?", (device,))
            for row in rows:
                if platform_path(path, host["os"]) == platform_path(row["path"], host["os"]):
                    if row["project"] != project:
                        raise ValueError("该设备位置已关联另一项目")
                    path = row["path"]
                    break
            if not dry:
                db.execute("""INSERT INTO locations VALUES (?,?,?,?)
                          ON CONFLICT(device,path) DO UPDATE SET git=excluded.git""",
                       (project, device, path, git))
        return {"project": project, "device": device, "path": path, "dry_run": dry}

    @staticmethod
    def matches(db, device, path, git=""):
        platform = Vault.device(db, device)["os"]
        rows = db.execute("SELECT project,device,path,git FROM locations").fetchall()
        by_path = [(len(platform_path(row["path"], platform).parts), row["project"]) for row in rows
                   if row["device"] == device and path and within(path, row["path"], platform)]
        if by_path:
            depth = max(length for length, _ in by_path)
            return "path", sorted({project for length, project in by_path if length == depth})
        if git:
            projects = sorted({row["project"] for row in rows if row["git"] and row["git"] == git})
            if projects:
                return "git", projects
        if path:
            try:
                name = platform_path(path, platform).name.casefold()
            except ValueError:
                return "unknown", []
            if name:
                projects = [row["id"] for row in db.execute("SELECT id,title,aliases FROM projects ORDER BY id")
                            if name in {row["id"].casefold(), row["title"].casefold(),
                                        *(alias.casefold() for alias in json.loads(row["aliases"]))}]
                if projects:
                    return "alias", projects
        return "unknown", []

    def ingest(self, manifest, device, project=None, dry=False, *, session=None):
        with (self.connect(write=not dry) if session is None else nullcontext(session)) as db:
            host = self.device(db, device)
            kind, root, records, notes = validate_manifest(manifest, host["os"])
            if host["target"]:
                self.assert_scope(db, device, kind, root)
            if project:
                self.project(db, project)
                if kind not in {"codex", "chatgpt"}:
                    method, matches = self.matches(db, device, root)
                    if matches != [project] or method != "path":
                        raise ValueError("来源路径须匹配该项目的已登记位置")
            added_assets = added_observations = linked_count = 0
            seen_assets, seen_observations, seen_links = set(), set(), set()
            batch_time = now()
            matched_codex = {}
            if kind == "codex":
                for record in records:
                    if record.get("cwd"):
                        method, matches = self.matches(db, device, record["cwd"])
                        if method == "path" and len(matches) == 1:
                            matched_codex.setdefault(record["external_id"], set()).add(matches[0])
            for record in records:
                sid = record["external_id"]
                locator = record["locator"]
                identity = sid if kind in {"codex", "chatgpt", "git"} else f"{device}:{sid}"
                aid = "pc:" + digest(record["kind"], identity)
                oid = digest(aid, device, record)
                if kind == "chatgpt":
                    linked_project = project
                else:
                    if kind == "codex":
                        matches = sorted(matched_codex.get(sid, ()))
                        reason = "path"
                        if project and not matches and db.execute(
                            "SELECT 1 FROM asset_projects WHERE asset=? AND project=?", (aid, project)
                        ).fetchone():
                            matches = [project]
                    else:
                        reason, matches = self.matches(db, device, locator, record.get("git", ""))
                    linked_project = matches[0] if reason in {"path", "git"} and len(matches) == 1 else None
                    if project and linked_project != project:
                        continue
                if dry:
                    added_assets += aid not in seen_assets and not db.execute(
                        "SELECT 1 FROM assets WHERE id=?", (aid,)
                    ).fetchone()
                    added_observations += oid not in seen_observations and not db.execute(
                        "SELECT 1 FROM observations WHERE id=?", (oid,)
                    ).fetchone()
                    linked_count += bool(linked_project) and (aid, linked_project) not in seen_links and not db.execute(
                        "SELECT 1 FROM asset_projects WHERE asset=? AND project=?", (aid, linked_project)
                    ).fetchone()
                    seen_assets.add(aid)
                    seen_observations.add(oid)
                    seen_links.add((aid, linked_project))
                    continue
                added_assets += db.execute("INSERT OR IGNORE INTO assets VALUES (?,?,?)",
                                           (aid, record["kind"], identity)).rowcount
                db.execute("UPDATE assets SET identity=? WHERE id=? AND identity=?", (identity, aid, aid))
                added_observations += db.execute("INSERT OR IGNORE INTO observations VALUES (?,?,?,?,?,?)",
                                                 (oid, aid, device, locator, packed(record), batch_time)).rowcount
                if linked_project:
                    linked_count += db.execute("INSERT OR IGNORE INTO asset_projects VALUES (?,?)",
                                               (aid, linked_project)).rowcount
            if not dry:
                db.execute("""INSERT INTO sources VALUES (?,?,?,?,?,?)
                              ON CONFLICT(device,kind,root) DO UPDATE SET record_count=excluded.record_count,
                              notes=excluded.notes, scanned_at=excluded.scanned_at""",
                           (device, kind, root, len(records), packed(notes), batch_time))
        return {"parsed": len(records), "assets_added": added_assets, "observations_added": added_observations,
                "project_links_added": linked_count, "notes": notes, "dry_run": dry}

    def save_events(self, entries, device, dry=False, *, session=None):
        added = 0
        ids = []
        pending = set()
        with (self.connect(write=not dry) if session is None else nullcontext(session)) as db:
            self.device(db, device)
            for item in entries:
                event = normalize_event(item, device)
                if event["project"]:
                    self.project(db, event["project"])
                for source in event["sources"]:
                    if source.startswith("pc:") and not db.execute("SELECT 1 FROM assets WHERE id=?", (source,)).fetchone():
                        raise ValueError("事件引用了未知的来源 ID")
                event_id = "evt-" + digest(event)
                ids.append(event_id)
                if dry:
                    added += event_id not in pending and not db.execute(
                        "SELECT 1 FROM events WHERE id=?", (event_id,)
                    ).fetchone()
                    pending.add(event_id)
                else:
                    added += db.execute(
                        """INSERT OR IGNORE INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL,?)""",
                        (event_id, event["project"], device, event["session_id"], event["timestamp"], event["kind"],
                         event["slot"], event["summary"], packed(event["sources"]), event["confirmation"],
                         event["sensitivity"], now())
                    ).rowcount
        return {"event_ids": ids, "added": added, "dry_run": dry}

    def apply_event(self, event_id, dry=False, *, session=None):
        with (self.connect(write=not dry) if session is None else nullcontext(session)) as db:
            record = db.execute("SELECT applied_at FROM events WHERE id=?", (event_id,)).fetchone()
            if record is None:
                raise ValueError("找不到待处理事件")
            will_apply = not record["applied_at"]
            if will_apply and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                         "AND name='history_knowledge_events'").fetchone():
                review = db.execute("SELECT r.basis,r.state FROM history_knowledge_events h LEFT JOIN event_reviews r "
                                    "ON r.event=h.event WHERE h.event=? ORDER BY r.sequence DESC LIMIT 1",
                                    (event_id,)).fetchone()
                if review and (review["basis"] in {None, "legacy", "ai_unverified"} or
                               review["state"] not in {"current", "stale"}):
                    raise ValueError("历史知识候选需要完成有证据的复核才能应用")
            if will_apply and not dry:
                db.execute("UPDATE events SET applied_at=? WHERE id=?", (now(), event_id))
        return {"event_id": event_id, "newly_applied": will_apply, "dry_run": dry}


def validate_manifest(manifest, platform):
    if not isinstance(manifest, dict) or manifest.get("schema") != 1 or manifest.get("kind") not in COLLECTION_KINDS:
        raise ValueError("不支持的来源清单格式")
    kind = manifest["kind"]
    root = manifest.get("root")
    records = manifest.get("records")
    notes = manifest.get("notes", [])
    if not isinstance(root, str) or not isinstance(records, list) or len(records) > 125_000 or not isinstance(notes, list):
        raise ValueError("来源清单字段无效或超出上限")
    platform_path(root, platform)
    if len(notes) > 2000:
        raise ValueError("来源清单诊断条数超出上限")
    for note in notes:
        one_line(note, 350)
    for row in records:
        if not isinstance(row, dict) or row.get("kind") != COLLECTION_KINDS[kind] or set(row) - ASSET_FIELDS:
            raise ValueError("来源清单中存在未识别字段")
        sid, locator = row.get("external_id"), row.get("locator")
        if not safe_label(locator) or not within(locator.split("#", 1)[0] if kind == "chatgpt" else locator, root, platform):
            raise ValueError("来源记录越过采集范围")
        if not isinstance(sid, str) or (kind in {"git", "codex", "chatgpt"} and (not ID.fullmatch(sid) or secret_text(sid))):
            raise ValueError("来源记录 ID 无效")
        if kind in {"files", "inventory"} and sid != locator:
            raise ValueError("文件或目录标识须与位置一致")
        if "cwd" in row and row["cwd"] and not safe_label(row["cwd"]):
            raise ValueError("来源工作目录不可保存")
        for field in ("created", "updated", "archived_at"):
            if field in row and row[field] != "" and (not isinstance(row[field], str) or timestamp(row[field]) != row[field]):
                raise ValueError("来源时间字段无效")
        for field in ("size", "nodes", "turns"):
            if field in row and (type(row[field]) is not int or row[field] < 0):
                raise ValueError("来源计数字段无效")
        if "archived" in row and row["archived"] is not None and type(row["archived"]) is not bool:
            raise ValueError("来源归档状态无效")
        if "format" in row and row["format"] not in FORMATS:
            raise ValueError("来源格式无效")
        if "git" in row and row["git"] and (not safe_label(row["git"]) or not re.fullmatch(r"[\w./-]+", row["git"])):
            raise ValueError("Git 来源身份无效")
        if "parents" in row and (not isinstance(row["parents"], str) or not re.fullmatch(r"[a-f0-9 ]*", row["parents"])):
            raise ValueError("Git 父提交无效")
        if "markers" in row and (not isinstance(row["markers"], str) or not re.fullmatch(r"[\w.,-]*", row["markers"])):
            raise ValueError("目录标识无效")
        if "relative" in row and not safe_label(row["relative"]):
            raise ValueError("文件相对位置无效")
    return kind, root, records, notes


def normalize_event(item, device):
    if not isinstance(item, dict):
        raise ValueError("事件条目须为对象")
    expected = {"project", "session_id", "timestamp", "kind", "slot", "summary", "sources", "confirmation", "sensitivity"}
    if set(item) - expected:
        raise ValueError("存在未识别的事件字段")
    project = item.get("project") or None
    kind, confirmation, sensitivity = item.get("kind"), item.get("confirmation"), item.get("sensitivity", "local")
    if kind not in SECTIONS or confirmation not in STATUS or sensitivity not in SENSITIVITY:
        raise ValueError("事件类型、确认状态或敏感程度无效")
    if project is None and kind not in {"background", "preference", "gap"}:
        raise ValueError("该类型需要项目 ID")
    if ((kind == "hypothesis") != (confirmation == "hypothesis")
            or (kind == "gap") != (confirmation == "missing")):
        raise ValueError("推测和缺失事件须使用对应确认状态")
    stamp = timestamp(item.get("timestamp"))
    if not stamp:
        raise ValueError("事件需要有效时间")
    sources = item.get("sources")
    if not isinstance(sources, list) or not 1 <= len(sources) <= 12:
        raise ValueError("事件需要 1–12 个来源引用")
    for source in sources:
        if not isinstance(source, str) or (not REF.fullmatch(source) and
            not source.startswith(("user:", "review:", "gap:"))):
            raise ValueError("来源须为 pc: 来源 ID，或 user:、review:、gap: 说明")
        one_line(source)
    session = item.get("session_id") or None
    if session and (not isinstance(session, str) or not ID.fullmatch(session) or secret_text(session)):
        raise ValueError("会话 ID 无效")
    slot = item.get("slot") or None
    if slot:
        entity(slot)
    return {"project": project, "device": device, "session_id": session, "timestamp": stamp,
            "kind": kind, "slot": slot, "summary": one_line(item.get("summary"), 1600),
            "sources": sorted(set(sources)), "confirmation": confirmation, "sensitivity": sensitivity}

def check_database(db):
    checks = [row[0] for row in db.execute("PRAGMA integrity_check")]
    foreign = sum(1 for _ in db.execute("PRAGMA foreign_key_check"))
    extension = features.enabled(db)
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if (extension or tables & features.TABLES) and not features.TABLES.issubset(tables):
        raise ValueError("历史恢复扩展缺少必要表")
    portable = " AND NOT EXISTS (SELECT 1 FROM exchange_sources x WHERE x.asset=a.id)" if extension else ""
    orphan = db.execute("SELECT COUNT(*) FROM assets a WHERE NOT EXISTS "
                        "(SELECT 1 FROM observations o WHERE o.asset=a.id)" + portable).fetchone()[0]
    refs = set()
    for (sources,) in db.execute("SELECT sources FROM events"):
        values = json.loads(sources)
        if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
            raise ValueError("事件来源列表无效")
        refs.update(value for value in values if value.startswith("pc:"))
    if extension:
        for (sources,) in db.execute("SELECT sources FROM event_reviews"):
            values = json.loads(sources)
            if not isinstance(values, list) or not all(isinstance(ref, str) and REF.fullmatch(ref) for ref in values):
                raise ValueError("质量来源列表无效")
            refs.update(values)
        for (quality,) in db.execute("SELECT original_quality FROM exchange_events WHERE original_quality IS NOT NULL"):
            refs.update(json.loads(quality).get("source_ids", []))
    missing = sorted(ref for ref in refs if not db.execute(
        "SELECT 1 FROM assets WHERE id=?", (ref,)
    ).fetchone())
    return {"ok": checks == ["ok"] and not foreign and not orphan and not missing,
            "integrity": checks, "broken_foreign_keys": foreign, "orphan_assets": orphan, "missing_refs": missing}
