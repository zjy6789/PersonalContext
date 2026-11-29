"""Pilot-only incremental memory from Codex's completed turn."""

import datetime as dt
import json
import os
from pathlib import Path
import platform
import re
import sqlite3
import subprocess

from .collect import ID, asset, git_output, safe_label, source_path, timestamp
from .quality import review_event
from .store import Vault, digest, entity, normalize_event, one_line, packed


MARKER = "<!-- pctx-memory-v1 "
MAX_HOOK_BYTES = 128 * 1024
MAX_CANDIDATES = 4
CHECKPOINT = "memory-git-checkpoint"
GIT_ID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
REVIEW_KINDS = {"state", "decision", "experiment", "preference", "knowledge", "todo", "hypothesis", "gap"}
REJECTIONS = """CREATE TABLE IF NOT EXISTS memory_rejections(
    id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects(id), session TEXT NOT NULL,
    turn TEXT NOT NULL, reason TEXT NOT NULL, candidate TEXT NOT NULL, observed_at TEXT NOT NULL)"""


def pilot_vault(path):
    vault = Vault(path)
    production = Path.home() / "Documents" / "PersonalContextVault"
    production_db = production / ".state" / "index.sqlite3"
    if vault.root == production.resolve() or (
        vault.db_path.exists() and production_db.exists() and vault.db_path.samefile(production_db)
    ):
        raise ValueError("自动记忆试验需要独立 Vault")
    return vault


def extract_candidates(message):
    if not isinstance(message, str) or not message.strip():
        return []
    final_line = message.rstrip().split("\n")[-1]
    if not final_line.startswith(MARKER):
        return []
    if not final_line.endswith(" -->"):
        raise ValueError("记忆候选缺少结束标记")
    payload = json.loads(final_line[len(MARKER):-4])
    if (not isinstance(payload, dict) or set(payload) != {"schema", "candidates"}
            or type(payload["schema"]) is not int or payload["schema"] != 1
            or not isinstance(payload["candidates"], list) or len(payload["candidates"]) > MAX_CANDIDATES):
        raise ValueError("不支持的记忆候选格式")
    return payload["candidates"]


def find_project(db, device, cwd):
    host = Vault.device(db, device)
    if host["target"] or host["os"] != platform.system().lower():
        return None
    method, candidates = Vault.matches(db, device, str(cwd))
    return candidates[0] if method == "path" and len(candidates) == 1 else None


def hook_project(payload, path, device, project_root):
    session, turn = payload.get("session_id"), payload.get("turn_id")
    if not all(isinstance(key, str) and ID.fullmatch(key) and safe_label(key) for key in (session, turn)):
        raise ValueError("Hook 缺少受支持的会话或回合 ID")
    root = source_path(project_root)
    supplied_cwd = payload.get("cwd")
    if not isinstance(supplied_cwd, str) or not Path(supplied_cwd).is_absolute():
        raise ValueError("Hook 缺少绝对项目目录")
    cwd = source_path(supplied_cwd)
    if not cwd.is_relative_to(root):
        return None, root, cwd
    return pilot_vault(path), root, cwd


def new_event(project, session, sources):
    return {"project": project, "session_id": session,
            "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds"),
            "sensitivity": "local", "confirmation": "recovered", "sources": sources}


def existing_match(db, event):
    return db.execute(
        "SELECT id FROM events WHERE project=? AND kind=? AND slot IS ? AND summary=? "
        "AND sensitivity=? ORDER BY applied_at IS NULL,created_at,id LIMIT 1",
        (event["project"], event["kind"], event["slot"], event["summary"], event["sensitivity"]),
    ).fetchone()


def competing_event(db, event):
    if not event["slot"]:
        return None
    return db.execute(
        "SELECT id, summary, confirmation FROM events WHERE project=? AND kind=? AND slot=? AND summary<>? "
        "AND applied_at IS NOT NULL AND COALESCE((SELECT state FROM event_reviews WHERE event=events.id "
        "ORDER BY sequence DESC LIMIT 1),'current')<>'stale' ORDER BY timestamp DESC,applied_at DESC,id LIMIT 1",
        (event["project"], event["kind"], event["slot"], event["summary"]),
    ).fetchone()


