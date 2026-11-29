"""PersonalContext command line."""

import argparse
from collections import Counter
import datetime as dt
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sqlite3
import sys
from zoneinfo import ZoneInfoNotFoundError

from . import __version__, features
from .agent_context import DEFAULT_BUDGET, agent_context
from .backup import create_backup, list_backups, restore_backup
from .collect import collect, git_identity, source_path
from .context_access import access_policy
from .codex_integration import codex_integration
from .context import AUDIENCES, context, export
from .exchange import export_exchange, import_exchange
from .history import history_status, import_history, inspect_history_diagnostics, list_history, stage_history_summary
from .history_knowledge import discovery_plan, history_review, stage_extraction
from .history_merge import merge_history
from .mcp import config_preview as mcp_config, serve as mcp_serve
from .memory import list_rejections, read_rejections, run_stop
from .memory_lifecycle import (
    MODES, candidate_line, clean_drafts, memory_status, policy, recover, run_lifecycle, setup_preview, transition_policy,
    submit as submit_memory,
)
from .memory_review import APPROVAL_BASES, DISPOSITIONS, apply_reviews, candidates, review_brief
from .onboarding import WORK
from .product import packet, schedule_preview, setup_preview as product_preview
from .quality import BASIS, STATES, exchange_claims, latest_reviews, review_event, review_history
from .remote import probe, remote_collect
from .store import COLLECTION_KINDS, SECTIONS, SENSITIVITY, STATUS, Vault, check_database, now, packed, platform_path
from .sync import keygen as sync_keygen, sync_config


def default_vault():
    return os.environ.get("PCTX_VAULT") or str(Path.home() / "Documents" / "PersonalContextVault")


def add_commands(parser, dest):
    return parser.add_subparsers(dest=dest, required=True)


def dry_flag(parser):
    parser.add_argument("--dry-run", action="store_true")


