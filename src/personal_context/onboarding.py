"""Choose a project onboarding action without changing any registration or policy."""

import os
from pathlib import Path
import sqlite3

from .collect import source_path
from .memory_lifecycle import config, verified_location
from .store import Vault


WORK = ("substantive", "routine", "temporary", "test")
MAX_MAINTENANCE_VAULTS = 8
TEMP_NAMES = {"tmp", "temp", "scratch", "test", "tests", "test-project", "fixtures", "临时", "测试工程"}
UNAVAILABLE = {"action": "none", "reason": "vault_unavailable", "maintenance": "unknown"}


def temporary(path):
    candidates = [os.getenv(key) for key in ("TMPDIR", "TEMP", "TMP")]
    candidates += ([str(Path.home() / "AppData/Local/Temp")] if os.name == "nt"
                   else ["/tmp", "/var/tmp", "/private/var/folders"])
    return any(path.is_relative_to(Path(candidate).resolve()) for candidate in candidates
               if candidate and Path(candidate).is_absolute()) or any(part.casefold() in TEMP_NAMES
                                                                      for part in path.parts)


def binding(vault, db, project, cwd):
    current = config(db, project)
    if not current:
        return None
    if current["vault_root"] != str(vault.root):
        return "binding_mismatch"
    root = Path(current["root"])
    if not cwd.is_relative_to(root) or not verified_location(db, project, current["device"], root, cwd):
        return "binding_mismatch"
    return current["mode"]


def advice(vault, db, cwd, resolved, work, maintenance_vaults):
    status, method, project, _ = resolved

    def result(reason, maintenance="unknown", action="none"):
        return {"action": action, "reason": reason, "maintenance": maintenance}

    if status == "ambiguous" or method not in {"path", "unregistered"}:
        return result("ambiguous" if status == "ambiguous" else "unverified_location")
    path = source_path(cwd)
    if work in {"temporary", "test"}:
        return result(work)
    if not project:
        if work != "substantive":
            return result("routine")
        if temporary(path):
            return result("temporary")
        return result("unregistered", "not_configured", "ask_register")

    modes = {binding(vault, db, project, path)} - {None}
    if modes == {"enabled"}:
        return result("enabled", "enabled")
    visited = {vault.root}
    for location in maintenance_vaults:
        try:
            other = Vault(location)
            if other.root in visited:
                continue
            visited.add(other.root)
            with other.connect() as other_db:
                mode = binding(other, other_db, project, path)
        except (OSError, sqlite3.Error, RuntimeError, ValueError):
            return result("maintenance_vault_unavailable")
        if mode:
            modes.add(mode)
    if len(modes) > 1:
        return result("maintenance_conflict")
    if modes:
        mode = modes.pop()
        return result("disabled_by_operator" if mode == "off" else mode, mode)
    if work != "substantive":
        return result("routine", "not_configured")
    if temporary(path):
        return result("temporary", "not_configured")
    return result("registered", "not_configured", "ask_enable")
