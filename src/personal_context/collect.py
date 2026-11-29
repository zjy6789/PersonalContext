"""Read-only collectors. This module also runs on an SSH peer via stdin."""

import datetime as dt
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import subprocess
import zipfile


SENSITIVE_NAME = re.compile(
    r"(^|[._ -])(auth|cookies?|credentials?|passwords?|secrets?|tokens?|api[._ -]?keys?|private[._ -]?keys?|"
    r"id_rsa|id_ed25519|id_ecdsa)([._ -]|$)", re.I
)
SECRET_TEXT = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk-(?:proj-)?[\w-]{12,}|gh[pousr]_[A-Za-z0-9]{20,}|"
    r"github_pat_[\w]{20,}|AKIA[A-Z0-9]{16})\b|\b(?:authorization\s*:\s*)?bearer\s+[A-Za-z0-9._=-]{8,}|"
    r"\b(?:password|passwd|token|api[_ -]?key|secret|cookie|authorization)[\"']?\s*[:=]\s*[\"']?[^\s\"',;]{4,}|"
    r"\b[a-z][a-z0-9+.-]*://[^/\s]+:[^/\s]+@", re.I
)
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}", re.ASCII)
EXPORT_NAME = re.compile(r"conversations(?:[-_]\d+)?\.json", re.I)
STATE_NAME = re.compile(r"state_\d+\.sqlite")
HISTORY_NAME = re.compile(r"thread_history_\d+\.sqlite")
SKIP = {"build", "dist", "node_modules", "vendor", "target", "venv", "__pycache__", "site-packages"}
FILE_TYPES = {".md", ".rst", ".txt", ".csv", ".tsv", ".json", ".jsonl", ".yaml", ".yml", ".pdf", ".docx",
              ".ipynb", ".toml", ".py", ".cpp", ".hpp", ".c", ".h", ".swift", ".log", ".tex", ".m"}
MARKERS = (".git", "README.md", "AGENTS.md", "CMakeLists.txt", "pyproject.toml", "Package.swift", "requirements.txt")
MAX_JSON = 128 * 1024 * 1024
MAX_LINE = 4 * 1024 * 1024


def secret_text(value):
    return bool(SECRET_TEXT.search(value))


def safe_label(value):
    if not isinstance(value, str) or not value or len(value) > 2048:
        return False
    if any(ord(char) < 32 or ord(char) == 127 for char in value) or secret_text(value):
        return False
    return all(not SENSITIVE_NAME.search(part) and not part.startswith(".env") and part not in {
        ".ssh", ".aws", ".gnupg", ".kube", ".azure", ".git", "..", "browser", "keychains",
    } and not part.endswith((".pem", ".key", ".pfx", ".p12", ".kdbx")) for part in re.split(r"[\\/]", value.lower()))


def linked(path):
    return path.is_symlink() or bool(getattr(path.lstat(), "st_file_attributes", 0) & 0x400)


def source_path(value):
    raw = Path(os.path.abspath(Path(value).expanduser()))
    if not safe_label(str(raw)):
        raise ValueError("来源路径不在可读取范围内")
    resolved = raw.resolve(strict=True)
    if not safe_label(str(resolved)) or linked(raw):
        raise ValueError("来源路径指向链接或排除位置")
    return resolved


def timestamp(value):
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if abs(value) > 100_000_000_000:
                value /= 1000
            return dt.datetime.fromtimestamp(value, dt.timezone.utc).isoformat(timespec="milliseconds")
        if isinstance(value, str) and len(value) <= 40:
            stamp = dt.datetime.fromisoformat(value)
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=dt.timezone.utc)
            return stamp.astimezone(dt.timezone.utc).isoformat(timespec="milliseconds")
    except (OverflowError, OSError, ValueError):
        pass
    return ""


def asset(kind, external_id, locator, **fields):
    return {"kind": kind, "external_id": external_id, "locator": str(locator), **fields}


def walk(root, depth, limit):
    count = 0
    for current, dirs, files in os.walk(root, followlinks=False):
        count += 1
        if count > limit:
            return
        folder = Path(current)
        dirs[:] = [
            name for name in sorted(dirs, key=str.casefold)
            if len(folder.relative_to(root).parts) < depth and not name.startswith(".")
            and name.lower() not in SKIP and safe_label(name) and not linked(folder / name)
        ]
        yield folder, sorted(files, key=str.casefold)


