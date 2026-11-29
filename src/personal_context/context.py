"""Build bounded Markdown from reviewed events and their references."""

import datetime as dt
import json
from pathlib import Path
import re

from . import __version__
from . import features
from .paths import outside_git, plain_path, publish_text
from .quality import BASIS, STATES, exchange_claims, latest_reviews
from .store import SECTIONS, now, time_zone


CONFIRMATION = {
    "recovered": "已恢复", "user_confirmed": "用户确认", "verified": "已核对",
    "hypothesis": "推测", "missing": "缺失",
}
AUDIENCES = {"share": ("share",), "project": ("share", "project"), "local": ("share", "project", "local")}


def markdown(text):
    return re.sub(r"([\\`*_{}\[\]<>])", r"\\\1", text)


def context(vault, project_id, mode, audience, limit):
    if not 360 <= limit <= 100_000:
        raise ValueError("输出字符数须在 360–100000")
    visibility = AUDIENCES[audience]
    placeholders = ",".join("?" for _ in visibility)
    with vault.connect() as db:
        db.execute("BEGIN")
        project = vault.project(db, project_id)
        zone = time_zone(db.execute("SELECT value FROM settings WHERE key='timezone'").fetchone()[0])
        rows = db.execute("SELECT e.*, " + features.synced_event_sql(db) + " AS synced FROM events e "
                          "WHERE (project=? OR project IS NULL) AND applied_at IS NOT NULL "
                          f"AND sensitivity IN ({placeholders}) " + features.exclude_retired_memory(db) +
                          " ORDER BY timestamp DESC, applied_at DESC, id", (project_id, *visibility)).fetchall()
        reviews, imports = latest_reviews(db), exchange_claims(db)
        history = {}
        if audience == "local" and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                              "AND name='history_knowledge_events'").fetchone():
            history = dict(db.execute("SELECT h.event,h.frame FROM history_knowledge_events h JOIN events e "
                                      "ON e.id=h.event WHERE e.project=? AND e.applied_at IS NOT NULL", (project_id,)))
        sections = {kind: [] for kind in SECTIONS}
        chosen_slots = {}
        for row in rows:
            review = reviews.get(row["id"])
            frame = history.get(row["id"])
            if frame and (not review or review["basis"] in {"legacy", "ai_unverified"} or
                          review["state"] in {"pending", "conflict"} or (mode == "brief" and frame != "current")):
                continue
            unverified = row["id"] in imports and not (row["synced"] and not review) and (not review or review["state"] != "current"
                                                  or review["basis"] in {"legacy", "ai_unverified"})
            if mode == "brief" and (unverified or (review and review["state"] != "current")):
                continue
            key = (row["project"], row["kind"], row["slot"])
            if mode == "brief" and row["slot"]:
                previous = chosen_slots.get(key)
                if previous is None or (previous["confirmation"] == "recovered"
                                        and row["confirmation"] in {"user_confirmed", "verified"}):
                    chosen_slots[key] = row
            else:
                sections[row["kind"]].append(row)
        for row in chosen_slots.values():
            sections[row["kind"]].append(row)
        for items in sections.values():
            items.sort(key=lambda row: (row["timestamp"], row["applied_at"], row["id"]), reverse=True)

        chunks = [f"# {markdown(project['title'])}\n\n",
                  f"项目 `{project_id}` · {markdown(project['category'])} · {markdown(project['status'])}\n\n",
                  f"生成于 {now(zone)} · PersonalContext v{__version__} · {mode} / {audience}\n"]
        limit_note = "\n\n> 已达到字符上限，部分条目省略。\n"
        if sum(map(len, chunks)) + len(limit_note) > limit:
            chunks[0] = f"# {project_id}\n\n"
            chunks[1] = ""
        used = sum(map(len, chunks))
        omitted = False
        refs = set()
        order = ("goal", "state", "decision", "experiment", "todo", "hypothesis", "gap",
                 "background", "preference", "knowledge")
        # One row per section before adding detail, so essential sections survive a tight budget.
        selected = {kind: [] for kind in order}
        max_rows = 3 if mode == "brief" else 1000
        for index in range(min(max_rows, max(map(len, sections.values()), default=0))):
            for kind in order:
                if index >= len(sections[kind]):
                    continue
                row = sections[kind][index]
                review = reviews.get(row["id"])
                sources = json.loads(row["sources"])
                if review:
                    sources = list(dict.fromkeys(sources + json.loads(review["sources"])))
                elif claim := imports.get(row["id"]):
                    sources = list(dict.fromkeys(sources + claim.get("source_ids", [])))
                source_labels = [source[:20] if source.startswith("pc:") else
                                 source if audience == "local" else source.split(":", 1)[0] for source in sources]
                source_labels = list(dict.fromkeys(source_labels))
                origin = row["id"] in imports
                if review and review["state"] != "current":
                    evidence_label = f"{STATES[review['state']]} · {BASIS[review['basis']]}"
                elif row["synced"] and not review:
                    evidence_label = "同步对端已复核"
                elif origin and (not review or review["basis"] in {"legacy", "ai_unverified"}):
                    claim = imports[row["id"]]
                    evidence_label = "交换声明，待本地复核"
                    if claim:
                        evidence_label += f" · 来源标注{STATES[claim['state']]}"
                elif review:
                    evidence_label = f"{CONFIRMATION[row['confirmation']]} · {BASIS[review['basis']]}"
                else:
                    evidence_label = CONFIRMATION[row["confirmation"]]
                if row["id"] in history:
                    evidence_label += " · " + {"historical": "历史记录", "current": "当前记录", "stale": "已过时",
                                               "hypothesis": "推测", "plan": "未完成计划"}[history[row["id"]]]
                label = f"**{evidence_label}**"
                date = f" {dt.datetime.fromisoformat(row['timestamp']).astimezone(zone).date()}" if mode == "detail" else ""
                note = f" · 复核 {markdown(review['note'])}" if review and audience == "local" and mode == "detail" else ""
                line = f"- {label}{date} {markdown(row['summary'])}{note} （{', '.join(map(markdown, source_labels))}）\n"
                header = f"\n## {SECTIONS[kind]}\n\n" if not selected[kind] else ""
                if used + len(header) + len(line) + len(limit_note) > limit:
                    omitted = True
                    continue
                selected[kind].append(header + line)
                used += len(header) + len(line)
                refs.update(source for source in sources if source.startswith("pc:"))
        for kind in order:
            chunks.extend(selected[kind])
        if audience == "local" and mode == "detail" and refs:
            header = "\n## 本地来源定位\n\n"
            for source in sorted(refs):
                row = db.execute("SELECT device,locator FROM observations WHERE asset=? "
                                 "ORDER BY captured_at DESC, id LIMIT 1", (source,)).fetchone()
                if not row:
                    continue
                line = f"- {source[:20]} · {row['device']} · {markdown(row['locator'])}\n"
                if used + len(header) + len(line) + len(limit_note) > limit:
                    omitted = True
                    break
                chunks.append(header + line)
                used += len(header) + len(line)
                header = ""
        if omitted:
            chunks.append(limit_note)
    return "".join(chunks)


def export(vault, text, output, replace):
    output = Path(output).expanduser().absolute()
    if output.is_symlink():
        raise ValueError("上下文输出不能指向链接")
    output = outside_git(output)
    if replace:
        exports = plain_path(vault.root, "exports")
        if not output.is_relative_to(exports) or output.suffix.lower() != ".md":
            raise ValueError("仅支持替换 Vault exports 下的 Markdown")
    elif output.exists():
        raise ValueError("输出已存在，请指定新路径")
    publish_text(output, text, replace=replace)
    return {"output": str(output), "characters": len(text)}
