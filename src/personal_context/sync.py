"""Authenticated, monotonic Exchange snapshots over an operator-managed folder."""

from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import tempfile

from .context_access import table_exists
from .exchange import exchange_data, import_exchange, read_package, require_project_scope
from .features import sync_conflict_sql
from .paths import outside_git, plain_path, publish_text
from .store import digest, entity, packed


MAX_SNAPSHOT = 16 * 1024 * 1024
FORMAT = "personalcontext.sync"
GLOBAL = "@global"
FEEDS = """CREATE TABLE IF NOT EXISTS sync_feeds(
    local TEXT NOT NULL, peer TEXT NOT NULL, project TEXT NOT NULL, direction TEXT NOT NULL,
    sequence INTEGER NOT NULL, payload_hash TEXT NOT NULL, PRIMARY KEY(local,peer,project,direction))"""
REPLICAS = """CREATE TABLE IF NOT EXISTS sync_replicas(
    local TEXT NOT NULL, peer TEXT NOT NULL, project TEXT NOT NULL, event TEXT NOT NULL REFERENCES events(id),
    immutable_hash TEXT NOT NULL, active INTEGER NOT NULL CHECK(active IN (0,1)), PRIMARY KEY(local,peer,project,event))"""


def keygen(path):
    path = outside_git(path)
    if not path.parent.is_dir() or os.path.lexists(path):
        raise ValueError("密钥父目录须存在且目标必须是新文件")
    publish_text(path, secrets.token_hex(32) + "\n")
    return {"created": str(path)}


def read_key(path):
    raw = Path(path).expanduser().absolute()
    path = outside_git(raw)
    if raw != path or not path.is_file():
        raise ValueError("同步密钥须为本地普通文件")
    with path.open("rb") as stream:
        info = os.fstat(stream.fileno())
        if os.name == "posix" and (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077):
            raise ValueError("同步密钥必须仅当前用户可读")
        value = stream.read(68).strip()
    if not re.fullmatch(rb"[0-9a-f]{64}", value):
        raise ValueError("同步密钥格式无效")
    return bytes.fromhex(value.decode("ascii"))


def endpoint(raw):
    if not isinstance(raw, dict) or set(raw) != {"version", "local", "peer", "project", "folder", "key"}:
        raise ValueError("同步配置字段无效")
    if type(raw["version"]) is not int or raw["version"] != 1:
        raise ValueError("同步配置版本不兼容")
    local, peer = (entity(raw[field]) for field in ("local", "peer"))
    project = GLOBAL if raw["project"] is None else entity(raw["project"])
    if local == peer:
        raise ValueError("同步双方需要不同的设备 ID")
    folder = outside_git(raw["folder"])
    if not folder.is_dir():
        raise ValueError("同步目录尚不可用")
    key_path = outside_git(raw["key"])
    if key_path.is_relative_to(folder):
        raise ValueError("同步密钥不能保存在交接目录中")
    return local, peer, project, folder, read_key(raw["key"])


def feed_name(sender, receiver, project):
    return "pctx-" + digest(sender, receiver, project)[:32] + ".json"


def sign(payload, key):
    return hmac.new(key, packed(payload).encode("utf-8"), sha256).hexdigest()