def inventory(root, depth, limit, records, notes):
    for folder, _ in walk(root, depth, limit + 1):
        markers = [marker for marker in MARKERS if (folder / marker).exists()]
        if len(records) >= limit:
            notes.append("目录索引达到条数上限")
            break
        records.append(asset("directory", str(folder), folder, markers=",".join(markers)))


def project_files(root, depth, limit, records, notes):
    for folder, names in walk(root, depth, min(100_000, max(500, limit * 4))):
        for name in names:
            f = folder / name
            if name.startswith(".") or not safe_label(name) or f.suffix.lower() not in FILE_TYPES:
                continue
            if linked(f) or not f.is_file():
                continue
            if len(records) >= limit:
                notes.append("文件索引达到条数上限")
                return
            stat = f.stat()
            records.append(asset("file", str(f), f, updated=timestamp(stat.st_mtime),
                                 size=stat.st_size, relative=f.relative_to(root).as_posix()))


def git_output(root, *args, timeout=25):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")
    result = subprocess.run(["git", "--no-pager", "-C", str(root), *args], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout, check=False)
    if result.returncode:
        return None
    return result.stdout.decode("utf-8", errors="replace").strip()


def git_identity(root):
    # Remove transport, userinfo, query parameters and fragments before retaining an identity.
    raw = git_output(root, "config", "--local", "--no-includes", "--get", "remote.origin.url")
    if not raw:
        return ""
    from urllib.parse import urlsplit

    try:
        if "://" in raw:
            parsed = urlsplit(raw)
            if parsed.scheme.lower() not in {"https", "http", "ssh", "git"} or not parsed.hostname:
                return ""
            host, path = parsed.hostname, parsed.path
        else:
            match = re.fullmatch(r"(?:[^/@:\s]+@)?([\w.-]+):([^?#\r\n]+)", raw)
            if not match or len(match[1]) == 1:
                return ""
            host, path = match.groups()
    except ValueError:
        return ""
    path = path.strip("/").removesuffix(".git")
    identity = f"{host.lower()}/{path}"
    if "/" not in path or not re.fullmatch(r"[\w./-]+", identity) or not safe_label(identity):
        return ""
    return identity.lower() if host.lower() == "github.com" else identity


def git_history(root, limit, records, notes):
    if not ((root / ".git").is_dir() or (root / ".git").is_file()):
        raise ValueError("Git 导入需要仓库根目录")
    output = git_output(root, "log", "--all", f"--max-count={limit + 1}", "--format=%H%x09%cI%x09%P")
    if output is None:
        raise ValueError("Git 历史读取失败或仓库为空")
    identity = git_identity(root)
    for row in output.splitlines()[:limit]:
        oid, date, *parent_fields = row.split("\t")
        parents = parent_fields[0] if parent_fields else ""
        records.append(asset("git", oid, root, updated=timestamp(date), parents=parents, git=identity))
    if len(output.splitlines()) > limit:
        notes.append("Git 历史达到条数上限")


def readonly_db(path):
    wal, shm = (Path(str(path) + ext) for ext in ("-wal", "-shm"))
    if wal.exists() != shm.exists():
        raise ValueError("SQLite WAL 与 SHM 未成对，跳过以保持来源只读")
    if wal.exists() and (linked(wal) or linked(shm)):
        raise ValueError("SQLite WAL 或 SHM 指向链接")
    flags = "mode=ro" if wal.exists() else "mode=ro&immutable=1"
    return sqlite3.connect(path.as_uri() + "?" + flags, uri=True, timeout=4)