def parser():
    root = argparse.ArgumentParser(prog="pctx")
    root.add_argument("--vault", default=default_vault())
    root.add_argument("--version", action="version", version=__version__)
    top = add_commands(root, "command")

    init = top.add_parser("init")
    init.add_argument("--timezone", default="UTC")
    dry_flag(init)
    for name in ("doctor", "status", "validate"):
        top.add_parser(name)

    mcp = add_commands(top.add_parser("mcp"), "action")
    for action in ("serve", "config"):
        connector = mcp.add_parser(action)
        scope = connector.add_mutually_exclusive_group(required=True)
        scope.add_argument("--project")
        scope.add_argument("--global-only", action="store_true")

    sync_group = add_commands(top.add_parser("sync"), "action")
    sync_group.add_parser("keygen").add_argument("path")
    for action in ("run", "push", "pull", "status"):
        command = sync_group.add_parser(action)
        command.add_argument("--config", required=True)
        if action != "status":
            dry_flag(command)
    task = sync_group.add_parser("schedule-preview")
    task.add_argument("--config", required=True)
    task.add_argument("--platform", required=True, choices=("mac", "windows"))
    task.add_argument("--name", required=True)
    task.add_argument("--minutes", type=int, default=15)

    configure = top.add_parser("setup-preview")
    configure.add_argument("--project")
    configure.add_argument("--codex-home", default=os.environ.get("CODEX_HOME") or str(Path.home() / ".codex"))
    portable = top.add_parser("client-packet", help="生成供已授权客户端接收的 share Markdown")
    portable_scope = portable.add_mutually_exclusive_group(required=True)
    portable_scope.add_argument("--project")
    portable_scope.add_argument("--global-only", action="store_true")
    portable.add_argument("--query")
    portable.add_argument("--max-chars", type=int, default=DEFAULT_BUDGET)
    portable.add_argument("--output")

    backup = top.add_parser("backup")
    backup.add_argument("action", nargs="?", choices=("create", "list"), default="create")
    backup.add_argument("--directory")
    restore = top.add_parser("restore")
    restore.add_argument("backup")
    restore.add_argument("--to", required=True)
    dry_flag(restore)
    exchange = top.add_parser("export")
    exchange.add_argument("--output", required=True)
    exchange.add_argument("--project")
    exchange.add_argument("--audience", choices=AUDIENCES, default="share")
    exchange.add_argument("--project-only", action="store_true", help="只交接指定项目的已核验知识与项目来源")
    exchange.add_argument("--since-package", help="只包含与已交接基准包相比新增或有变化的事件")

    device = add_commands(top.add_parser("device"), "action")
    device.add_parser("list")
    add = device.add_parser("register")
    add.add_argument("id")
    add.add_argument("--os", choices=("darwin", "linux", "windows"), required=True)
    add.add_argument("--ssh")
    add.add_argument("--launcher", choices=("posix", "windows-py", "windows-python"))
    add.add_argument("--status", default="unknown", choices=("unknown", "online", "offline", "unverified", "out-of-scope"))
    dry_flag(add)
    scope = device.add_parser("scope")
    scope.add_argument("id")
    scope.add_argument("kind", choices=sorted(COLLECTION_KINDS))
    scope.add_argument("path")
    dry_flag(scope)
    check = device.add_parser("check")
    check.add_argument("id")
    check.add_argument("--timeout", type=int, default=15)
    dry_flag(check)

    project = add_commands(top.add_parser("project"), "action")
    project.add_parser("list")
    show = project.add_parser("show")
    show.add_argument("id")
    add = project.add_parser("register")
    add.add_argument("id")
    add.add_argument("--title", required=True)
    add.add_argument("--category", default="general")
    add.add_argument("--status", default="unknown")
    add.add_argument("--alias", action="append", default=[])
    dry_flag(add)
    loc = project.add_parser("locate")
    loc.add_argument("id")
    loc.add_argument("--device", required=True)
    loc.add_argument("path")
    loc.add_argument("--git", default="")
    loc.add_argument("--detect-git", action="store_true")
    dry_flag(loc)
    detect = project.add_parser("detect")
    detect.add_argument("--id")
    detect.add_argument("--device")
    detect.add_argument("--path", default=str(Path.cwd()))
    detect.add_argument("--git", default="")

    imports = add_commands(top.add_parser("import"), "action")
    for name in (*COLLECTION_KINDS, "manifest", "summary"):
        sub = imports.add_parser(name)
        sub.add_argument("path")
        sub.add_argument("--device", required=True)
        dry_flag(sub)
        if name != "summary":
            sub.add_argument("--project")
        if name in COLLECTION_KINDS:
            sub.add_argument("--remote", action="store_true")
            sub.add_argument("--timeout", type=int, default=40)
            sub.add_argument("--limit", type=int, default=2000)
            sub.add_argument("--depth", type=int, default=4)
    exchange_import = imports.add_parser("exchange")
    exchange_import.add_argument("path")
    exchange_import.add_argument("--device", required=True)
    exchange_import.add_argument("--expect-project", help="验证导入包仅包含该稳定项目 ID")
    exchange_import.add_argument("--dry-run", "--preview", dest="dry_run", action="store_true")
    history_import = imports.add_parser("chatgpt-history")
    history_import.add_argument("path")
    history_import.add_argument("--device", required=True)
    history_import.add_argument("--project")
    history_import.add_argument("--batch-size", type=int, default=100)
    history_import.add_argument("--resume", action="store_true", help="按源文件版本续跑，跳过已完成分片")
    dry_flag(history_import)
    history = add_commands(top.add_parser("history"), "action")
    inspect = history.add_parser("inspect")
    inspect.add_argument("path")
    inspect.add_argument("--diagnostics", action="store_true", help="只读统计分片错误和会话树异常")
    ls_history = history.add_parser("list")
    ls_history.add_argument("--project")
    ls_history.add_argument("--conversation")
    ls_history.add_argument("--limit", type=int, default=100)
    history.add_parser("status").add_argument("--project")
    stage = history.add_parser("stage-summary", help="将选定会话的短摘要暂存为本地待复核知识")
    for field in ("device", "project", "conversation", "topic", "summary"):
        stage.add_argument("--" + field, required=True)
    dry_flag(stage)
    discovery = history.add_parser("discovery-plan", help="对已索引的项目历史生成有限候选批次")
    discovery.add_argument("path")
    discovery.add_argument("--project", required=True)
    discovery.add_argument("--limit", type=int, default=15)
    discovery.add_argument("--after", help="同一源快照上一批的 next_cursor")
    discovery.add_argument("--include-excerpts", action="store_true")
    extraction = history.add_parser("stage-extraction", help="校验并暂存带消息引用的候选包")
    extraction.add_argument("path")
    extraction.add_argument("--project", required=True)
    extraction.add_argument("--device", required=True)
    extraction.add_argument("--source", required=True, help="候选所引用的已索引原始导出路径")
    dry_flag(extraction)
    history_queue = history.add_parser("review-queue", help="查看待审记录或追溯历史事件的消息来源")
    history_queue.add_argument("--project", required=True)
    history_queue.add_argument("--limit", type=int, default=20)
    history_queue.add_argument("--event")
    merge = history.add_parser("merge", help="预检或接纳明确批准的历史候选及所引用的会话")
    merge.add_argument("decisions")
    for flag in ("staging-vault", "source", "intake", "device"):
        merge.add_argument("--" + flag, required=True)
    merge.add_argument("--apply", action="store_true", help="使用同一预检回执执行写入")
    merge.add_argument("--expect")

    scan = top.add_parser("collect")
    scan.add_argument("kind", choices=sorted(COLLECTION_KINDS))
    scan.add_argument("path")
    scan.add_argument("--limit", type=int, default=2000)
    scan.add_argument("--depth", type=int, default=4)

    source = add_commands(top.add_parser("source"), "action")
    listing = source.add_parser("list")
    listing.add_argument("--project")
    listing.add_argument("--kind", choices=sorted(COLLECTION_KINDS.values()))
    listing.add_argument("--device")
    listing.add_argument("--match")
    listing.add_argument("--limit", default=40, type=int, choices=range(1, 1001), metavar="1–1000")
    show = source.add_parser("show")
    show.add_argument("id")

    context_tools = add_commands(top.add_parser("context"), "action")
    build = context_tools.add_parser("build")
    build.add_argument("project", nargs="?")
    build.add_argument("--project", dest="project_option")
    build.add_argument("--mode", choices=("brief", "detail"), default="brief")
    build.add_argument("--audience", choices=AUDIENCES, default="share")
    build.add_argument("--max-chars", type=int, default=8000)
    build.add_argument("--output")
    build.add_argument("--replace", action="store_true")
    dry_flag(build)

    for action in ("resolve", "search"):
        query = context_tools.add_parser(action)
        if action == "search":
            query.add_argument("--query", required=True)
        else:
            query.add_argument("--onboarding", choices=WORK, help="为本次工作给出只读的项目接入建议")
            query.add_argument("--maintenance-vault", action="append", default=[], help="操作者指定的独立维护库")
        query.add_argument("--cwd", default=str(Path.cwd()))
        query.add_argument("--project")
        query.add_argument("--device")
        query.add_argument("--audience", choices=("share", "project"), default="share")
        query.add_argument("--max-chars", type=int, default=DEFAULT_BUDGET)
        query.add_argument("--known-context")

    access = context_tools.add_parser("access", help="管理项目范围读取授权")
    access.add_argument("operation", choices=("grant", "revoke"))
    access.add_argument("--project", required=True)
    access.add_argument("--device", required=True)
    access.add_argument("--project-root", required=True)
    access.add_argument("--client", required=True)
    access.add_argument("--workspace", required=True)
    access.add_argument("--event", help="仅授权指定事件，五分钟后自动失效")
    access.add_argument("--expect")
    dry_flag(access)

    integrations = add_commands(top.add_parser("integration"), "client")
    codex = add_commands(integrations.add_parser("codex"), "action")
    for action in ("status", "install", "uninstall"):
        manage = codex.add_parser(action)
        manage.add_argument("--codex-home", default=os.environ.get("CODEX_HOME") or str(Path.home() / ".codex"))
        manage.add_argument("--launcher", help="全局指导中的稳定 CLI 绝对路径")
        manage.add_argument("--maintenance-vault", action="append", default=[], help="由操作者批准的独立维护库")
        if action != "status":
            dry_flag(manage)
            manage.add_argument("--expect")

    memory = add_commands(top.add_parser("memory"), "action")
    for action in ("stop", "git-hook"):
        hook = memory.add_parser(action, help="合成试验 Vault 的 Codex Hook 入口")
        hook.add_argument("--pilot-vault", required=True)
        hook.add_argument("--project-root", required=True)
        hook.add_argument("--device", required=True)
        hook.add_argument("--share-verified", action="store_true", help="允许分享程序核验的 Git 检查点")
        hook.add_argument("--report", action="store_true", help="仅在演练时输出诊断")
    rejections = memory.add_parser("rejections", help="只读查看校验拒绝记录").add_mutually_exclusive_group(required=True)
    rejections.add_argument("--pilot-vault")
    rejections.add_argument("--project")
    for action in ("lifecycle", "policy", "preview"):
        entry = memory.add_parser(action)
        entry.add_argument("--project", required=True)
        entry.add_argument("--project-root", required=True)
        entry.add_argument("--device", required=True)
        if action in {"lifecycle", "preview"}:
            entry.add_argument("--launcher", required=True)
        if action in {"policy", "preview"}:
            entry.add_argument("--share-git", action="store_true")
        if action == "policy":
            entry.add_argument("--mode", choices=MODES, required=True)
            entry.add_argument("--expect")
            dry_flag(entry)
        if action == "lifecycle":
            entry.add_argument("--report", action="store_true")
    memory.add_parser("draft").add_argument("--candidates", required=True)
    submit = memory.add_parser("submit", help="从标准输入接收通用候选，留在本机待审")
    submit.add_argument("--project", required=True)
    submit.add_argument("--device", required=True)
    submit.add_argument("--project-root", required=True)
    submit.add_argument("--cwd", required=True)
    submit.add_argument("--client", required=True)
    dry_flag(submit)
    for action in ("status", "recover", "queue", "review-brief", "pause", "resume", "discard-retired-drafts"):
        entry = memory.add_parser(action)
        entry.add_argument("--project", required=True)
        if action in {"status", "queue"}:
            entry.add_argument("--limit", type=int, default=20)
        if action == "review-brief":
            entry.add_argument("--limit", type=int, default=8)
        if action == "queue":
            entry.add_argument("--status", choices=(*DISPOSITIONS, "all"), default="pending")
        if action in {"pause", "resume", "discard-retired-drafts"}:
            dry_flag(entry)
    for action in ("approve", "reject", "withdraw"):
        entry = memory.add_parser(action)
        entry.add_argument("--project", required=True)
        entry.add_argument("ids", nargs="+")
        entry.add_argument("--note", required=True)
        if action == "approve":
            entry.add_argument("--basis", choices=APPROVAL_BASES, required=True)
            entry.add_argument("--source", action="append", required=True)
            entry.add_argument("--resolve-conflict", action="store_true")
            entry.add_argument("--project-context", action="store_true", help="在独立客户端授权下允许此审核版进入项目上下文")
        dry_flag(entry)

    event = add_commands(top.add_parser("event"), "action")
    add = event.add_parser("add")
    add.add_argument("--device", required=True)
    add.add_argument("--project")
    add.add_argument("--session-id")
    add.add_argument("--type", choices=SECTIONS, required=True)
    add.add_argument("--summary", required=True)
    add.add_argument("--timestamp", required=True)
    add.add_argument("--slot")
    add.add_argument("--source", action="append", required=True)
    add.add_argument("--confirmation", choices=sorted(STATUS), required=True)
    add.add_argument("--sensitivity", choices=sorted(SENSITIVITY), default="local")
    dry_flag(add)
    ls = event.add_parser("list")
    ls.add_argument("--project")
    ls.add_argument("--status", choices=("pending", "applied", "all"), default="pending")
    apply = event.add_parser("apply")
    apply.add_argument("id")
    dry_flag(apply)
    review = event.add_parser("review")
    review.add_argument("id")
    review.add_argument("--basis", choices=BASIS, required=True)
    review.add_argument("--state", choices=STATES, required=True)
    review.add_argument("--note", required=True)
    review.add_argument("--source", action="append", default=[])
    review.add_argument("--related")
    reviews = event.add_parser("reviews")
    reviews.add_argument("id")
    quality = event.add_parser("quality")
    quality.add_argument("--project")
    return root


