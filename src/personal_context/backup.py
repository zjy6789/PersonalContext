"""Consistent SQLite backups and recovery into a new Vault."""

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import tempfile
import time
from uuid import uuid4

from . import __version__
from .collect import safe_label, secret_text, timestamp
from .paths import outside_git, plain_path
from .store import SCHEMA_VERSION, check_database, normalize_event, now


FORMAT = "personalcontext.backup"
VERSION = 1
DB_MEMBER = ".state/index.sqlite3"
MANIFEST = "manifest.json"
MANIFEST_LIMIT = 1024 * 1024
TEXT_LIMIT = 5 * 1024 * 1024
COUNT_TABLES = ("assets", "observations", "sources", "projects", "locations", "events")
REQUIRED_TABLES = {*COUNT_TABLES, "settings", "devices", "scopes", "asset_projects"}


def backup_directory(vault, requested):
    directory = outside_git(requested or vault.root.parent / "pctx-backups" / vault.root.name)
    if directory.is_relative_to(vault.root):
        raise ValueError("备份目录须位于当前 Vault 之外")
    return directory


def private_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags, 0o600), "wb") as stream:
        stream.write(data)


def bounded_read(path, limit):
    if not path.is_file() or path.stat().st_size > limit:
        raise ValueError("备份成员缺失、不是普通文件或超出大小限制")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("备份成员超出大小限制")
    return data


def is_summary_name(name):
    return ((name == "summary.json" or name.endswith("-summary.json"))
            and all(char not in name for char in ("\\", ":")) and safe_label(name))


def allowed_member(relative):
    if not isinstance(relative, str):
        return False
    if relative in (DB_MEMBER, "INDEX.md"):
        return True
    parts = PurePosixPath(relative).parts
    return (len(parts) == 2 and parts[0] == "imports" and relative == "/".join(parts)
            and is_summary_name(parts[1]))


def validate_text(relative, data):
    if relative == "INDEX.md":
        if secret_text(data.decode("utf-8")):
            raise ValueError("Vault 索引含疑似凭据")
        return
    summary = json.loads(data)
    if (not isinstance(summary, dict) or set(summary) != {"schema", "events"}
            or type(summary["schema"]) is not int or summary["schema"] != 1
            or not isinstance(summary["events"], list)):
        raise ValueError("不支持的结构化导入材料")
    for entry in summary["events"]:
        normalize_event(entry, "backup")


def collect_materials(vault, staging):
    kept, skipped = [], 0
    index = plain_path(vault.root, "INDEX.md")
    if index.exists():
        data = bounded_read(index, TEXT_LIMIT)
        validate_text("INDEX.md", data)
        private_write(staging / "INDEX.md", data)
        kept.append("INDEX.md")
    directory = plain_path(vault.root, "imports")
    if directory.is_dir():
        for path in sorted(directory.iterdir()):
            if not is_summary_name(path.name):
                skipped += 1
                continue
            relative = f"imports/{path.name}"
            try:
                data = bounded_read(plain_path(vault.root, relative), TEXT_LIMIT)
                validate_text(relative, data)
            except (OSError, RecursionError, TypeError, ValueError):
                skipped += 1
                continue
            private_write(staging / relative, data)
            kept.append(relative)
    return kept, skipped


def snapshot_database(vault, destination):
    private_write(destination, b"")
    deadline = time.monotonic() + 30

    def progress(status, remaining, total):
        if status != sqlite3.SQLITE_DONE and time.monotonic() >= deadline:
            raise TimeoutError("SQLite 备份超时，请在写入活动减少后重试")

    with vault.connect() as source, closing(sqlite3.connect(destination)) as target:
        source.backup(target, pages=128, progress=progress, sleep=0.05)
        if target.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
            raise ValueError("无法生成独立的 SQLite 备份副本")