def checkpoint(root, claim):
    if not isinstance(claim, str) or not GIT_ID.fullmatch(claim):
        raise ValueError("Git 检查点须使用完整提交哈希")
    top = git_output(root, "rev-parse", "--show-toplevel", timeout=1)
    if not top or Path(top).resolve() != root:
        return None
    current = git_output(root, "show", "-s", "--no-show-signature", "--format=%H%x09%cI%x09%P", claim, timeout=1)
    fields = current.split("\t") if current else []
    if len(fields) not in {2, 3} or fields[0] != claim or not timestamp(fields[1]):
        return None
    return asset("git", claim, root, updated=timestamp(fields[1]), parents=fields[2] if len(fields) == 3 else "")


def prepare(candidate, db, project):
    if not isinstance(candidate, dict):
        raise ValueError("记忆候选须为对象")
    kind = candidate.get("kind")
    if kind == "git_commit" and set(candidate) == {"kind", "commit"}:
        raise ValueError("模型 Git 声明不能作为会话归属证据")
    if kind == "conflict" and set(candidate) == {"kind", "slot", "summary"}:
        slot = entity(candidate["slot"])
        prior = db.execute("SELECT DISTINCT kind FROM events WHERE project=? AND slot=? AND applied_at IS NOT NULL",
                           (project, slot)).fetchall()
        if len(prior) != 1 or prior[0][0] not in {"state", "decision", "experiment", "preference"}:
            raise ValueError("冲突候选缺少唯一的已生效主题类型")
        candidate = candidate | {"kind": prior[0][0]}
        kind = candidate["kind"]
    if (not isinstance(kind, str) or kind not in REVIEW_KINDS
            or set(candidate) - {"kind", "slot", "summary"} or "summary" not in candidate
            or candidate.get("slot") == CHECKPOINT):
        raise ValueError("记忆候选字段不受支持")
    if kind in {"state", "decision", "experiment", "preference"}:
        entity(candidate.get("slot"))
    return candidate


def save_candidate(vault, db, candidate, record, event, device, root, share_verified, *, repository=None, attributed=False):
    mechanical = candidate["kind"] == "git_commit"
    if mechanical and record is None:
        return {"status": "not_verified"}
    if mechanical:
        commit = record["external_id"]
        source = "pc:" + digest("git", commit)
        repo_source = "review: Git repository " + repository
        sources = [source, repo_source, *event["sources"]]
        event = event | {"kind": "state", "slot": CHECKPOINT, "summary": f"已核验项目 Git 检查点 {commit}",
                         "sensitivity": "share" if share_verified and attributed else "project", "sources": sources}
    else:
        confirmation = {"hypothesis": "hypothesis", "gap": "missing"}.get(candidate["kind"], "recovered")
        event = event | candidate | {"confirmation": confirmation}

    normalized = normalize_event(event, device)
    if mechanical:
        duplicate = db.execute("SELECT id FROM events WHERE project=? AND slot=? AND summary=? AND EXISTS "
                               "(SELECT 1 FROM json_each(events.sources) WHERE value=?) LIMIT 1",
                               (event["project"], CHECKPOINT, event["summary"], repo_source)).fetchone()
    else:
        duplicate = existing_match(db, normalized)
    if duplicate:
        return {"status": "duplicate", "event_id": duplicate["id"]}
    conflict = competing_event(db, normalized)
    if mechanical and conflict and conflict["confirmation"] == "verified":
        match = re.fullmatch(r"已核验项目 Git 检查点 ([0-9a-f]{40}|[0-9a-f]{64})", conflict["summary"])
        if match and git_output(root, "merge-base", "--is-ancestor", match[1], commit, timeout=1) is not None:
            conflict = None
    if mechanical:
        vault.ingest({"schema": 1, "kind": "git", "root": str(root), "records": [record]}, device,
                     event["project"], session=db)
        if not conflict and attributed:
            event["confirmation"] = "verified"

    event_id = vault.save_events([event], device, session=db)["event_ids"][0]
    if mechanical and not conflict and attributed:
        review_event(vault, event_id, "code_verified", "current", "程序核验同一回合工具提交及登记仓库",
                     [source], session=db)
        vault.apply_event(event_id, session=db)
        return {"status": "applied", "event_id": event_id}
    basis = "code_verified" if mechanical else "ai_unverified"
    note = "提交已核验，归属或分支需复核" if mechanical else "当前回合候选，待人工核对"
    review_event(vault, event_id, basis, "conflict" if conflict else "pending", note, [source] if mechanical else (),
                 related=conflict["id"] if conflict else None, session=db)
    return {"status": "conflict" if conflict else "pending", "event_id": event_id}