def load_feed(path, key, sender, receiver, project, device):
    if not path.exists():
        return None
    if not path.is_file():
        raise ValueError("交接包须为普通文件")
    with path.open("rb") as stream:
        raw = stream.read(MAX_SNAPSHOT + 1)
    if len(raw) > MAX_SNAPSHOT:
        raise ValueError("同步交接包过大")
    try:
        bundle = json.loads(raw)
        payload, proof = bundle["payload"], bundle["signature"]
        valid = (set(bundle) == {"payload", "signature"} and isinstance(payload, dict) and isinstance(proof, str)
                 and re.fullmatch(r"[0-9a-f]{64}", proof) and hmac.compare_digest(proof, sign(payload, key)))
    except (KeyError, UnicodeError, ValueError, TypeError, RecursionError):
        valid = False
    if not valid:
        raise ValueError("交接包认证失败")
    if (set(payload) != {"format", "version", "sender", "receiver", "project", "sequence", "exchange"}
            or (payload["format"], payload["version"], payload["sender"], payload["receiver"], payload["project"])
            != (FORMAT, 1, sender, receiver, project) or type(payload["version"]) is not int or type(payload["sequence"]) is not int
            or not 1 <= payload["sequence"] < 2**63):
        raise ValueError("交接包路由、版本或序号无效")
    document = payload["exchange"]
    projects, sources, events = read_package(document, device)
    if project == GLOBAL:
        if projects or any(links for _, links in sources.values()) or any(
            e["project"] is not None or e["kind"] not in {"background", "preference"} for e, _ in events.values()
        ):
            raise ValueError("交接包超出全局背景和偏好范围")
    else:
        require_project_scope(document, projects, sources, events, project)
    if document["audience"] != "share" or any(
        e["confirmation"] in {"hypothesis", "missing"} or
        (q is None and e["confirmation"] not in {"verified", "user_confirmed"}) or
        (q is not None and (q["state"] != "current" or q["basis"] in {"legacy", "ai_unverified"}))
        for e, q in events.values()
    ):
        raise ValueError("交接包只能包含已审核、可分享的知识")
    return payload


def save_cursor(db, local, peer, project, direction, sequence, payload_hash):
    db.execute("INSERT INTO sync_feeds VALUES (?,?,?,?,?,?) ON CONFLICT(local,peer,project,direction) "
               "DO UPDATE SET sequence=excluded.sequence,payload_hash=excluded.payload_hash",
               (local, peer, project, direction, sequence, payload_hash))


def cursor(db, local, peer, project, direction):
    if table_exists(db, "sync_feeds"):
        row = db.execute("SELECT sequence,payload_hash FROM sync_feeds WHERE local=? AND peer=? AND project=? AND direction=?",
                         (local, peer, project, direction)).fetchone()
        if row:
            return tuple(row)
    return 0, ""


def snapshot_hash(document):
    return digest({k: v for k, v in document.items() if k != "exported_at"})


def publish(db, document, local, peer, project, path, key, dry):
    old_sequence, previous_hash = cursor(db, local, peer, project, "send")
    existing = load_feed(path, key, local, peer, project, local)
    package_hash = snapshot_hash(document)
    if existing and package_hash == snapshot_hash(existing["exchange"]) and existing["sequence"] >= old_sequence:
        unchanged, sequence = True, existing["sequence"]
    else:
        unchanged = False
        sequence = max(old_sequence, existing["sequence"] if existing else 0) + 1
    payload = {"format": FORMAT, "version": 1, "sender": local, "receiver": peer, "project": project,
               "sequence": sequence, "exchange": document}
    if not dry:
        if not unchanged:
            data = packed({"payload": payload, "signature": sign(payload, key)}) + "\n"
            if len(data.encode("utf-8")) > MAX_SNAPSHOT:
                raise ValueError("同步交接包过大")
            publish_text(path, data, replace=True)
        if (sequence, package_hash) != (old_sequence, previous_hash):
            save_cursor(db, local, peer, project, "send", sequence, package_hash)
    return {"status": "unchanged" if unchanged else "publish", "sequence": sequence, "events": len(document["events"])}