def database_counts(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version != SCHEMA_VERSION:
            raise ValueError(f"不支持的备份 SQLite Schema 版本 {version}")
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not REQUIRED_TABLES.issubset(tables) or not db.execute(
            "SELECT 1 FROM settings WHERE key='timezone' AND value<>''"
        ).fetchone():
            raise ValueError("备份数据库缺少所需结构或设置")
        if not check_database(db)["ok"]:
            raise ValueError("备份的 SQLite 完整性或来源关系检查失败")
        return {table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in COUNT_TABLES}


def checksum(path, *, target=None, maximum=None):
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            size += len(chunk)
            if maximum is not None and size > maximum:
                raise ValueError("备份文件尺寸与清单不一致")
            digest.update(chunk)
            if target:
                target.write(chunk)
    return {"size": size, "sha256": digest.hexdigest()}


def create_backup(vault, requested=None):
    directory = backup_directory(vault, requested)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    created = now()
    stamp = re.sub(r"[^0-9T]", "", created.split("+", 1)[0])
    destination = directory / f"pctx-backup-{stamp}-{uuid4().hex[:12]}"
    with tempfile.TemporaryDirectory(prefix=".pctx-backup-", dir=directory) as temp:
        staging = Path(temp) / "snapshot"
        snapshot_database(vault, staging / DB_MEMBER)
        counts = database_counts(staging / DB_MEMBER)
        materials, skipped = collect_materials(vault, staging)
        manifest = {
            "format": FORMAT, "version": VERSION, "db_schema": SCHEMA_VERSION,
            "app_version": __version__, "created_at": created, "counts": counts,
            "files": {name: checksum(staging / name) for name in (DB_MEMBER, *materials)},
            "skipped_imports": skipped,
        }
        private_write(staging / MANIFEST, (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode())
        staging.rename(destination)
    return {"backup": str(destination), **manifest}


def read_manifest(backup):
    manifest = json.loads(bounded_read(plain_path(backup, MANIFEST), MANIFEST_LIMIT))
    if (not isinstance(manifest, dict) or manifest.get("format") != FORMAT
            or type(manifest.get("version")) is not int or manifest["version"] != VERSION):
        raise ValueError("不支持的备份清单格式")
    if type(manifest.get("db_schema")) is not int or manifest["db_schema"] != SCHEMA_VERSION:
        raise ValueError("备份数据库版本与当前程序不兼容")
    if not isinstance(manifest.get("created_at"), str) or not timestamp(manifest["created_at"]):
        raise ValueError("备份清单缺少有效导出时间")
    counts, files = manifest.get("counts"), manifest.get("files")
    if (not isinstance(counts, dict) or set(counts) != set(COUNT_TABLES)
            or any(type(n) is not int or n < 0 for n in counts.values())):
        raise ValueError("备份清单中的表计数无效")
    if not isinstance(files, dict) or DB_MEMBER not in files:
        raise ValueError("备份清单缺少数据库")
    for name, info in files.items():
        if (not allowed_member(name) or not isinstance(info, dict) or set(info) != {"size", "sha256"}
                or type(info["size"]) is not int or info["size"] < 0
                or not isinstance(info["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", info["sha256"])):
            raise ValueError("备份清单包含无效成员或校验信息")
    return manifest


def list_backups(vault, requested=None):
    directory = backup_directory(vault, requested)
    results = []
    if directory.exists():
        for path in sorted(directory.glob("pctx-backup-*"), reverse=True):
            try:
                plain_path(directory, path.name)
                manifest = read_manifest(path)
                results.append({key: manifest[key] for key in ("created_at", "db_schema", "counts")}
                               | {"backup": str(path), "manifest_ok": True})
            except (OSError, RecursionError, ValueError):
                results.append({"backup": str(path), "manifest_ok": False})
    return {"directory": str(directory), "backups": results}


def verify_members(backup, staging, manifest):
    for name, expected in manifest["files"].items():
        source = plain_path(backup, name)
        if not source.is_file() or source.stat().st_size != expected["size"]:
            raise ValueError(f"备份文件缺失或尺寸不符 {name}")
        if name == DB_MEMBER:
            target = staging / name
            private_write(target, b"")
            with target.open("wb") as stream:
                actual = checksum(source, target=stream, maximum=expected["size"])
        else:
            data = bounded_read(source, min(expected["size"], TEXT_LIMIT))
            actual = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            if actual == expected:
                validate_text(name, data)
                private_write(staging / name, data)
        if actual != expected:
            raise ValueError(f"备份文件校验失败 {name}")
    counts = database_counts(staging / DB_MEMBER)
    if counts != manifest["counts"]:
        raise ValueError("备份数据库的表计数与清单不一致")
    return counts


def publish_vault(staging, destination):
    (staging / "exports").mkdir(mode=0o700)
    # Reserve the destination exclusively. Publish .state last, when the Vault becomes usable.
    destination.mkdir(mode=0o700)
    moved = []
    try:
        for name in ("INDEX.md", "imports", "exports", ".state"):
            path = staging / name
            if path.exists():
                path.rename(destination / name)
                moved.append(name)
    except OSError:
        for name in reversed(moved):
            (destination / name).rename(staging / name)
        destination.rmdir()
        raise


def restore_backup(source, target, *, dry=False):
    backup = outside_git(source)
    raw_target = Path(target).expanduser().absolute()
    if os.path.lexists(raw_target):
        raise ValueError("恢复目标已存在，请指定新的 Vault 路径")
    destination = outside_git(raw_target)
    if destination.is_relative_to(backup):
        raise ValueError("恢复目标须位于备份目录之外")
    if not destination.parent.is_dir():
        raise ValueError("恢复目标的父目录须已存在")
    manifest = read_manifest(backup)
    with tempfile.TemporaryDirectory(prefix=".pctx-restore-", dir=destination.parent) as temp:
        staging = Path(temp)
        counts = verify_members(backup, staging, manifest)
        if not dry:
            publish_vault(staging, destination)
    return {"vault": str(destination), "backup": str(backup), "db_schema": manifest["db_schema"],
            "counts": counts, "dry_run": dry, "integrity": "ok"}
