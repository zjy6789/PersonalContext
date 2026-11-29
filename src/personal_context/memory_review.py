"""Operator review of automatically captured memory."""

import json

from .context_access import PUBLICATIONS
from .memory import competing_event
from .memory_lifecycle import exists
from .quality import review_event
from .store import now, one_line


APPROVAL_BASES = ("primary_data", "code_verified", "experiment_verified")
DISPOSITIONS = ("pending", "approved", "rejected", "withdrawn")
PENDING_REVIEWS = """FROM memory_managed m JOIN events e ON e.id=m.event JOIN event_reviews r ON
    r.sequence=(SELECT sequence FROM event_reviews WHERE event=e.id ORDER BY sequence DESC LIMIT 1)
    WHERE e.project=? AND m.disposition='pending' AND e.applied_at IS NULL"""


def candidates(vault, project, disposition, limit):
    if not 1 <= limit <= 100:
        raise ValueError("需要 1 至 100 条候选")
    with vault.connect() as db:
        vault.project(db, project)
        if not exists(db, "memory_managed"):
            return []
        return [dict(row) | {"sources": json.loads(row["sources"]),
                             "review_sources": json.loads(row["review_sources"])} for row in db.execute(
            "SELECT e.*,m.origin,m.disposition,r.basis,r.state,r.related,r.note,r.sources AS review_sources "
            "FROM events e JOIN memory_managed m ON m.event=e.id JOIN event_reviews r ON "
            "r.sequence=(SELECT MAX(sequence) FROM event_reviews WHERE event=e.id) "
            "WHERE e.project=? AND (?='all' OR m.disposition=?) ORDER BY e.timestamp DESC,e.id LIMIT ?",
            (project, disposition, disposition, limit))]


def review_brief(vault, project, limit):
    if not 1 <= limit <= 30:
        raise ValueError("集中审核摘要须显示 1 至 30 条记录")
    counts, items = {}, []
    with vault.connect() as db:
        db.execute("BEGIN")
        vault.project(db, project)
        if exists(db, "memory_managed"):
            bucket = "CASE WHEN r.state='conflict' THEN 'conflicts' WHEN m.origin='git' THEN 'git' " \
                     "WHEN e.kind IN ('decision','experiment','preference') THEN 'decisions_and_evidence' " \
                     "WHEN e.kind IN ('hypothesis','gap') THEN 'unverified' ELSE 'progress' END"
            counts = dict(db.execute(f"SELECT {bucket} AS category,COUNT(*) {PENDING_REVIEWS} GROUP BY category",
                                     (project,)))
            rows = db.execute(f"SELECT {bucket} AS category,e.id,e.kind,e.slot,e.summary,e.timestamp,e.sources,"
                              "r.basis,r.state,r.related " + PENDING_REVIEWS +
                              " ORDER BY CASE category WHEN 'conflicts' THEN 0 WHEN 'decisions_and_evidence' THEN 1 "
                              "WHEN 'git' THEN 2 WHEN 'progress' THEN 3 ELSE 4 END,e.timestamp DESC,e.id LIMIT ?",
                              (project, limit))
            items = [dict(row) | {"sources": json.loads(row["sources"])} for row in rows]
    total = sum(counts.values())
    return {"project": project, "pending_total": total, "by_category": counts, "items": items,
            "remaining": total - len(items)}


def apply_reviews(vault, project, event_ids, action, note, basis=None, sources=(), resolve_conflict=False, *,
                  dry=False, project_context=False):
    if not 1 <= len(event_ids) <= 30 or len(set(event_ids)) != len(event_ids):
        raise ValueError("单次复核需要 1 至 30 个不重复的事件 ID")
    note = one_line(note, 580)
    if action == "approve" and (basis not in APPROVAL_BASES or not sources):
        raise ValueError("采纳须提供证据依据和至少一个项目来源")
    if action != "approve" and (basis or sources or resolve_conflict or project_context):
        raise ValueError("证据、冲突采纳和项目上下文选项仅适用于 approve")
    target = {"approve": "approved", "reject": "rejected", "withdraw": "withdrawn"}[action]
    allowed = "approved" if action == "withdraw" else "pending"
    changed = []
    agreed = []
    publications = []
    # A dry run exercises the same writes under a rolled back transaction.
    with vault.connect(write=True) as db:
        vault.project(db, project)
        if not exists(db, "memory_managed"):
            raise ValueError("没有自动维护候选")
        for ref in sources:
            if not db.execute("SELECT 1 FROM asset_projects WHERE project=? AND asset=?", (project, ref)).fetchone():
                raise ValueError("审核来源不属于当前项目")
        for identifier in event_ids:
            row = db.execute("SELECT e.*,m.disposition,m.origin,r.id AS review_id,r.basis,r.state,r.related,"
                             "r.sources AS review_sources "
                             "FROM memory_managed m JOIN events e ON e.id=m.event "
                             "JOIN event_reviews r ON r.sequence=(SELECT MAX(sequence) FROM event_reviews "
                             "WHERE event=e.id) WHERE e.project=? AND e.id=?", (project, identifier)).fetchone()
            if not row:
                raise ValueError("给定 ID 不属于该项目的自动维护候选")
            if project_context and (row["origin"], row["sensitivity"]) != ("semantic", "local"):
                raise ValueError("此选项只适用于本地语义候选")
            if row["disposition"] == target:
                if project_context:
                    if ((row["state"], row["basis"]) != ("current", basis)
                            or json.loads(row["review_sources"]) != sorted(set(sources)) or not row["applied_at"]):
                        raise ValueError("项目上下文须匹配当前已生效审核及其来源")
                    publications.append(row["review_id"])
                agreed.append(identifier)
                continue
            if row["disposition"] != allowed:
                raise ValueError("候选当前状态与操作不兼容")
            if action == "approve":
                conflict = competing_event(db, row)
                if conflict and conflict["id"] != identifier:
                    if not resolve_conflict or len(event_ids) != 1 or row["related"] != conflict["id"]:
                        raise ValueError("采纳冲突候选需逐条核对当前关联并显式确认")
                    incumbent = db.execute("SELECT basis,sources FROM event_reviews WHERE event=? "
                                           "ORDER BY sequence DESC LIMIT 1", (conflict["id"],)).fetchone()
                    review_event(vault, conflict["id"], incumbent["basis"] if incumbent else "legacy", "stale",
                                 "人工确认替代：" + note, json.loads(incumbent["sources"]) if incumbent else (),
                                 related=identifier, session=db)
                review = review_event(vault, identifier, basis, "current", note, sources,
                                      related=row["related"], session=db)
                vault.apply_event(identifier, session=db)
                if project_context:
                    publications.append(review["review"])
            else:
                review_event(vault, identifier, row["basis"], "stale", note, json.loads(row["review_sources"]),
                             related=row["related"], session=db)
            db.execute("UPDATE memory_managed SET disposition=? WHERE event=?", (target, identifier))
            changed.append(identifier)
        if publications:
            db.execute(PUBLICATIONS)
            db.executemany("INSERT OR IGNORE INTO memory_context_publications VALUES (?,?)",
                           [(review_id, now()) for review_id in publications])
        if dry:
            db.rollback()
    result = {"disposition": target, "changed": changed, "already": agreed, "dry_run": dry}
    if project_context:
        result["project_context_reviews"] = publications
    return result
