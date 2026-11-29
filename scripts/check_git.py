"""Check staged Git blobs or an explicit proposed commit list without printing contents."""

import argparse
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import subprocess
import sys
import zipfile


MAX_BYTES = 16 * 1024 * 1024
CREDENTIAL = re.compile(
    rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"
    rb"|(?<![\w-])(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}"
    rb"|sk-proj-[A-Za-z0-9_-]{32,}|sk-[A-Za-z0-9]{32,}|xox[baprs]-[A-Za-z0-9-]{24,}"
    rb"|AKIA[A-Z0-9]{16})(?![\w-])"
    rb"|(?im:^[ \t]*(?:export[ \t]+)?(?:OPENAI_API_KEY|GITHUB_TOKEN|AWS_SECRET_ACCESS_KEY|"
    rb"ACCESS_TOKEN|REFRESH_TOKEN|CLIENT_SECRET|PASSWORD|COOKIE)[ \t]*=[ \t]*[\"']?"
    rb"(?!(?:your_[a-z_]+_here|example_[a-z_]+|replace_me|placeholder)(?:[\"'\s]|$))"
    rb"[A-Za-z0-9/+=_.-]{16,})"
    rb"|(?i:\"(?:access_token|refresh_token|client_secret|password|cookie|private_key)\"\s*:\s*"
    rb"\"[A-Za-z0-9/+=_.-]{16,})"
)
CONVERSATIONS = re.compile(r"conversations(?:[-_]\d+)?\.json", re.I)


def git(root, *args, data=None, exits=(0,)):
    result = subprocess.run(["git", *args], cwd=root, input=data, capture_output=True, check=False)
    if result.returncode not in exits:
        raise ValueError("Git 检查失败，确认工作区和索引可读取")
    return result.stdout


def names(raw):
    return [os.fsdecode(item) for item in raw.split(b"\0") if item]


def proposed_paths(root, manifest):
    entries = (root / manifest).read_text(encoding="utf-8").splitlines()
    paths = [entry for entry in entries if entry and not entry.startswith("#")]
    for name in paths:
        path = PurePosixPath(name)
        if (not name.strip() or path.is_absolute() or PureWindowsPath(name).drive or "\\" in name
                or "\x00" in name or path.as_posix() != name
                or ".." in path.parts or ".git" in path.parts):
            raise ValueError("待提交清单包含无效的仓库相对路径")
    if len(set(paths)) != len(paths):
        raise ValueError("待提交清单存在重复路径")
    return paths


def staged_entries(root):
    paths = names(git(root, "diff", "--cached", "--name-only", "--no-renames", "--diff-filter=ACMRTUXB", "-z"))
    entries = {}
    for row in git(root, "ls-files", "--stage", "-z").split(b"\0"):
        if not row:
            continue
        info, name = row.split(b"\t", 1)
        mode, blob, stage = info.decode("ascii").split()
        if stage == "0":
            entries[os.fsdecode(name)] = mode, blob
    return paths, entries


def candidate_bytes(root, name, entries):
    if entries is not None:
        mode, blob = entries.get(name, ("", ""))
        if mode not in {"100644", "100755"}:
            raise ValueError("索引中不是普通文件")
        if int(git(root, "cat-file", "-s", blob)) > MAX_BYTES:
            raise ValueError("文件超过检查上限")
        return git(root, "cat-file", "blob", blob)
    path = root / name
    if path.resolve() != path or not path.is_file():
        raise ValueError("工作区路径不存在或不是普通文件")
    if path.stat().st_size > MAX_BYTES:
        raise ValueError("文件超过检查上限")
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("文件超过检查上限")
    return data


def content_issue(name, data):
    if CREDENTIAL.search(data):
        return "内容匹配凭据或私钥模式"
    if data.startswith(b"SQLite format 3\0"):
        return "文件内容是 SQLite 数据库"
    if data.startswith(b"PK\x03\x04"):
        with zipfile.ZipFile(BytesIO(data)) as archive:
            if any(CONVERSATIONS.fullmatch(PurePosixPath(path).name) or
                   PurePosixPath(path).name.lower() == "chat.html" for path in archive.namelist()):
                return "ZIP 包含个人会话导出成员"
    if name.lower().endswith(".json"):
        try:
            payload = json.loads(data)
        except (ValueError, RecursionError):
            return None
        if isinstance(payload, dict) and payload.get("format") in (
            "personalcontext.backup", "personalcontext.exchange"
        ):
            return "PersonalContext 私有备份或交换数据"
        if isinstance(payload, dict) and payload.get("schema") == 1:
            events = payload.get("events")
            if isinstance(events, list) and any(
                isinstance(event, dict) and {"summary", "sources", "confirmation", "sensitivity"}.issubset(event)
                for event in events
            ):
                return "JSON 包含 PersonalContext 审核材料"
            if {"kind", "root", "records"}.issubset(payload) and isinstance(payload["records"], list):
                return "JSON 包含 PersonalContext 来源清单"
        rows = payload.get("conversations", [payload]) if isinstance(payload, dict) else payload
        if isinstance(rows, list) and any(
            isinstance(row, dict) and "mapping" in row and ("id" in row or "conversation_id" in row)
            for row in rows
        ):
            return "JSON 包含会话导出结构"
    return None


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--files-from", type=Path, help="检查明确列出的工作区文件，默认检查 Git 索引")
    parser.add_argument("--require-complete", action="store_true", help="要求清单覆盖当前可提交文件")
    args = parser.parse_args(argv)
    try:
        root = Path(os.fsdecode(git(Path.cwd(), "rev-parse", "--show-toplevel").rstrip(b"\r\n"))).resolve()
        if args.files_from:
            paths, entries = proposed_paths(root, args.files_from), None
            if args.require_complete:
                visible = set(names(git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z")))
                if visible != set(paths):
                    print(f"待提交清单不匹配，遗漏 {len(visible - set(paths))} 项，额外 {len(set(paths) - visible)} 项",
                          file=sys.stderr)
                    return 1
        else:
            paths, entries = staged_entries(root)
        ignored = set(names(git(root, "check-ignore", "--no-index", "--stdin", "-z",
                                data=b"".join(os.fsencode(path) + b"\0" for path in paths), exits=(0, 1))))
        rejected = 0
        for name in paths:
            path_contains_credential = CREDENTIAL.search(os.fsencode(name))
            try:
                if path_contains_credential:
                    reason = "路径匹配凭据模式"
                elif name in ignored:
                    reason = "路径匹配 Git 忽略规则"
                else:
                    reason = content_issue(name, candidate_bytes(root, name, entries))
            except zipfile.BadZipFile:
                reason = "ZIP 无法检查"
            except (OSError, ValueError):
                reason = "非普通文件、读取失败或文件超过检查上限"
            if reason:
                label = "<敏感文件名>" if path_contains_credential else repr(name)
                print(f"{label} — {reason}", file=sys.stderr)
                rejected += 1
        if rejected:
            print(f"Git 检查拒绝 {rejected} 项", file=sys.stderr)
            return 1
        print(f"Git 检查通过，已检查 {len(paths)} 项")
        return 0
    except (OSError, ValueError):
        print("Git 检查无法读取仓库、索引或待提交清单", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
