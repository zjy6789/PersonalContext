"""Additive v0.2 tables within the existing Vault schema family."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS pctx_features (
    name TEXT PRIMARY KEY, version INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS exchange_sources (
    asset TEXT PRIMARY KEY REFERENCES assets(id), package_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS exchange_events (
    event TEXT PRIMARY KEY REFERENCES events(id), package_id TEXT NOT NULL, original_quality TEXT
);
CREATE TABLE IF NOT EXISTS event_reviews (
    sequence INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, event TEXT NOT NULL REFERENCES events(id),
    basis TEXT NOT NULL, state TEXT NOT NULL, note TEXT NOT NULL, sources TEXT NOT NULL,
    related TEXT REFERENCES events(id), reviewed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS event_reviews_event ON event_reviews(event,sequence DESC);
CREATE TABLE IF NOT EXISTS history_conversations (
    asset TEXT NOT NULL REFERENCES assets(id), version TEXT NOT NULL, current_node TEXT,
    parent_conversation TEXT, PRIMARY KEY(asset,version)
);
CREATE TABLE IF NOT EXISTS history_nodes (
    asset TEXT NOT NULL REFERENCES assets(id), node_id TEXT NOT NULL, version TEXT NOT NULL,
    message_id TEXT, parent_node TEXT, role TEXT, created_at TEXT, PRIMARY KEY(asset,node_id,version)
);
"""
TABLES = {"pctx_features", "exchange_sources", "exchange_events", "event_reviews",
          "history_conversations", "history_nodes"}


def enabled(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pctx_features'").fetchone():
        return False
    row = db.execute("SELECT version FROM pctx_features WHERE name='history-recovery'").fetchone()
    if not row or row[0] != 1:
        raise ValueError("不支持的历史恢复扩展版本")
    return True


def initialize(db):
    if not enabled(db):
        for statement in SCHEMA.strip().split(";"):
            if statement.strip():
                db.execute(statement)
        db.execute("INSERT INTO pctx_features VALUES ('history-recovery',1)")


def exclude_retired_memory(db):
    filters = ""
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='memory_managed' AND type='table'").fetchone():
        filters += " AND e.id NOT IN (SELECT event FROM memory_managed WHERE disposition IN ('rejected','withdrawn'))"
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='sync_replicas' AND type='table'").fetchone():
        filters += " AND e.id NOT IN (SELECT event FROM sync_replicas WHERE active=0) AND NOT (" + sync_conflict_sql(db) + ")"
    return filters


def synced_event_sql(db):
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='sync_replicas' AND type='table'").fetchone():
        return "EXISTS (SELECT 1 FROM sync_replicas WHERE event=e.id AND active=1)"
    return "0"


def sync_conflict_sql(db):
    synced = synced_event_sql(db)
    if synced == "0":
        return synced
    return f"""({synced}) AND e.slot IS NOT NULL AND EXISTS (
        SELECT 1 FROM events competing WHERE competing.id<>e.id AND competing.project IS e.project
          AND competing.applied_at IS NOT NULL AND competing.kind=e.kind AND competing.slot=e.slot
          AND competing.summary<>e.summary AND competing.confirmation NOT IN ('hypothesis','missing')
          AND NOT EXISTS (SELECT 1 FROM exchange_events external WHERE external.event=competing.id)
          AND COALESCE((SELECT state FROM event_reviews r WHERE r.event=competing.id
                        ORDER BY sequence DESC LIMIT 1),'current')='current')"""
