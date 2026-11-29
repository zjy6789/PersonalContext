"""Filesystem boundaries for Vaults and generated private artifacts."""

import os
from pathlib import Path
import tempfile

from .collect import linked


def working_tree(path):
    for candidate in (path, *path.parents):
        if os.path.lexists(candidate / ".git"):
            return candidate
    return None


def outside_git(value):
    path = Path(os.path.abspath(Path(value).expanduser()))
    resolved = path.resolve()
    if working_tree(path) or (resolved != path and working_tree(resolved)):
        raise ValueError("Vault、备份及私有导出须位于 Git 工作树之外")
    return resolved


def plain_path(base, relative):
    """Locate an expected member without following links or reparse points."""
    path = base
    for part in Path(relative).parts:
        path = path / part
        if os.path.lexists(path) and linked(path):
            raise ValueError(f"不支持链接或重解析点 {relative}")
    return path


def publish_text(path, text, *, replace=False):
    """Write owner-only text and publish it atomically in the same directory."""
    fd, temporary = tempfile.mkstemp(prefix=".pctx-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
        if replace:
            os.replace(temporary, path)
        else:
            os.link(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