def read_json(path, limit):
    source = source_path(path)
    if not source.is_file():
        raise ValueError("JSON 来源须为普通文件")
    with source.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("JSON 输入超出大小上限")
    try:
        return json.loads(data)
    except (UnicodeError, ValueError, RecursionError):
        raise ValueError("无法解析 JSON 输入") from None


def local_location(path):
    return str(source_path(path))


def handle_device(vault, args):
    if args.action == "register":
        launcher = args.launcher or ("windows-py" if args.os == "windows" else "posix")
        return vault.save_device(args.id, args.os, args.ssh, launcher, args.status, args.dry_run)
    if args.action == "scope":
        return vault.set_scope(args.id, args.kind, args.path, args.dry_run)
    with vault.connect() as db:
        if args.action == "list":
            return [dict(row) for row in db.execute("SELECT * FROM devices ORDER BY id")]
        host = dict(vault.device(db, args.id))
    try:
        details = probe(host, args.timeout) if host["target"] else {
            "os": platform.system().lower(), "python": list(sys.version_info[:3]),
        }
    except (OSError, ValueError) as exc:
        if not args.dry_run:
            vault.save_device(host["id"], host["os"], host["target"], host["launcher"], "unverified")
        raise ValueError(str(exc)) from None
    status = "online" if details["os"] == host["os"] else "unverified"
    if not args.dry_run:
        vault.save_device(host["id"], host["os"], host["target"], host["launcher"], status)
    return {"device": args.id, "status": status, **details}


