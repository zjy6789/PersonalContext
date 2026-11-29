"""Read-only, scoped summaries for agent startup and topic lookups."""

from collections import defaultdict
import json
from pathlib import Path
import platform
import re
import sqlite3
import subprocess
import unicodedata

from . import features
from .collect import git_identity, source_path
from .context_access import VerifiedSession, allow_project_read, include_reviewed_publications
from .onboarding import MAX_MAINTENANCE_VAULTS, UNAVAILABLE, WORK, advice
from .store import Vault, digest, entity, packed


DEFAULT_BUDGET = 2400
MIN_BUDGET = 360
MAX_BUDGET = 16000
STARTUP_KINDS = ("state", "background", "preference", "goal", "decision", "experiment", "todo", "knowledge")
CONFIRMED = {"user_confirmed", "verified"}


def identify(db, cwd, project, device):
    if project:
        found = db.execute("SELECT 1 FROM projects WHERE id=?", (project,)).fetchone()
        return ("matched", "explicit", project, []) if found else ("global", "unknown_project", None, [])
    hosts = db.execute("SELECT id FROM devices WHERE target IS NULL AND os=? AND (? IS NULL OR id=?) "
                       "ORDER BY id", (platform.system().lower(), device, device)).fetchall()
    if len(hosts) != 1:
        return "global", "device_not_unique", None, []
    try:
        path = source_path(cwd)
        if not path.is_dir():
            return "global", "unverified_directory", None, []
    except (OSError, ValueError, RuntimeError):
        return "global", "unverified_directory", None, []
    method, candidates = Vault.matches(db, hosts[0][0], str(path))
    if method == "path" and len(candidates) == 1:
        return "matched", method, candidates[0], []
    if method != "path":
        try:
            identity = git_identity(path)
        except (OSError, subprocess.SubprocessError, UnicodeError):
            identity = ""
        if identity:
            method, candidates = Vault.matches(db, hosts[0][0], str(path), identity)
            if method == "git" and len(candidates) == 1:
                return "matched", method, candidates[0], []
    if candidates:
        return "ambiguous", method, None, sorted(candidates)
    return "global", "unregistered", None, []


def normalized(value):
    return unicodedata.normalize("NFKC", value).casefold()


def visible_rows(db, project, share_only=True, *, scoped=False, event_id=None):
    published = include_reviewed_publications(db) if scoped else ""
    where = f"""
        WHERE e.applied_at IS NOT NULL
          AND ((e.project IS NULL AND e.kind IN ('background','preference') AND e.sensitivity='share')
               OR (e.project=? AND (e.sensitivity IN ('share','project'){published})))
    """
    if share_only:
        where += " AND e.sensitivity='share'"
    params = [project]
    if event_id is not None:
        where += " AND e.id=?"
        params.append(event_id)
    where += features.exclude_retired_memory(db)
    if features.enabled(db):
        columns = """r.basis, r.state, r.sources AS review_sources, r.reviewed_at,
                     x.event IS NOT NULL AS exchanged, x.original_quality"""
        joins = """
            LEFT JOIN event_reviews r ON r.sequence=(
                SELECT sequence FROM event_reviews WHERE event=e.id ORDER BY sequence DESC LIMIT 1)
            LEFT JOIN exchange_events x ON x.event=e.id
        """
    else:
        columns = ("NULL AS basis,NULL AS state,NULL AS review_sources,NULL AS reviewed_at,"
                   "0 AS exchanged,NULL AS original_quality")
        joins = ""
    if scoped:
        where += " AND (e.sensitivity='share' OR e.confirmation NOT IN ('hypothesis','missing'))"
        if joins:
            where += (" AND (e.sensitivity='share' OR (COALESCE(r.state,'current')='current' "
                      "AND (x.event IS NULL OR (r.state='current' AND r.basis NOT IN ('legacy','ai_unverified')))))")
    return db.execute(
        "SELECT e.id,e.project,e.kind,e.slot,e.summary,e.confirmation,e.sources,e.timestamp,e.applied_at," +
        columns + ", " + features.synced_event_sql(db) + " AS synced FROM events e " + joins + where +
        " ORDER BY e.timestamp DESC, e.applied_at DESC, e.id", params
    )


def event_item(row):
    synced = row["synced"] and row["state"] is None
    pending_claim = row["exchanged"] and not synced and (row["state"] != "current" or row["basis"] in {"legacy", "ai_unverified"})
    state = row["state"] or ("pending" if pending_claim or row["confirmation"] in {"hypothesis", "missing"} else "active")
    confirmation = "exchange_claim" if pending_claim else row["confirmation"]
    refs = json.loads(row["sources"])
    if row["review_sources"]:
        refs += json.loads(row["review_sources"])
    elif row["original_quality"]:
        refs += json.loads(row["original_quality"]).get("source_ids", [])
    refs = list(dict.fromkeys(s if s.startswith("pc:") else s.split(":", 1)[0] for s in refs))
    return {"id": row["id"], "project_id": row["project"], "kind": row["kind"], "summary": row["summary"],
            "confirmation": confirmation, "basis": "peer_reviewed" if synced else row["basis"], "state": state, "sources": refs,
            "updated_at": row["reviewed_at"] or row["applied_at"]}