def sqlite_codex(path, limit):
    from contextlib import closing

    with closing(readonly_db(path)) as db:
        if STATE_NAME.fullmatch(path.name):
            cols = {col[1] for col in db.execute("PRAGMA table_info(threads)")}
            if "id" not in cols:
                raise ValueError("不支持的 Codex threads 表")
            fields = ("id", "cwd", "created_at", "updated_at", "archived", "archived_at",
                      "created_at_ms", "updated_at_ms")
            query = ", ".join(field if field in cols else "NULL" for field in fields)
            order = "updated_at_ms" if "updated_at_ms" in cols else "updated_at" if "updated_at" in cols else "id"
            for sid, cwd, created, updated, archived, archived_at, created_ms, updated_ms in db.execute(
                f"SELECT {query} FROM threads ORDER BY {order} DESC, id LIMIT ?", (limit,)
            ):
                if isinstance(sid, str) and ID.fullmatch(sid) and not secret_text(sid):
                    yield asset("codex", sid, path, format="codex-state-sqlite",
                                cwd=cwd if safe_label(cwd) else "", created=timestamp(created_ms or created),
                                updated=timestamp(updated_ms or updated),
                                archived=None if archived is None else bool(archived), archived_at=timestamp(archived_at))
        else:
            cols = {col[1] for col in db.execute("PRAGMA table_info(thread_turns)")}
            if not {"thread_id", "started_at"}.issubset(cols):
                raise ValueError("不支持的 Codex thread_turns 表")
            finish = "completed_at" if "completed_at" in cols else "started_at"
            for sid, count, first, last in db.execute(
                f"""SELECT thread_id, COUNT(*), MIN(started_at), MAX(COALESCE({finish},started_at))
                    FROM thread_turns GROUP BY thread_id ORDER BY MAX(started_at) DESC, thread_id LIMIT ?""", (limit,)
            ):
                if isinstance(sid, str) and ID.fullmatch(sid) and not secret_text(sid):
                    yield asset("codex", sid, path, format="codex-history-sqlite", turns=count,
                                created=timestamp(first), updated=timestamp(last))


def rollout_meta(path):
    with path.open("rb") as stream:
        for _ in range(8):
            line = stream.readline(MAX_LINE + 1)
            if not line:
                break
            if len(line) > MAX_LINE:
                raise ValueError("Codex 元数据行超出上限")
            row = json.loads(line)
            if isinstance(row, dict) and row.get("type") in {"session_meta", "sessionMeta"}:
                meta = row.get("payload")
            elif isinstance(row, dict) and "cwd" in row and ("id" in row or "session_id" in row):
                meta = row
            else:
                continue
            if not isinstance(meta, dict):
                break
            sid = meta.get("id") or meta.get("session_id")
            if isinstance(sid, str) and ID.fullmatch(sid) and not secret_text(sid):
                cwd = meta.get("cwd")
                return asset("codex", sid, path, cwd=cwd if safe_label(cwd) else "", format="codex-rollout-jsonl",
                             created=timestamp(meta.get("timestamp") or row.get("timestamp")),
                             updated=timestamp(path.stat().st_mtime), archived="archived_sessions" in path.parts)
            break
    raise ValueError("找不到可识别的 Codex 会话头")


def codex_history(root, limit, records, notes):
    if root.is_file():
        files = [root]
    else:
        files = []
        for sub in ("sessions", "archived_sessions"):
            d = root / sub
            if d.is_dir() and not linked(d):
                for folder, names in walk(d, 6, 10_000):
                    files.extend(folder / name for name in names if name.startswith("rollout-") and name.endswith(".jsonl"))
        files = sorted(files, key=lambda p: (p.name, str(p)), reverse=True)
        files = sorted(p for p in root.iterdir() if STATE_NAME.fullmatch(p.name)) + files + sorted(
            p for p in root.iterdir() if HISTORY_NAME.fullmatch(p.name) or p.name == "session_index.jsonl"
        )
    if not files:
        notes.append("未发现受支持的 Codex 历史来源")
    # Bound each storage format independently so the index, rollouts and projection remain visible.
    for f in files[:limit * 4 + 4]:
        if linked(f) or not f.is_file() or not safe_label(str(f)):
            continue
        try:
            if STATE_NAME.fullmatch(f.name) or HISTORY_NAME.fullmatch(f.name):
                records.extend(sqlite_codex(f, limit))
            elif f.name == "session_index.jsonl":
                with f.open("rb") as stream:
                    for _ in range(limit):
                        line = stream.readline(MAX_LINE + 1)
                        if not line:
                            break
                        if len(line) > MAX_LINE:
                            raise ValueError("Codex 索引行超出上限")
                        try:
                            row = json.loads(line)
                        except (ValueError, UnicodeError):
                            notes.append("跳过 Codex 索引内一行损坏数据")
                            continue
                        sid = row.get("id") if isinstance(row, dict) else None
                        if isinstance(sid, str) and ID.fullmatch(sid) and not secret_text(sid):
                            records.append(asset("codex", sid, f, updated=timestamp(row.get("updated_at")),
                                                 format="codex-index-jsonl"))
            elif f.suffix == ".jsonl":
                records.append(rollout_meta(f))
            else:
                notes.append("跳过不支持的 Codex 文件格式")
        except (ValueError, UnicodeError, OSError, sqlite3.Error):
            notes.append(f"跳过无法解析的 Codex 来源 {f.name}")
    if len(files) > limit * 4 + 4:
        notes.append("Codex 文件发现达到上限")


