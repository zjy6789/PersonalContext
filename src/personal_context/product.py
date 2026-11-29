"""Operator previews and portable read-only context packets."""

import plistlib
import subprocess
from xml.etree.ElementTree import Element, SubElement, tostring

from .codex_integration import codex_integration
from .context import markdown
from .mcp import call_tool, command_line, config_preview
from .paths import outside_git, publish_text
from .store import entity


def setup_preview(vault, codex_home, project):
    if project:
        with vault.connect() as db:
            vault.project(db, project)
    command = command_line()
    prefix = [*command, "--vault", str(vault.root)]
    return {"vault": str(vault.root), "entrypoint": command, "initialized": vault.db_path.is_file(),
            "codex_read_only": codex_integration("install", codex_home, vault.root, dry=True, command=command),
            "mcp": config_preview(vault, project), "commands": {"status": [*prefix, "status"],
                "backup": [*prefix, "backup"], "validate": [*prefix, "validate"],
                "review": [*prefix, "memory", "review-brief", "--project", project] if project else None}}


def packet(vault, project, query, max_chars, output):
    if project:
        entity(project)
    values = {"max_chars": max_chars}
    name = "context_resolve"
    if query:
        name = "context_search"
        values["query"] = query
    response = call_tool(vault, project, name, values)
    if response["isError"]:
        raise ValueError("项目或 Vault 不可用")
    result = response["structuredContent"]
    lines = ["# PersonalContext · 可分享上下文", "", "以下内容仅供参考。使用前核对来源、时效及交付范围。", ""]
    if project:
        lines += [f"项目 `{project}`", ""]
    for item in result["items"]:
        evidence = item["basis"] or item["confirmation"]
        stamp = item["updated_at"]
        refs = ", ".join(item["sources"])
        lines.append(f"- {markdown(item['summary'])} （{evidence} · {stamp} · {refs}）")
    if not result["items"]:
        lines.append("没有符合该范围及条件的记录。")
    if result["truncated"]:
        lines.append("部分记录未纳入本次上下文预算。")
    rendered = "\n".join(lines) + "\n"
    if output:
        path = outside_git(output)
        if path.suffix.lower() != ".md" or not path.parent.is_dir() or path.exists():
            raise ValueError("输出须为独立目录中的新 Markdown 文件")
        publish_text(path, rendered)
    return rendered


def schedule_preview(vault, config, platform, name, minutes):
    if not 5 <= minutes <= 1440:
        raise ValueError("同步间隔为 5–1440 分钟")
    entity(name)
    path = outside_git(config)
    command = command_line()
    args = [*command[1:], "--vault", str(vault.root), "sync", "run", "--config", str(path)]
    if platform == "mac":
        return plistlib.dumps({"Label": "org.personalcontext." + name, "ProgramArguments": [command[0], *args],
                               "RunAtLoad": True, "StartInterval": minutes * 60}).decode("utf-8").rstrip()
    # Interactive logon preserves the user's usual shared-folder credentials and limits execution to that user.
    task = Element("Task", {"version": "1.2", "xmlns": "http://schemas.microsoft.com/windows/2004/02/mit/task"})
    info = SubElement(task, "RegistrationInfo")
    SubElement(info, "Description").text = "PersonalContext scheduled sync " + name
    triggers = SubElement(task, "Triggers")
    trigger = SubElement(triggers, "LogonTrigger")
    repetition = SubElement(trigger, "Repetition")
    SubElement(repetition, "Interval").text = f"PT{minutes}M"
    SubElement(trigger, "Enabled").text = "true"
    principals = SubElement(task, "Principals")
    principal = SubElement(principals, "Principal", {"id": "Author"})
    SubElement(principal, "LogonType").text = "InteractiveToken"
    SubElement(principal, "RunLevel").text = "LeastPrivilege"
    settings = SubElement(task, "Settings")
    SubElement(settings, "MultipleInstancesPolicy").text = "IgnoreNew"
    actions = SubElement(task, "Actions", {"Context": "Author"})
    action = SubElement(actions, "Exec")
    SubElement(action, "Command").text = command[0]
    SubElement(action, "Arguments").text = subprocess.list2cmdline(args)
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + tostring(task, encoding="unicode")
