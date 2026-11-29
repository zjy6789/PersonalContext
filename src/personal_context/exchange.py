"""Portable JSON projection of reviewed knowledge and its source graph."""

from contextlib import nullcontext
import json
import os
import re
from pathlib import Path

from . import features
from .collect import timestamp
from .context import AUDIENCES
from .paths import outside_git, publish_text
from .quality import BASIS, STATES, exchange_claims, latest_reviews
from .store import COLLECTION_KINDS, REF, digest, entity, normalize_event, now, one_line, packed


FORMAT = "personalcontext.exchange"
VERSION = 1


PROJECT_FIELDS = ("id", "title", "category", "status")
EVENT_FIELD_ORDER = ("id", "project_id", "timestamp", "kind", "slot", "summary", "sources",
                     "confirmation", "sensitivity", "applied_at")
EVENT_FIELDS = set(EVENT_FIELD_ORDER)
ASSET_KINDS = set(COLLECTION_KINDS.values())


def event_data(row, quality=None):
    item = {key: row["project"] if key == "project_id" else [] if key == "sources" else row[key]
            for key in EVENT_FIELD_ORDER}
    seen_refs = set()
    for reference in json.loads(row["sources"]):
        if reference.startswith("pc:"):
            item["sources"].append({"type": "asset", "id": reference})
        else:
            ref_type = reference.split(":", 1)[0]
            if ref_type not in seen_refs:
                item["sources"].append({"type": ref_type})
                seen_refs.add(ref_type)
    if quality is not None:
        item["quality"] = quality
    return item


def quality_map(db):
    result = exchange_claims(db)
    for key, review in latest_reviews(db).items():
        quality = {field: review[field] for field in ("basis", "state")}
        if refs := json.loads(review["sources"]):
            quality["source_ids"] = refs
        result[key] = quality
    return result


def exchange_data(vault, project_id=None, audience="share", *, project_only=False, global_only=False,
                  originated=False, session=None):
    if project_only and (not project_id or audience not in {"share", "project"}):
        raise ValueError("单项目交接需要项目 ID，范围仅支持 share 或 project")
    if global_only and (project_id is not None or project_only or audience != "share"):
        raise ValueError("全局交接仅支持 share")
    visibility = AUDIENCES[audience]
    placeholders = ",".join("?" for _ in visibility)
    with (vault.connect() if session is None else nullcontext(session)) as db:
        if session is None:
            db.execute("BEGIN")
        if project_id is not None:
            vault.project(db, project_id)
            projects = db.execute("SELECT id,title,category,status FROM projects WHERE id=?", (project_id,))
        elif not global_only:
            projects = db.execute("SELECT id,title,category,status FROM projects ORDER BY id")
        else:
            projects = []
        projects = [dict(row) for row in projects]
        project_filter = "project=?" if project_only else "(? IS NULL OR project IS NULL OR project=?)"
        params = (project_id,) if project_only else (project_id, project_id)
        if global_only:
            project_filter = "project IS NULL AND kind IN ('background','preference')"
            params = ()
        origin_filter = (" AND NOT EXISTS (SELECT 1 FROM exchange_events x WHERE x.event=e.id) "
                         "AND confirmation NOT IN ('hypothesis','missing')") if originated else ""
        event_rows = db.execute(
            "SELECT id,project,timestamp,kind,slot,summary,sources,confirmation,sensitivity,applied_at "
            "FROM events e WHERE applied_at IS NOT NULL "
            f"AND sensitivity IN ({placeholders}) AND {project_filter} "
            + features.exclude_retired_memory(db) + origin_filter + " ORDER BY timestamp,id", (*visibility, *params)
        )
        qualities = quality_map(db)
        if project_only or global_only:
            local_reviews = latest_reviews(db)
            imported_claims = exchange_claims(db)
            event_rows = (row for row in event_rows if (
                row["id"] in local_reviews and local_reviews[row["id"]]["state"] == "current"
                and local_reviews[row["id"]]["basis"] not in {"legacy", "ai_unverified"}
            ) or (row["id"] not in local_reviews and row["id"] not in imported_claims
                  and row["confirmation"] in {"user_confirmed", "verified"}))
        events = [event_data(row, qualities.get(row["id"])) for row in event_rows]
        source_ids = {ref["id"] for event in events for ref in event["sources"] if ref["type"] == "asset"}
        source_ids.update(ref for event in events for ref in event.get("quality", {}).get("source_ids", []))
        sources = []
        for source_id in sorted(source_ids):
            row = db.execute("SELECT kind FROM assets WHERE id=?", (source_id,)).fetchone()
            if row is None:
                raise ValueError("交换导出包含无法定位的来源引用")
            projects_for_source = db.execute(
                "SELECT project FROM asset_projects WHERE asset=? AND (? IS NULL OR project=?) ORDER BY project",
                (source_id, project_id, project_id)
            )
            project_ids = [row[0] for row in projects_for_source]
            if project_only and project_ids != [project_id]:
                raise ValueError("单项目交接含未在本项目登记的事件来源")
            if global_only and project_ids:
                raise ValueError("全局交接不能包含已绑定项目的来源")
            sources.append({"id": source_id, "kind": row["kind"], "project_ids": project_ids})
    return {"format": FORMAT, "version": VERSION, "exported_at": now(), "audience": audience,
            "projects": projects, "events": events, "sources": sources}