def handle_project(vault, args):
    if args.action == "register":
        return vault.save_project(args.id, args.title, args.category, args.status, args.alias, args.dry_run)
    if args.action == "locate":
        with vault.connect() as db:
            host = vault.device(db, args.device)
        path = args.path if host["target"] else local_location(args.path)
        if args.detect_git and host["target"]:
            raise ValueError("远端位置请提供明确的 Git 身份，或留空")
        git = git_identity(Path(path)) if args.detect_git else args.git
        return vault.save_location(args.id, args.device, path, git, args.dry_run)
    with vault.connect() as db:
        if args.action == "list":
            return [dict(row) | {"aliases": json.loads(row["aliases"])}
                    for row in db.execute("SELECT * FROM projects ORDER BY id")]
        if args.action == "show":
            p = dict(vault.project(db, args.id))
            p["aliases"] = json.loads(p["aliases"])
            p["locations"] = [dict(row) for row in db.execute(
                "SELECT device,path,git FROM locations WHERE project=? ORDER BY device,path", (args.id,)
            )]
            return p
        if args.id:
            return {"match": vault.project(db, args.id)["id"], "method": "explicit", "candidates": []}
        if args.device:
            host = vault.device(db, args.device)
        else:
            hosts = db.execute("SELECT * FROM devices WHERE target IS NULL AND os=?", (platform.system().lower(),)).fetchall()
            if len(hosts) != 1:
                raise ValueError("请用 --device 指定本机设备 ID")
            host = hosts[0]
        path = args.path if host["target"] else local_location(args.path)
        git = args.git
        if not git and not host["target"] and shutil.which("git"):
            git = git_identity(Path(path))
        method, choices = vault.matches(db, host["id"], path, git)
        return {"match": choices[0] if len(choices) == 1 and method in {"path", "git"} else None,
                "method": method, "candidates": choices}