def accept(db, vault, payload, local, peer, project, dry):
    if payload is None:
        return {"status": "waiting"}
    sequence = payload["sequence"]
    previous, previous_hash = cursor(db, local, peer, project, "receive")
    current_hash = digest(payload)
    if sequence < previous or sequence == previous and current_hash != previous_hash:
        raise ValueError("拒绝旧的或重复序号不同内容的交接包")
    if sequence == previous:
        return {"status": "unchanged", "sequence": sequence}
    document = payload["exchange"]
    route = (local, peer, project)
    known = {row["event"]: tuple(row)[1:] for row in db.execute(
        "SELECT event,immutable_hash,active FROM sync_replicas WHERE local=? AND peer=? AND project=?", route)}
    events, new = {}, []
    for event in document["events"]:
        event_id = event["id"]
        fingerprint = digest({k: v for k, v in event.items() if k != "quality"})
        if event_id in known and known[event_id][0] != fingerprint:
            raise ValueError("同步事件 ID 与现有内容冲突")
        if event_id not in known:
            existing = db.execute("SELECT 1 FROM events WHERE id=?", (event_id,)).fetchone()
            if existing:
                raise ValueError("同步事件已通过另一来源登记，请先人工核对")
            new.append(event)
        events[event_id] = fingerprint
    # The receiver owns its own title, aliases, path registrations and project status.
    registry = []
    if project != GLOBAL:
        target = vault.project(db, project)
        registry = [{k: target[k] for k in ("id", "title", "category", "status")}]
    transfer = document | {"events": new, "projects": registry}
    added = import_exchange(vault, transfer, local, dry=dry, expected_project=None if project == GLOBAL else project,
                            session=db)["added"]
    withdrawn = sum(bool(active) and event not in events for event, (_, active) in known.items())
    if not dry:
        db.execute("UPDATE sync_replicas SET active=0 WHERE local=? AND peer=? AND project=?", route)
        db.executemany("INSERT INTO sync_replicas VALUES (?,?,?,?,?,1) ON CONFLICT(local,peer,project,event) "
                       "DO UPDATE SET active=1", [(*route, event, fp) for event, fp in events.items()])
        db.executemany("UPDATE exchange_events SET original_quality=? WHERE event=?",
                       [(packed(e["quality"]) if "quality" in e else None, e["id"]) for e in document["events"]])
        save_cursor(db, local, peer, project, "receive", sequence, current_hash)
    return {"status": "receive", "sequence": sequence, "events": added["events"], "withdrawn": withdrawn}


def sync(vault, raw, *, operation="status", dry=False):
    local, peer, project, folder, key = endpoint(raw)
    if folder.is_relative_to(vault.root) or vault.root.is_relative_to(folder):
        raise ValueError("交接目录须与本地 Vault 分开")
    outgoing = plain_path(folder, feed_name(local, peer, project))
    incoming = plain_path(folder, feed_name(peer, local, project))
    reader = operation in {"run", "pull"}
    writer = operation in {"run", "push"}
    payload = load_feed(incoming, key, peer, local, project, local) if reader else None
    with vault.connect(write=reader or writer) as db:
        if vault.device(db, local)["target"]:
            raise ValueError("同步本机 ID 必须登记为本地设备")
        if project != GLOBAL:
            vault.project(db, project)
        if not reader and not writer:
            collisions = db.execute("SELECT e.id FROM events e WHERE e.project IS ? AND " + sync_conflict_sql(db) +
                                    " ORDER BY e.id", (None if project == GLOBAL else project,)).fetchall()
            return {"send_sequence": cursor(db, local, peer, project, "send")[0],
                    "receive_sequence": cursor(db, local, peer, project, "receive")[0],
                    "incoming_exists": incoming.is_file(), "blocked_conflicts": [row[0] for row in collisions]}
        db.execute(FEEDS)
        db.execute(REPLICAS)
        result = {"dry_run": dry, "project": project}
        if reader:
            result["incoming"] = accept(db, vault, payload, local, peer, project, dry)
        if writer:
            document = exchange_data(vault, None if project == GLOBAL else project, project_only=project != GLOBAL,
                                     global_only=project == GLOBAL, originated=True, session=db)
            result["outgoing"] = publish(db, document, local, peer, project, outgoing, key, dry)
        if dry:
            db.rollback()
        return result