def export_exchange(vault, output, project_id=None, audience="share", *, project_only=False, baseline=None):
    raw = Path(output).expanduser().absolute()
    if os.path.lexists(raw):
        raise ValueError("交换导出目标已存在，请指定新的 JSON 路径")
    path = outside_git(raw)
    if path.suffix.lower() != ".json":
        raise ValueError("交换导出目标需要 .json 扩展名")
    document = exchange_data(vault, project_id, audience, project_only=project_only)
    if baseline is not None:
        if not project_only:
            raise ValueError("增量交接需要 --project-only")
        document = exchange_delta(document, baseline, project_id)
    publish_text(path, json.dumps(document, ensure_ascii=False, indent=2) + "\n")
    return {"output": str(path), "format": FORMAT, "version": VERSION,
            "projects": len(document["projects"]), "events": len(document["events"]),
            "sources": len(document["sources"])}


def read_package(document, device):
    if (not isinstance(document, dict) or document.get("format") != FORMAT
            or type(document.get("version")) is not int or document["version"] != VERSION):
        raise ValueError("不支持的 Exchange 格式或版本")
    if set(document) != {"format", "version", "exported_at", "audience", "projects", "sources", "events"}:
        raise ValueError("Exchange 顶层字段无效")
    audience = document["audience"]
    if audience not in AUDIENCES or not timestamp(document["exported_at"]):
        raise ValueError("Exchange 受众或导出时间无效")
    if not all(isinstance(document[k], list) for k in ("projects", "sources", "events")):
        raise ValueError("Exchange 项目、来源和事件须为数组")
    projects, sources, events = {}, {}, {}
    for item in document["projects"]:
        if not isinstance(item, dict) or set(item) != set(PROJECT_FIELDS):
            raise ValueError("Exchange 项目字段无效")
        project_id = entity(item["id"])
        if project_id in projects:
            raise ValueError("Exchange 含重复项目 ID")
        projects[project_id] = (project_id, *(one_line(item[k]) for k in PROJECT_FIELDS[1:]))
    for item in document["sources"]:
        if not isinstance(item, dict) or set(item) != {"id", "kind", "project_ids"}:
            raise ValueError("Exchange 来源字段无效")
        source_id, kind, project_ids = item["id"], item["kind"], item["project_ids"]
        if (not isinstance(source_id, str) or not REF.fullmatch(source_id) or source_id in sources
                or kind not in ASSET_KINDS or not isinstance(project_ids, list)
                or any(project not in projects for project in project_ids)):
            raise ValueError("Exchange 来源 ID、类型或项目关联无效")
        sources[source_id] = (kind, sorted(set(project_ids)))
    for item in document["events"]:
        if not isinstance(item, dict) or set(item) - {"quality"} != EVENT_FIELDS:
            raise ValueError("Exchange 事件字段无效")
        event_id = item["id"]
        if not isinstance(event_id, str) or not re.fullmatch(r"evt-[0-9a-f]{64}", event_id) or event_id in events:
            raise ValueError("Exchange 事件 ID 无效或重复")
        if item["project_id"] is not None and item["project_id"] not in projects:
            raise ValueError("Exchange 事件引用缺失项目")
        if item["sensitivity"] not in AUDIENCES[audience] or not timestamp(item["applied_at"]):
            raise ValueError("Exchange 事件的分享级别或审核时间无效")
        if not isinstance(item["sources"], list):
            raise ValueError("Exchange 事件来源须为数组")
        refs = []
        for ref in item["sources"]:
            if not isinstance(ref, dict):
                raise ValueError("Exchange 引用无效")
            kind = ref.get("type")
            if kind == "asset" and set(ref) == {"type", "id"} and ref["id"] in sources:
                refs.append(ref["id"])
            elif kind in {"user", "review", "gap"} and set(ref) == {"type"}:
                refs.append(kind + ": 交换来源")
            else:
                raise ValueError("Exchange 事件引用缺失来源或引用类型不兼容")
        event = normalize_event({
            **{k: item[k] for k in ("timestamp", "kind", "slot", "summary", "confirmation", "sensitivity")},
            "project": item["project_id"], "sources": refs,
        }, device)
        evidence = item.get("quality")
        if "quality" in item and (not isinstance(evidence, dict) or set(evidence) - {"source_ids"} != {"basis", "state"}
                or evidence["basis"] not in BASIS or evidence["state"] not in STATES
                or evidence["basis"] == "ai_unverified" and evidence["state"] == "current"):
            raise ValueError("Exchange 质量标记无效")
        if evidence is not None and "source_ids" in evidence:
            refs = evidence["source_ids"]
            if not isinstance(refs, list) or any(ref not in sources for ref in refs):
                raise ValueError("Exchange 质量复核引用缺失来源")
            evidence = evidence | {"source_ids": sorted(set(refs))}
        event.update(id=event_id, sources=packed(event["sources"]), applied_at=item["applied_at"])
        events[event_id] = (event, evidence)
    return projects, sources, events