def handle_import(vault, args):
    if args.action == "exchange":
        return import_exchange(vault, read_json(args.path, 64 * 1024 * 1024), args.device, args.dry_run,
                               expected_project=args.expect_project)
    if args.action == "chatgpt-history":
        return import_history(vault, args.path, args.device, args.project, args.batch_size, dry=args.dry_run,
                              resume=args.resume)
    if args.action == "summary":
        data = read_json(args.path, 5 * 1024 * 1024)
        if not isinstance(data, dict) or data.get("schema") != 1 or not isinstance(data.get("events"), list):
            raise ValueError("摘要文件需要 schema=1 和 events 列表")
        return vault.save_events(data["events"], args.device, args.dry_run)
    if args.action == "manifest":
        data = read_json(args.path, 64 * 1024 * 1024)
    else:
        with vault.connect() as db:
            host = dict(vault.device(db, args.device))
            if bool(host["target"]) != args.remote:
                raise ValueError("远端设备请用 --remote 或从已采集的 manifest 导入")
            if args.remote:
                path = str(platform_path(args.path, host["os"]))
                vault.assert_scope(db, args.device, args.action, path)
        data = (remote_collect(host, args.action, path, args.limit, args.depth, args.timeout) if args.remote
                else collect(args.action, args.path, args.limit, args.depth))
    return vault.ingest(data, args.device, args.project, args.dry_run)


