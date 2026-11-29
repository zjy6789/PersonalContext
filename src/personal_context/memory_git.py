"""Pair Git baselines and commit evidence from the same Codex tool call."""

from pathlib import Path
import re
import shlex

from .collect import ID, git_output, safe_label, source_path
from .memory import GIT_ID, checkpoint, find_project, hook_project, new_event, save_candidate
from .store import digest, now


BASELINES = """CREATE TABLE IF NOT EXISTS memory_git_baselines(
    key TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects(id), repository TEXT NOT NULL,
    command TEXT NOT NULL, head TEXT, captured TEXT NOT NULL)"""
GIT_SUCCESS = re.compile(r"(?m)^\[[^\]\r\n]+ ([0-9a-f]{4,64})\] [^\r\n]+$")
EXIT_STATUS = re.compile(r"(?im)^(?:process exited with code|exit code)\s*:?\s*(-?\d+)\s*$")


def git_command(command):
    # Do not infer causation from scripts, redirected output, command substitution,
    # pipelines, cwd changes or multiple commit commands.
    if not isinstance(command, str) or len(command) > 8000 or any(x in command for x in "\n\r`$<>;|()\\"):
        return False
    tokens = shlex.shlex(command, posix=True, punctuation_chars="&")
    tokens.whitespace_split = True
    tokens.commenters = ""
    words = []
    count = 0
    for token in [*tokens, "&&"]:
        if token and set(token) == {"&"} and token != "&&":
            return False
        if token != "&&":
            words.append(token)
            continue
        if len(words) < 2 or words[0] != "git" or words[1] not in {"add", "commit", "diff", "status", "log", "rev-parse"}:
            return False
        if words[1] == "commit":
            count += 1
            if not any(arg in {"-m", "--message"} or arg.startswith("--message=") for arg in words[2:]):
                return False
        words.clear()
    return count == 1


def git_location(root):
    paths = git_output(root, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir", timeout=1)
    fields = paths.splitlines() if paths else []
    if len(fields) != 2 or Path(fields[0]).resolve() != root or not Path(fields[1]).is_absolute():
        return None
    common = Path(fields[1]).resolve(strict=True)
    identity = digest("git-common-dir", str(common))
    head = git_output(root, "rev-parse", "--verify", "HEAD", timeout=1)
    if head is not None and not GIT_ID.fullmatch(head):
        return None
    return identity, head


def tool_commit_output(response):
    if isinstance(response, str):
        output = response
        statuses = EXIT_STATUS.findall(output)
        if statuses and (len(statuses) != 1 or statuses[0] != "0"):
            return None
    elif isinstance(response, dict):
        status = response.get("exit_code", response.get("exitCode"))
        output = response.get("output", response.get("text", ""))
        if type(status) is not int or status != 0 or not isinstance(output, str):
            return None
    else:
        return None
    hits = GIT_SUCCESS.findall(output)
    return hits[0] if len(hits) == 1 else None


def git_hook(payload, path, device, project_root, *, share_verified=False, scope=None, authorized=None, on_saved=None):
    if not isinstance(payload, dict) or payload.get("hook_event_name") not in {"PreToolUse", "PostToolUse"}:
        return {"status": "skipped", "reason": "not_git_tool_event"}
    params = payload.get("tool_input")
    if payload.get("tool_name") != "Bash" or not isinstance(params, dict) or not git_command(params.get("command")):
        return {"status": "skipped", "reason": "not_supported_git_commit"}
    tool = payload.get("tool_use_id")
    if not isinstance(tool, str) or not ID.fullmatch(tool) or not safe_label(tool):
        raise ValueError("缺少工具调用 ID")
    vault, root, cwd = scope if scope is not None else hook_project(payload, path, device, project_root)
    if vault is None:
        return {"status": "skipped", "reason": "outside_pilot_project"}
    workdir = params.get("workdir", params.get("cwd", str(cwd)))
    if not isinstance(workdir, str) or not Path(workdir).is_absolute() or source_path(workdir) != root:
        return {"status": "skipped", "reason": "unsupported_command_directory"}
    location = git_location(root)
    if location is None:
        return {"status": "skipped", "reason": "not_registered_git_root"}
    repository, head = location
    session, turn = payload["session_id"], payload["turn_id"]
    signature = digest(params["command"], str(root))
    key = digest(str(root), session, turn, tool)
    with vault.connect(write=True, timeout=0.25) as db:
        project = find_project(db, device, root)
        if not project or find_project(db, device, cwd) != project:
            return {"status": "skipped", "reason": "no_verified_project"}
        if authorized is not None and not authorized(db):
            return {"status": "disabled", "reason": "project_policy_changed"}
        db.execute(BASELINES)
        db.execute("DELETE FROM memory_git_baselines WHERE julianday('now')-julianday(captured)>1")
        if payload["hook_event_name"] == "PreToolUse":
            db.execute("INSERT OR IGNORE INTO memory_git_baselines VALUES (?,?,?,?,?,?)",
                       (key, project, repository, signature, head, now()))
            return {"status": "baselined", "project_id": project}
        prior = db.execute("SELECT * FROM memory_git_baselines WHERE key=?", (key,)).fetchone()
        if not prior or (prior["project"], prior["repository"], prior["command"]) != (project, repository, signature):
            return {"status": "skipped", "reason": "no_matching_git_baseline"}
        db.execute("DELETE FROM memory_git_baselines WHERE key=?", (key,))
        if head is None or prior["head"] == head:
            return {"status": "skipped", "reason": "no_new_head"}
        record = checkpoint(root, head)
        if not record:
            return {"status": "skipped", "reason": "unverified_git_object"}
        before = prior["head"]
        parents = record["parents"].split()
        own_hash = tool_commit_output(payload.get("tool_response"))
        full_hash = git_output(root, "rev-parse", "--verify", own_hash + "^{commit}", timeout=1) if own_hash else None
        attributed = full_hash == head and (parents[:1] == [before] if before else not parents)
        source = f"review: Codex Git tool {tool}" if attributed else "review: Git HEAD observed; session attribution unverified"
        event = new_event(project, session if attributed else None, [source, f"review: Codex tool turn {turn}"])
        result = save_candidate(vault, db, {"kind": "git_commit"}, record, event, device, root,
                                share_verified, repository=repository, attributed=attributed)
        if on_saved is not None:
            on_saved(db, result)
    return {"status": "processed", "project_id": project, "events": [result], "attributed": attributed}