def sftp_transfer(alias, commands):
    result = subprocess.run(["sftp", "-b", "-", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes",
                             "-oConnectTimeout=8", "-oConnectionAttempts=1", alias],
                            input="\n".join(commands) + "\n", text=True, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, timeout=35, check=False)
    if result.returncode:
        error = result.stderr.lower()
        if "host key verification failed" in error or "host identification has changed" in error:
            reason = "主机身份校验失败"
        elif "could not resolve hostname" in error:
            reason = "主机名无法解析"
        elif "permission denied" in error or "operation not permitted" in error:
            reason = "SSH 登录或文件访问被拒绝"
        elif "no route to host" in error or "network is unreachable" in error:
            reason = "当前进程无可用网络路由"
        elif "timed out" in error or "connection refused" in error:
            reason = "连接暂不可用"
        else:
            reason = "传输或共享目录不可用"
        raise ValueError("SSH 交接受阻，" + reason)


def relay(vault, route, ssh, *, operation="run", dry=False):
    if (not isinstance(ssh, dict) or set(ssh) != {"alias", "folder"} or
            not isinstance(ssh["alias"], str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", ssh["alias"]) or
            not isinstance(ssh["folder"], str) or not re.fullmatch(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*", ssh["folder"]) or
            set(ssh["folder"].split("/")) & {".", ".."}):
        raise ValueError("SSH 交接需要已有主机别名和相对远端目录")
    if operation != "run" or dry:
        return sync(vault, route, operation=operation, dry=dry) | {"remote_contacted": False}
    local, peer, project, folder, key = endpoint(route)
    if any(char in str(folder) for char in '"\\\r\n*?[]'):
        raise ValueError("本地交接目录含有 SSH 传输不支持的字符")
    outbound = feed_name(local, peer, project)
    inbound = feed_name(peer, local, project)
    # An absent initial peer snapshot is allowed. Other failures surface on the upload below.
    with tempfile.TemporaryDirectory(prefix=".pctx-relay-", dir=folder) as temporary:
        fetched = Path(temporary) / inbound
        sftp_transfer(ssh["alias"], [f'cd "{ssh["folder"]}"', f'-get "{inbound}" "{fetched}"'])
        if fetched.exists():
            load_feed(fetched, key, peer, local, project, local)
            os.replace(fetched, plain_path(folder, inbound))
    result = sync(vault, route, operation="run")
    outgoing = plain_path(folder, outbound)
    receipt = plain_path(folder, outbound + ".delivered")
    with outgoing.open("rb") as stream:
        fingerprint = sha256(stream.read(MAX_SNAPSHOT + 1)).hexdigest()
    if receipt.is_file() and receipt.read_bytes() == (fingerprint + "\n").encode():
        return result | {"remote_contacted": True, "remote_published": False}
    temporary_name = f".{outbound}.{secrets.token_hex(8)}"
    sftp_transfer(ssh["alias"], [f'cd "{ssh["folder"]}"', f'put "{outgoing}" "{temporary_name}"',
                                 f'rename "{temporary_name}" "{outbound}"'])
    publish_text(receipt, fingerprint + "\n", replace=True)
    return result | {"remote_contacted": True, "remote_published": True}


def sync_config(vault, config, *, operation="status", dry=False):
    if isinstance(config, dict) and "routes" not in config:
        return sync(vault, config, operation=operation, dry=dry)
    if (not isinstance(config, dict) or set(config) - {"version", "routes", "ssh"} or
            type(config.get("version")) is not int or config["version"] != 1 or not isinstance(config.get("routes"), list) or
            not 1 <= len(config["routes"]) <= 64):
        raise ValueError("同步配置须指定 1–64 个路由")
    results = []
    for route in config["routes"]:
        identifier = route.get("project") if isinstance(route, dict) else None
        try:
            result = (relay(vault, route, config["ssh"], operation=operation, dry=dry) if "ssh" in config
                      else sync(vault, route, operation=operation, dry=dry))
            results.append({"scope": identifier, "result": result})
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            results.append({"scope": identifier, "error": str(error) if isinstance(error, ValueError) else type(error).__name__})
    return {"routes": results, "ok": all("error" not in item for item in results)}