def handle_sources(vault, args):
    with vault.connect() as db:
        if args.action == "show":
            if not re.fullmatch(r"pc:[a-f0-9]{12,64}", args.id):
                raise ValueError("请输入来源 ID，至少保留 12 位哈希")
            matches = db.execute("SELECT * FROM assets WHERE id LIKE ? LIMIT 2", (args.id + "%",)).fetchall()
            if len(matches) != 1:
                raise ValueError("来源不存在或前缀不唯一")
            item = dict(matches[0])
            item["observations"] = [dict(row) | {"payload": json.loads(row["payload"])} for row in db.execute(
                "SELECT device,locator,payload,captured_at FROM observations WHERE asset=? ORDER BY captured_at DESC, id",
                (item["id"],)
            )]
            if features.enabled(db):
                portable = db.execute("SELECT package_id FROM exchange_sources WHERE asset=?", (item["id"],)).fetchone()
                if portable:
                    item["exchange_package"] = portable["package_id"]
            return item
        criteria, params = [], []
        if args.project:
            vault.project(db, args.project)
            criteria.append("EXISTS (SELECT 1 FROM asset_projects p WHERE p.asset=a.id AND p.project=?)")
            params.append(args.project)
        for clause, value in (("a.kind=?", args.kind), ("o.device=?", args.device),
                              ("INSTR(LOWER(o.locator),LOWER(?))>0", args.match)):
            if value:
                criteria.append(clause)
                params.append(value)
        where = "WHERE " + " AND ".join(criteria) if criteria else ""
        return [dict(row) for row in db.execute(
            "SELECT a.id,a.kind,o.device,o.locator,MAX(COALESCE(json_extract(o.payload,'$.updated'),'')) AS updated "
            "FROM assets a LEFT JOIN observations o ON o.asset=a.id " + where +
            " GROUP BY a.id, o.device, o.locator ORDER BY updated DESC, a.id, o.locator LIMIT ?", (*params, args.limit)
        )]


def handle_event(vault, args):
    if args.action == "add":
        return vault.save_events([{"project": args.project, "session_id": args.session_id, "kind": args.type,
                                   "slot": args.slot, "summary": args.summary, "timestamp": args.timestamp,
                                   "sources": args.source, "confirmation": args.confirmation,
                                   "sensitivity": args.sensitivity}], args.device, args.dry_run)
    if args.action == "apply":
        return vault.apply_event(args.id, args.dry_run)
    if args.action == "review":
        return review_event(vault, args.id, args.basis, args.state, args.note, args.source, args.related)
    if args.action == "reviews":
        return review_history(vault, args.id)
    with vault.connect() as db:
        reviews, imports = latest_reviews(db), exchange_claims(db)
        if args.action == "quality":
            if args.project:
                vault.project(db, args.project)
            rows = db.execute("SELECT id,confirmation,applied_at FROM events WHERE (? IS NULL OR project=?)",
                              (args.project,args.project)).fetchall()
            selected = {row["id"]: reviews[row["id"]] for row in rows if row["id"] in reviews}
            return {"events": len(rows), "applied": sum(bool(row["applied_at"]) for row in rows),
                    "by_confirmation": dict(Counter(row["confirmation"] for row in rows)),
                    "by_basis": dict(Counter(r["basis"] for r in selected.values())),
                    "by_state": dict(Counter(r["state"] for r in selected.values())),
                    "ungraded": len(rows) - len(selected),
                    "exchange_events": sum(row["id"] in imports for row in rows)}

        where, params = ["1=1"], []
        if args.project:
            vault.project(db, args.project)
            where.append("project=?")
            params.append(args.project)
        if args.status != "all":
            where.append("applied_at IS NULL" if args.status == "pending" else "applied_at IS NOT NULL")
        return [dict(row) | {"sources": json.loads(row["sources"]),
                             "quality": ({k: val for k, val in reviews[row["id"]].items() if k != "sources"}
                                         | {"sources": json.loads(reviews[row["id"]]["sources"])})
                                        if row["id"] in reviews else None,
                             "exchange_claim": row["id"] in imports,
                             "processing_status": "applied" if row["applied_at"] else "pending"}
                for row in db.execute("SELECT * FROM events WHERE " + " AND ".join(where) +
                                      " ORDER BY timestamp DESC,id", params)]


def doctor(vault):
    c = Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex")).expanduser()
    return {"os": platform.system().lower(), "python": platform.python_version(),
            "git": shutil.which("git") is not None, "ssh": shutil.which("ssh") is not None,
            "codex": shutil.which("codex") is not None, "codex_home": str(c),
            "codex_config_present": (c / "config.toml").is_file(), "global_agents_present": (c / "AGENTS.md").is_file(),
            "vault_initialized": vault.db_path.is_file(), "vault_outside_git": True}