def require_project_scope(document, projects, sources, events, expected_project):
    if (set(projects) != {expected_project} or document["audience"] not in {"share", "project"}
            or any(event["project"] != expected_project for event, _ in events.values())
            or any(project_ids != [expected_project] for _, project_ids in sources.values())):
        raise ValueError("交接包超出预期的单项目范围")


def exchange_delta(document, baseline, project_id):
    projects, sources, previous = read_package(baseline, "exchange-preview")
    require_project_scope(baseline, projects, sources, previous, project_id)
    if baseline["audience"] != document["audience"]:
        raise ValueError("增量交接与基准包的分享范围须一致")
    _, _, current = read_package(document, "exchange-preview")
    events = [item for item in document["events"] if current[item["id"]] != previous.get(item["id"])]
    needed = {ref["id"] for item in events for ref in item["sources"] if ref["type"] == "asset"}
    needed.update(ref for item in events for ref in item.get("quality", {}).get("source_ids", []))
    return document | {"events": events, "sources": [item for item in document["sources"] if item["id"] in needed]}


def import_exchange(vault, document, device, dry=False, *, expected_project=None, session=None):
    projects, sources, events = read_package(document, device)
    if expected_project is not None:
        require_project_scope(document, projects, sources, events, expected_project)
    package_id = "exchange-" + digest({k: v for k, v in document.items() if k != "exported_at"})
    counts = dict.fromkeys(("projects", "sources", "events", "source_links"), 0)
    with (vault.connect(write=not dry) if session is None else nullcontext(session)) as db:
        vault.device(db, device)
        qualities = quality_map(db)
        for project_id, item in projects.items():
            existing = db.execute("SELECT id,title,category,status FROM projects WHERE id=?", (project_id,)).fetchone()
            if existing and tuple(existing) != item:
                raise ValueError("Exchange 项目 ID 与现有项目内容冲突")
            if existing is None:
                counts["projects"] += 1
                if not dry:
                    db.execute("INSERT INTO projects VALUES (?,?,?,?,'[]')", item)
        for source_id, (kind, project_ids) in sources.items():
            existing = db.execute("SELECT kind FROM assets WHERE id=?", (source_id,)).fetchone()
            if existing and existing[0] != kind:
                raise ValueError("Exchange 来源 ID 与现有来源类型冲突")
            if existing is None:
                counts["sources"] += 1
                if not dry:
                    db.execute("INSERT INTO assets VALUES (?,?,?)", (source_id, kind, source_id))
                    db.execute("INSERT INTO exchange_sources VALUES (?,?)", (source_id, package_id))
            for project_id in project_ids:
                if not db.execute("SELECT 1 FROM asset_projects WHERE asset=? AND project=?",
                                  (source_id, project_id)).fetchone():
                    counts["source_links"] += 1
                    if not dry:
                        db.execute("INSERT INTO asset_projects VALUES (?,?)", (source_id, project_id))
        for event_id, (event, evidence) in events.items():
            existing = db.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
            if existing is not None:
                before = event_data(existing, qualities.get(event_id))
                incoming = event_data(event, evidence)
                if before != incoming:
                    raise ValueError("Exchange 事件 ID 与现有事件内容冲突")
                continue
            counts["events"] += 1
            if not dry:
                db.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (*(event[k] for k in ("id", "project", "device", "session_id", "timestamp",
                             "kind", "slot", "summary", "sources", "confirmation", "sensitivity", "applied_at")), now()))
                db.execute("INSERT INTO exchange_events VALUES (?,?,?)",
                           (event_id, package_id, packed(evidence) if evidence is not None else None))
    return {"package": package_id, "added": counts, "dry_run": dry}
