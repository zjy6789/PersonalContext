"""Bounded owner-only journal for Codex memory maintenance."""

from contextlib import contextmanager
import json
import os
import sqlite3
import stat

from .paths import plain_path
from .store import digest, now, packed


JOURNAL = ".state/memory-runtime.sqlite3"
INBOX_LIMIT = 128
AUDIT_LIMIT = 100
DRAIN_LIMIT = 8
HOOK_TIMEOUT = 0.12


@contextmanager
def runtime(vault, *, write=False):
    path = plain_path(vault.root, JOURNAL)
    for suffix in ("-journal", "-wal", "-shm"):
        plain_path(vault.root, JOURNAL + suffix)
    if write and not path.exists():
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
    if not path.exists():
        yield None
        return
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or (
        os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077)
    ):
        raise ValueError("记忆运行日志需要独立的用户私有文件")
    mode = "?mode=rw" if write else "?mode=ro"
    db = sqlite3.connect(path.as_uri() + mode, uri=True, timeout=HOOK_TIMEOUT)
    db.row_factory = sqlite3.Row
    try:
        with db:
            if write:
                db.execute("PRAGMA secure_delete=ON")
                db.execute("BEGIN IMMEDIATE")
                db.execute("""CREATE TABLE IF NOT EXISTS inbox(
                    id TEXT PRIMARY KEY, project TEXT NOT NULL, revision INTEGER NOT NULL,
                    session TEXT NOT NULL, turn TEXT NOT NULL, source TEXT NOT NULL,
                    candidates TEXT NOT NULL, malformed INTEGER NOT NULL, captured TEXT NOT NULL)""")
                db.execute("CREATE INDEX IF NOT EXISTS inbox_session ON inbox(project,revision,session,captured,id)")
                db.execute("""CREATE TABLE IF NOT EXISTS audit(
                    seq INTEGER PRIMARY KEY, project TEXT NOT NULL, session TEXT, turn TEXT, phase TEXT NOT NULL,
                    status TEXT NOT NULL, reason TEXT, elapsed_ms REAL NOT NULL, captured TEXT NOT NULL)""")
                db.execute("CREATE INDEX IF NOT EXISTS audit_project ON audit(project,seq DESC)")
            yield db
    finally:
        db.close()


def enqueue(vault, project, revision, session, turn, source, candidates, malformed):
    value = packed(candidates)
    key = digest(project, revision, session, turn, value, malformed)
    with runtime(vault, write=True) as db:
        if db.execute("SELECT 1 FROM inbox WHERE id=?", (key,)).fetchone():
            return "already_queued"
        count = db.execute("SELECT COUNT(*) FROM inbox WHERE project=?", (project,)).fetchone()[0]
        if count >= INBOX_LIMIT:
            return "inbox_full"
        db.execute("INSERT INTO inbox VALUES (?,?,?,?,?,?,?,?,?)",
                   (key, project, revision, session, turn, source, value, int(malformed), now()))
    return "queued"


def inbox(vault, project, revision, session=None):
    with runtime(vault) as db:
        if db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE name='inbox'").fetchone():
            return []
        condition = "" if session is None else " AND session=?"
        params = (project, revision) if session is None else (project, revision, session)
        return [dict(row) | {"candidates": json.loads(row["candidates"])} for row in db.execute(
            "SELECT * FROM inbox WHERE project=? AND revision=?" + condition + " ORDER BY captured,id LIMIT ?",
            (*params, DRAIN_LIMIT))]


def acknowledge(vault, keys):
    with runtime(vault, write=True) as db:
        db.executemany("DELETE FROM inbox WHERE id=?", [(key,) for key in keys])


def discard_retired(vault, project, revision, *, dry):
    with runtime(vault) as db:
        if db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE name='inbox'").fetchone():
            return 0
        if dry:
            return db.execute("SELECT COUNT(*) FROM inbox WHERE project=? AND revision<?", (project, revision)).fetchone()[0]
    with runtime(vault, write=True) as db:
        return db.execute("DELETE FROM inbox WHERE project=? AND revision<?", (project, revision)).rowcount


def audit(vault, project, session, turn, phase, result, milliseconds):
    with runtime(vault, write=True) as db:
        db.execute("INSERT INTO audit(project,session,turn,phase,status,reason,elapsed_ms,captured) VALUES (?,?,?,?,?,?,?,?)",
                   (project, session, turn, phase, result["status"], result.get("reason"), round(milliseconds, 2), now()))
        db.execute("DELETE FROM audit WHERE project=? AND seq IN "
                   "(SELECT seq FROM audit WHERE project=? ORDER BY seq DESC LIMIT -1 OFFSET ?)",
                   (project, project, AUDIT_LIMIT))


def telemetry(vault, project, revision, limit):
    with runtime(vault) as db:
        if db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE name='audit'").fetchone():
            return {"queued": 0, "retired_queued": 0, "recent": []}
        counts = tuple(db.execute("SELECT COUNT(*),COUNT(CASE WHEN revision=? THEN 1 END) FROM inbox WHERE project=?",
                                  (revision, project)).fetchone())
        rows = [dict(row) for row in db.execute("SELECT * FROM audit WHERE project=? ORDER BY seq DESC LIMIT ?",
                                              (project, limit))]
        return {"queued": counts[1], "retired_queued": counts[0] - counts[1], "recent": rows}