def chatgpt_rows(data, locator, records, notes, limit):
    if isinstance(data, dict):
        data = data.get("conversations", [data])
    if not isinstance(data, list):
        raise ValueError("ChatGPT JSON 须包含会话列表")
    for row in data:
        if len(records) >= limit:
            notes.append("ChatGPT 导入达到条数上限")
            return
        if not isinstance(row, dict):
            continue
        cid = row.get("conversation_id") or row.get("id")
        if not isinstance(cid, str) or not ID.fullmatch(cid) or secret_text(cid):
            notes.append("跳过缺少有效 ID 的 ChatGPT 会话")
            continue
        mapping = row.get("mapping")
        records.append(asset("chatgpt", cid, locator, created=timestamp(row.get("create_time")),
                             updated=timestamp(row.get("update_time")), format="chatgpt-export-json",
                             nodes=len(mapping) if isinstance(mapping, dict) else 0))


def chatgpt_history(root, limit, records, notes):
    if root.is_dir():
        files = [folder / name for folder, names in walk(root, 4, 500) for name in names
                 if EXPORT_NAME.fullmatch(name)]
    else:
        files = [root]
    for f in files:
        if len(records) >= limit:
            break
        if linked(f) or not f.is_file() or not safe_label(str(f)):
            continue
        try:
            if f.suffix.lower() == ".zip":
                with zipfile.ZipFile(f) as archive:
                    seen = set()
                    for info in archive.infolist():
                        part = PurePosixPath(info.filename)
                        if (part.is_absolute() or not safe_label(info.filename) or info.filename in seen
                                or not EXPORT_NAME.fullmatch(part.name) or info.file_size > MAX_JSON):
                            continue
                        seen.add(info.filename)
                        try:
                            with archive.open(info) as stream:
                                chatgpt_rows(json.load(stream), f"{f}#{info.filename}", records, notes, limit)
                        except (ValueError, OSError, zipfile.BadZipFile, RuntimeError, RecursionError):
                            notes.append(f"跳过损坏或不可读的 ChatGPT 会话分片 {part.name}")
                        if len(records) >= limit:
                            break
            elif f.suffix.lower() == ".json" and f.stat().st_size <= MAX_JSON:
                with f.open("rb") as stream:
                    chatgpt_rows(json.load(stream), f, records, notes, limit)
            else:
                notes.append(f"跳过超出大小上限或格式未受支持的文件 {f.name}")
        except (ValueError, UnicodeError, OSError, zipfile.BadZipFile, RuntimeError, RecursionError):
            notes.append(f"跳过损坏或不可读的 ChatGPT 来源 {f.name}")
    if not records and not notes:
        notes.append("未发现 ChatGPT 会话数据")


COLLECTORS = {"codex": codex_history, "chatgpt": chatgpt_history, "git": git_history}


def collect(kind, path, limit=2000, depth=4):
    if not 1 <= limit <= 20_000 or not 0 <= depth <= 12:
        raise ValueError("limit 须在 1–20000，depth 须在 0–12")
    root = source_path(path)
    records, notes = [], []
    if kind in COLLECTORS:
        COLLECTORS[kind](root, limit, records, notes)
    elif kind in {"files", "inventory"} and root.is_dir():
        (project_files if kind == "files" else inventory)(root, depth, limit, records, notes)
    else:
        raise ValueError("来源类型或路径不匹配")
    records.sort(key=lambda row: (row.get("updated", ""), row["external_id"], row["locator"]), reverse=True)
    return {"schema": 1, "kind": kind, "root": str(root), "records": records, "notes": list(dict.fromkeys(notes))}