def startup_items(rows):
    grouped = defaultdict(list)
    slots = {}
    for row in rows:
        if row["kind"] not in STARTUP_KINDS or row["confirmation"] in {"hypothesis", "missing"}:
            continue
        item = event_item(row)
        if item["state"] not in {"active", "current"} or item["confirmation"] == "exchange_claim":
            continue
        if row["slot"]:
            key = row["kind"], row["slot"], row["project"]
            previous = slots.get(key)
            if previous is None or (previous[0]["confirmation"] not in CONFIRMED and
                                    row["confirmation"] in CONFIRMED):
                slots[key] = row, item
        else:
            grouped[row["kind"]].append((row, item))
    for row, item in slots.values():
        grouped[row["kind"]].append((row, item))
    for values in grouped.values():
        values.sort(key=lambda entry: (entry[0]["timestamp"], entry[0]["applied_at"], entry[0]["id"]), reverse=True)
    for index in range(2):
        for kind in STARTUP_KINDS:
            if index < len(grouped[kind]):
                yield grouped[kind][index][1]


def search_items(rows, query):
    phrase = normalized(query)
    terms = tuple(dict.fromkeys(phrase.split()))
    matches = []
    for row in rows:
        text = normalized(f"{row['summary']} {row['kind']} {row['slot'] or ''}")
        hits = sum(term in text for term in terms)
        if hits != len(terms):
            continue
        item = event_item(row)
        usable = item["state"] in {"active", "current"} and item["confirmation"] != "exchange_claim"
        matches.append((phrase in text, usable, item["confirmation"] in CONFIRMED, row["timestamp"],
                        row["applied_at"], row["id"], item))
    matches.sort(reverse=True)
    return (entry[-1] for entry in matches[:12])


def budget_response(status, method, project, candidates, items, budget, known, *, onboarding=None):
    result = {"status": status, "method": method, "project_id": project, "candidates": [],
              "items": [], "truncated": False, "unchanged": False, "context_id": "0" * 64}
    if onboarding is not None:
        result["onboarding"] = onboarding
    if len(candidates) > 6:
        result["truncated"] = True
    for key, entries in (("candidates", candidates[:6]), ("items", items)):
        for entry in entries:
            result[key].append(entry)
            if len(packed(result)) + 1 > budget:
                result[key].pop()
                result["truncated"] = True
    result["context_id"] = digest({key: val for key, val in result.items() if key not in {"context_id", "unchanged"}})
    if known == result["context_id"]:
        result["unchanged"] = True
        result["items"] = []
    return result


def agent_context(vault_path, cwd, *, project=None, device=None, query=None, budget=DEFAULT_BUDGET,
                  known=None, audience="share", verified_session=None, event_id=None, work=None, maintenance_vaults=()):
    if not MIN_BUDGET <= budget <= MAX_BUDGET:
        raise ValueError(f"输出字符数须在 {MIN_BUDGET}–{MAX_BUDGET}")
    if known is not None and not re.fullmatch(r"[0-9a-f]{64}", known):
        raise ValueError("known-context 须为此前返回的完整 context_id")
    if event_id is not None and not re.fullmatch(r"evt-[0-9a-f]{64}", event_id):
        raise ValueError("限定交付须使用完整事件 ID")
    if project:
        entity(project)
    if device:
        entity(device)
    if query is not None:
        query = " ".join(query.split())
        if not query or len(query) > 180:
            raise ValueError("主题须为 1–180 个字符")
    if audience not in {"share", "project"}:
        raise ValueError("Agent 读取仅支持 share 和 project")
    if work is not None and (work not in WORK or query is not None):
        raise ValueError("项目接入建议只用于 context resolve")
    if maintenance_vaults and (work is None or len(maintenance_vaults) > MAX_MAINTENANCE_VAULTS
                               or any(not Path(path).is_absolute() for path in maintenance_vaults)):
        raise ValueError("维护状态查询须显式指定至多八个本机 Vault 绝对路径")
    if verified_session is not None:
        if not isinstance(verified_session, VerifiedSession) or project is not None or audience != "share":
            raise ValueError("自动读取须使用适配器验证的会话目录及默认发布范围")
        cwd, device = verified_session.cwd, verified_session.device
        entity(device)
    try:
        vault = Vault(vault_path)
        with vault.connect() as db:
            db.execute("BEGIN")
            resolved = identify(db, cwd, project, device)
            status, method, matched, candidates = resolved
            onboarding = advice(vault, db, cwd, resolved, work, maintenance_vaults) if work else None
            scoped = method == "path" and allow_project_read(db, vault, verified_session, matched, event_id)
            rows = visible_rows(db, matched, share_only=audience == "share" and not scoped, scoped=scoped,
                                event_id=event_id)
            items = search_items(rows, query) if query is not None else startup_items(rows)
            return budget_response(status, method, matched, candidates, items, budget, known, onboarding=onboarding)
    except (OSError, sqlite3.Error, RuntimeError, ValueError):
        return budget_response("unavailable", "vault_unavailable", None, [], [], budget, known,
                               onboarding=UNAVAILABLE if work else None)