def status(vault):
    with vault.connect() as db:
        counts = {row[0]: row[1] for row in db.execute("SELECT kind,COUNT(*) FROM assets GROUP BY kind ORDER BY kind")}
        sources = [dict(row) | {"notes": json.loads(row["notes"])} for row in db.execute(
            "SELECT * FROM sources ORDER BY device,kind,root"
        )]
        gaps = [dict(row) for row in db.execute(
            "SELECT project,summary FROM events WHERE confirmation='missing' AND applied_at IS NOT NULL ORDER BY project,id"
        )]
        return {"assets": counts, "sources": sources, "gaps": gaps,
                "projects": db.execute("SELECT COUNT(*) FROM projects").fetchone()[0],
                "pending_events": db.execute("SELECT COUNT(*) FROM events WHERE applied_at IS NULL").fetchone()[0],
                "applied_events": db.execute("SELECT COUNT(*) FROM events WHERE applied_at IS NOT NULL").fetchone()[0]}


def validate(vault):
    with vault.connect() as db:
        db.execute("BEGIN")
        return check_database(db)


def handle_memory(args):
    if args.action in {"stop", "git-hook"}:
        result = run_stop(sys.stdin.buffer, args.pilot_vault, args.device, args.project_root,
                          share_verified=args.share_verified, git=args.action == "git-hook")
        print(packed(result) if args.report else "{}")
        return
    if args.action == "lifecycle":
        result, output = run_lifecycle(sys.stdin.buffer, args.vault, args.project, args.project_root, args.device,
                                       args.launcher)
        print(packed(result if args.report else output))
        return
    if args.action == "draft":
        print(candidate_line(args.candidates))
        return
    if args.action == "rejections" and args.pilot_vault:
        print(packed(list_rejections(args.pilot_vault)))
        return
    vault = Vault(args.vault)
    if args.action == "rejections":
        result = read_rejections(vault, args.project)
    elif args.action == "preview":
        result = setup_preview(vault, args.project, args.device, args.project_root, args.launcher, args.share_git)
    elif args.action == "policy":
        result = policy(vault, args.project, args.device, args.project_root, args.mode, args.share_git,
                        dry=args.dry_run, expected=args.expect)
    elif args.action == "submit":
        result = submit_memory(sys.stdin.buffer, vault, args.project, args.device, args.project_root, args.cwd,
                               args.client, dry=args.dry_run)
        sys.stdout.buffer.write((packed(result) + "\n").encode("utf-8"))
        return
    elif args.action == "status":
        result = memory_status(vault, args.project, args.limit)
    elif args.action in {"pause", "resume"}:
        result = transition_policy(vault, args.project, "paused" if args.action == "pause" else "enabled",
                                   dry=args.dry_run)
    elif args.action == "recover":
        result = recover(vault, args.project)
    elif args.action == "discard-retired-drafts":
        result = clean_drafts(vault, args.project, dry=args.dry_run)
    elif args.action == "queue":
        result = candidates(vault, args.project, args.status, args.limit)
    elif args.action == "review-brief":
        result = review_brief(vault, args.project, args.limit)
    else:
        result = apply_reviews(vault, args.project, args.ids, args.action, args.note, getattr(args, "basis", None),
                               getattr(args, "source", ()), getattr(args, "resolve_conflict", False), dry=args.dry_run,
                               project_context=getattr(args, "project_context", False))
    print(json.dumps(result, ensure_ascii=False, indent=2))