def rejected_fields(candidate):
    safe = {}
    if isinstance(candidate, dict):
        try:
            safe["kind"] = entity(candidate.get("kind"))
            if candidate.get("slot") is not None:
                safe["slot"] = entity(candidate["slot"])
            if set(candidate) <= {"kind", "slot", "summary"}:
                safe["summary"] = one_line(candidate.get("summary"), 1600)
        except ValueError:
            pass
    return safe


def reject_candidate(db, event, turn, index, candidate, reason):
    db.execute(REJECTIONS)
    key = "reject-" + digest(event["project"], event["session_id"], turn, index)
    db.execute("INSERT OR IGNORE INTO memory_rejections VALUES (?,?,?,?,?,?,?)",
               (key, event["project"], event["session_id"], turn, reason, packed(rejected_fields(candidate)), event["timestamp"]))
    return {"status": "rejected", "rejection_id": key, "reason": reason}


def list_rejections(path):
    return read_rejections(pilot_vault(path))


def read_rejections(vault, project=None):
    with vault.connect() as db:
        if project:
            vault.project(db, project)
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_rejections'").fetchone():
            return []
        return [dict(row) | {"candidate": json.loads(row["candidate"])} for row in db.execute(
            "SELECT * FROM memory_rejections WHERE (? IS NULL OR project=?) ORDER BY observed_at DESC,id LIMIT 100",
            (project, project))]


def maintain(payload, path, device, project_root):
    if not isinstance(payload, dict) or payload.get("hook_event_name") != "Stop":
        return {"status": "skipped", "reason": "not_stop"}
    if payload.get("stop_hook_active") is not False:
        return {"status": "skipped", "reason": "continued_or_unknown"}
    malformed = False
    try:
        candidates = extract_candidates(payload.get("last_assistant_message"))
    except (ValueError, RecursionError):
        candidates, malformed = [], True
    if not candidates and not malformed:
        return {"status": "skipped", "reason": "no_candidates"}
    vault, root, cwd = hook_project(payload, path, device, project_root)
    if vault is None:
        return {"status": "skipped", "reason": "outside_pilot_project"}
    session, turn = payload["session_id"], payload["turn_id"]
    with vault.connect(write=True, timeout=0.25) as db:
        project = find_project(db, device, root)
        if not project or find_project(db, device, cwd) != project:
            return {"status": "skipped", "reason": "no_verified_project"}
        results = process_candidates(vault, db, project, session, turn, device, root, candidates, malformed)
    return {"status": "processed", "project_id": project, "events": results}


def process_candidates(vault, db, project, session, turn, device, root, candidates, malformed, *, source="Stop",
                       captured=None, origins=None):
    event = new_event(project, session, origins if origins is not None else [f"review: Codex {source} turn {turn}"])
    if captured:
        event["timestamp"] = captured
    if malformed:
        return [reject_candidate(db, event, turn, -1, None, "invalid_envelope")]
    results = []
    for index, candidate in enumerate(candidates):
        try:
            prepared = prepare(candidate, db, project)
            confirmation = {"hypothesis": "hypothesis", "gap": "missing"}.get(prepared["kind"], "recovered")
            normalize_event(event | prepared | {"confirmation": confirmation}, device)
        except (ValueError, TypeError):
            results.append(reject_candidate(db, event, turn, index, candidate, "invalid_candidate"))
            continue
        results.append(save_candidate(vault, db, prepared, None, event, device, root, False))
    return results


def run_stop(stream, path, device, project_root, *, share_verified=False, git=False):
    try:
        raw = stream.read(MAX_HOOK_BYTES + 1)
        if len(raw) > MAX_HOOK_BYTES:
            raise ValueError("Stop 输入超出上限")
        if git:
            from .memory_git import git_hook
            result = git_hook(json.loads(raw), path, device, project_root, share_verified=share_verified)
        else:
            result = maintain(json.loads(raw), path, device, project_root)
    except (OSError, ValueError, TypeError, RuntimeError, sqlite3.Error, subprocess.SubprocessError):
        result = {"status": "unavailable", "reason": "candidate_or_vault_unavailable"}
    # Stop stdout must remain neutral. Diagnostics contain no model text or local source paths.
    return result
