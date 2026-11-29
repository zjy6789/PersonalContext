"""Explicit, append-only local evidence assessments."""

from contextlib import nullcontext
import json

from . import features
from .store import REF, digest, now, one_line, packed


BASIS = {
    "user_explicit": "用户明确确认", "primary_data": "原始资料直接支持",
    "code_verified": "代码核验", "experiment_verified": "实验复算",
    "ai_unverified": "AI 提取待复核", "legacy": "历史条目，未分级",
}
STATES = {"current": "当前", "stale": "已过时", "conflict": "有冲突", "pending": "待确认"}


def latest_reviews(db):
    if not features.enabled(db):
        return {}
    return {r["event"]: dict(r) for r in db.execute(
        "SELECT r.* FROM event_reviews r JOIN (SELECT MAX(sequence) sequence FROM event_reviews GROUP BY event) l "
        "ON l.sequence=r.sequence"
    )}


def exchange_claims(db):
    if not features.enabled(db):
        return {}
    return {r["event"]: (json.loads(r["original_quality"]) if r["original_quality"] else None)
            for r in db.execute("SELECT event,original_quality FROM exchange_events")}


def review_event(vault, event, basis, state, note, sources=(), related=None, *, session=None):
    if basis not in BASIS or state not in STATES:
        raise ValueError("无效的证据依据或时效状态")
    note = one_line(note, 600)
    if basis == "ai_unverified" and state == "current":
        raise ValueError("未复核的 AI 提取不能标为当前事实")
    refs = sorted(set(sources))
    if any(not REF.fullmatch(ref) for ref in refs):
        raise ValueError("质量复核仅接受完整来源 ID")
    if basis in {"primary_data", "code_verified", "experiment_verified"} and not refs:
        raise ValueError("该证据依据至少需要一个已登记的来源")
    if state == "conflict" and (not related or event == related):
        raise ValueError("标注冲突需要另一条事件")
    with (vault.connect(write=True) if session is None else nullcontext(session)) as db:
        original = db.execute("SELECT confirmation FROM events WHERE id=?", (event,)).fetchone()
        if original is None:
            raise ValueError("待复核事件不存在")
        if basis == "user_explicit" and original["confirmation"] != "user_confirmed":
            raise ValueError("用户明确确认需要原事件具有用户确认状态")
        if state == "current" and original["confirmation"] in {"hypothesis", "missing"}:
            raise ValueError("推测和缺失需要新事件及证据才能成为当前结论")
        for ref in refs:
            if not db.execute("SELECT 1 FROM observations WHERE asset=?", (ref,)).fetchone():
                raise ValueError("复核引用缺少本地观测")
        if related and not db.execute("SELECT 1 FROM events WHERE id=?", (related,)).fetchone():
            raise ValueError("关联事件不存在")
        latest = db.execute("SELECT * FROM event_reviews WHERE event=? ORDER BY sequence DESC LIMIT 1",
                            (event,)).fetchone()
        value = (basis, state, note, packed(refs), related)
        if latest is not None and tuple(latest[k] for k in ("basis", "state", "note", "sources", "related")) == value:
            review_id, added = latest["id"], False
        else:
            review_id = "review-" + digest(event, value, latest["id"] if latest else None)
            db.execute("INSERT INTO event_reviews(id,event,basis,state,note,sources,related,reviewed_at) "
                       "VALUES (?,?,?,?,?,?,?,?)", (review_id, event, *value, now()))
            added = True
    return {"event": event, "review": review_id, "added": added}


def review_history(vault, event):
    with vault.connect() as db:
        if not db.execute("SELECT 1 FROM events WHERE id=?", (event,)).fetchone():
            raise ValueError("待复核事件不存在")
        if not features.enabled(db):
            return []
        return [dict(r) | {"sources": json.loads(r["sources"])} for r in db.execute(
            "SELECT * FROM event_reviews WHERE event=? ORDER BY sequence DESC", (event,)
        )]
