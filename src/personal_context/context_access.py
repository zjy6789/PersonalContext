"""Project-scope read grants for a client adapter that can verify its session."""

from dataclasses import dataclass
from pathlib import Path
import platform
import re
from uuid import UUID

from .collect import source_path
from .store import Vault, digest, entity


TABLE = """CREATE TABLE IF NOT EXISTS context_access(
    project TEXT NOT NULL REFERENCES projects(id), device TEXT NOT NULL REFERENCES devices(id),
    project_root TEXT NOT NULL, client TEXT NOT NULL, workspace TEXT NOT NULL, vault_root TEXT NOT NULL,
    PRIMARY KEY(project,device,project_root,client,workspace))"""
PUBLICATIONS = """CREATE TABLE IF NOT EXISTS memory_context_publications(
    review TEXT PRIMARY KEY REFERENCES event_reviews(id), published_at TEXT NOT NULL)"""
EVENT_GRANTS = """CREATE TABLE IF NOT EXISTS context_event_access(
    project TEXT NOT NULL REFERENCES projects(id), device TEXT NOT NULL REFERENCES devices(id),
    project_root TEXT NOT NULL, client TEXT NOT NULL, workspace TEXT NOT NULL, vault_root TEXT NOT NULL,
    event TEXT NOT NULL REFERENCES events(id), expires_at TEXT NOT NULL,
    PRIMARY KEY(project,device,project_root,client,workspace,event))"""


def include_reviewed_publications(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_context_publications'").fetchone():
        return ""
    return (" OR (e.sensitivity='local' AND EXISTS (SELECT 1 FROM memory_context_publications p "
            "JOIN memory_managed m ON m.event=e.id WHERE p.review=r.id AND m.origin='semantic' "
            "AND m.disposition='approved' AND r.state='current'))")


@dataclass(frozen=True)
class VerifiedSession:
    """Session directory and receiver identity verified by the calling adapter.

    Construct only from authoritative metadata for the connection that will
    receive the result. This is not a credential or a public input format.
    """
    cwd: Path
    device: str
    client: str
    workspace: str


def workspace_id(value):
    try:
        identity = UUID(value)
    except (TypeError, ValueError, AttributeError) as exc:
        raise ValueError("需要明确的工作区 UUID") from exc
    if not identity.int or str(identity) != value:
        raise ValueError("工作区 UUID 必须是非零的规范格式")
    return value


def table_exists(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def get_grant(db, table, fields):
    if table_exists(db, table):
        match = "project=? AND device=? AND project_root=? AND client=? AND workspace=?"
        if table == "context_event_access":
            return db.execute("SELECT vault_root,expires_at,julianday(expires_at)>julianday('now') AS active "
                              "FROM context_event_access WHERE " + match + " AND event=?", fields).fetchone()
        return db.execute("SELECT vault_root,1 AS active FROM context_access WHERE " + match, fields).fetchone()
    return None


def allow_project_read(db, vault, session, project, event_id=None):
    if not isinstance(session, VerifiedSession):
        return False
    # Project discovery must independently have matched the session directory.
    try:
        if not Path(session.cwd).is_absolute():
            return False
        path = source_path(session.cwd)
        entity(session.client)
        workspace_id(session.workspace)
    except (OSError, ValueError, TypeError):
        return False
    locations = db.execute("SELECT path FROM locations WHERE device=? AND project=?", (session.device, project))
    roots = [Path(row["path"]) for row in locations if path.is_relative_to(Path(row["path"]))]
    if not roots:
        return False
    root = max(roots, key=lambda value: len(value.parts))
    fields = (project, session.device, str(root), session.client, session.workspace)
    grant = get_grant(db, "context_access", fields)
    if grant is not None and grant["vault_root"] == str(vault.root):
        return True
    if event_id is not None:
        grant = get_grant(db, "context_event_access", (*fields, event_id))
        return bool(grant is not None and grant["active"] and grant["vault_root"] == str(vault.root))
    return False


def access_policy(vault, project, device, project_root, client, workspace, *, revoke=False, dry=True, expect=None,
                  event_id=None):
    entity(client)
    workspace_id(workspace)
    if event_id is not None and not re.fullmatch(r"evt-[0-9a-f]{64}", event_id):
        raise ValueError("项目单条读取授权须使用完整事件 ID")
    # Revocation must still work after a project directory disappears.
    root = Path(project_root).expanduser()
    if not root.is_absolute() or ".." in root.parts:
        raise ValueError("需要绝对项目根目录")
    if not revoke:
        root = source_path(root)
        if not root.is_dir():
            raise ValueError("项目根目录不可用")
    with vault.connect(write=not dry) as db:
        vault.project(db, project)
        host = Vault.device(db, device)
        if not revoke:
            location = db.execute("SELECT project FROM locations WHERE device=? AND path=?", (device, str(root))).fetchone()
            if location is None or location["project"] != project or host["target"] or host["os"] != platform.system().lower():
                raise ValueError("读取授权须绑定该项目已登记的本机目录")
        fields = (project, device, str(root), client, workspace)
        table = "context_access"
        if event_id is not None:
            if not revoke and not db.execute("SELECT 1 FROM events WHERE id=? AND project=?", (event_id, project)).fetchone():
                raise ValueError("单条读取授权需要本项目中的事件")
            fields = (*fields, event_id)
            table = "context_event_access"
        current = get_grant(db, table, fields)
        enabled = current is not None and current["active"] and current["vault_root"] == str(vault.root)
        requested = "revoke" if revoke else "grant"
        token = digest("context-access-v1", str(vault.root), fields, requested, dict(current) if current else None)
        changed = current is not None if revoke else not enabled
        if not dry and changed:
            if revoke:
                where = "project=? AND device=? AND project_root=? AND client=? AND workspace=?"
                db.execute(f"DELETE FROM {table} WHERE " + where + (" AND event=?" if event_id else ""), fields)
            else:
                if expect != token:
                    raise ValueError("请核对读取授权预览并传入 --expect")
                if event_id is None:
                    db.execute(TABLE)
                    db.execute("INSERT INTO context_access VALUES (?,?,?,?,?,?) ON CONFLICT "
                               "(project,device,project_root,client,workspace) DO UPDATE SET vault_root=excluded.vault_root",
                               (*fields, str(vault.root)))
                else:
                    db.execute(EVENT_GRANTS)
                    db.execute("INSERT INTO context_event_access VALUES (?,?,?,?,?,?,?,datetime('now','+5 minutes')) "
                               "ON CONFLICT(project,device,project_root,client,workspace,event) DO UPDATE SET "
                               "vault_root=excluded.vault_root,expires_at=excluded.expires_at",
                               (*fields[:5], str(vault.root), event_id))
    result = {"project": project, "device": device, "project_root": str(root), "client": client, "workspace": workspace,
              "action": requested, "previously_authorized": bool(enabled), "changed": changed, "expect": token, "dry_run": dry}
    if event_id is not None:
        result["event"] = event_id
    return result