def main(argv=None, *, codex_launcher=False, memory_launcher=False):
    p = parser()
    args = p.parse_args(argv)
    if codex_launcher and not (args.command == "integration" or
                               args.command == "context" and args.action in {"resolve", "search"}):
        p.error("Codex 入口仅支持 context resolve、context search 和 integration codex")
    if codex_launcher and args.command == "context" and args.audience != "share":
        p.error("Codex 默认启动器仅允许 share，项目范围须由经审核的客户端适配器验证")
    if memory_launcher and not (args.command == "memory" and args.action in {"lifecycle", "draft"}):
        p.error("记忆 Hook 启动器仅支持 lifecycle 和 draft；人工管理使用仓库 CLI")
    try:
        if args.command == "memory":
            handle_memory(args)
            return 0
        if args.command == "restore":
            result = restore_backup(args.backup, args.to, dry=args.dry_run)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.command == "context" and args.action in {"resolve", "search"}:
            result = agent_context(args.vault, args.cwd, project=args.project, device=args.device,
                                   query=getattr(args, "query", None), budget=args.max_chars,
                                   known=args.known_context, audience=args.audience,
                                   work=getattr(args, "onboarding", None),
                                   maintenance_vaults=getattr(args, "maintenance_vault", ()))
            if getattr(args, "onboarding", None):
                sys.stdout.buffer.write((packed(result) + "\n").encode("utf-8"))
            else:
                print(packed(result))
            return 0
        if args.command == "integration":
            result = codex_integration(args.action, args.codex_home, args.vault,
                                       dry=getattr(args, "dry_run", False), expect=getattr(args, "expect", None),
                                       launcher_path=args.launcher, maintenance_vaults=args.maintenance_vault)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return int(result["state"] == "conflict")
        vault = Vault(args.vault)
        if args.command == "mcp":
            if args.action == "serve":
                mcp_serve(vault, args.project, sys.stdin.buffer, sys.stdout.buffer)
                return 0
            result = mcp_config(vault, args.project)
        elif args.command == "sync":
            if args.action == "schedule-preview":
                print(schedule_preview(vault, args.config, args.platform, args.name, args.minutes))
                return 0
            result = (sync_keygen(args.path) if args.action == "keygen" else
                      sync_config(vault, read_json(args.config, 32 * 1024), operation=args.action,
                                  dry=getattr(args, "dry_run", False)))
        elif args.command == "setup-preview":
            result = product_preview(vault, args.codex_home, args.project)
        elif args.command == "client-packet":
            rendered = packet(vault, args.project, args.query, args.max_chars, args.output)
            if not args.output:
                sys.stdout.write(rendered)
                return 0
            result = {"output": args.output, "characters": len(rendered), "audience": "share"}
        elif args.command == "init":
            result = ({"vault": str(vault.root), "dry_run": True} if args.dry_run else vault.initialize(args.timezone))
        elif args.command == "backup":
            action = list_backups if args.action == "list" else create_backup
            result = action(vault, args.directory)
        elif args.command == "export":
            base = read_json(args.since_package, 64 * 1024 * 1024) if args.since_package else None
            if args.since_package and not isinstance(base, dict):
                raise ValueError("增量交接基准须是 Exchange JSON 对象")
            result = export_exchange(vault, args.output, args.project, args.audience, project_only=args.project_only,
                                     baseline=base)
        elif args.command == "history":
            if args.action == "inspect":
                result = (inspect_history_diagnostics(vault, args.path) if args.diagnostics
                          else import_history(vault, args.path, dry=True))
            elif args.action == "list":
                result = list_history(vault, args.project, args.conversation, args.limit)
            elif args.action == "status":
                result = history_status(vault, args.project)
            elif args.action == "stage-summary":
                result = stage_history_summary(vault, args.device, args.project, args.conversation, args.topic,
                                               args.summary, dry=args.dry_run)
            elif args.action == "discovery-plan":
                result = discovery_plan(vault, args.path, args.project, args.limit,
                                        include_excerpts=args.include_excerpts, after=args.after)
            elif args.action == "stage-extraction":
                result = stage_extraction(vault, args.device, args.project, read_json(args.path, 5 * 1024 * 1024),
                                          args.source, dry=args.dry_run)
            elif args.action == "merge":
                result = merge_history(vault, Vault(args.staging_vault), args.source, args.intake, args.device,
                                       read_json(args.decisions, 256 * 1024), dry=not args.apply, expect=args.expect)
            else:
                result = history_review(vault, args.project, args.limit, event_id=args.event)
        elif args.command == "context":
            if args.action == "access":
                result = access_policy(vault, args.project, args.device, args.project_root, args.client, args.workspace,
                                       revoke=args.operation == "revoke", dry=args.dry_run, expect=args.expect,
                                       event_id=args.event)
            else:
                if bool(args.project) == bool(args.project_option):
                    raise ValueError("请用位置参数或 --project 指定且只指定一个项目")
                output = context(vault, args.project or args.project_option, args.mode, args.audience, args.max_chars)
                if not args.output:
                    sys.stdout.write(output)
                    return 0
                result = ({"output": args.output, "characters": len(output), "dry_run": True} if args.dry_run
                          else export(vault, output, args.output, args.replace))
        elif args.command == "collect":
            result = collect(args.kind, args.path, args.limit, args.depth)
        else:
            handlers = {"device": handle_device, "project": handle_project, "import": handle_import,
                        "source": handle_sources, "event": handle_event}
            result = handlers[args.command](vault, args) if args.command in handlers else {
                "doctor": doctor, "status": status, "validate": validate,
            }[args.command](vault)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return int(args.command in {"sync", "validate"} and not result.get("ok", True))
    except (OSError, sqlite3.Error, TimeoutError, ValueError, TypeError, KeyError, RecursionError, ZoneInfoNotFoundError) as exc:
        print(f"pctx: {exc}", file=sys.stderr)
        return 2
