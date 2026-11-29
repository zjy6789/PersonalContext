"""Build a standalone Codex CLI entry without writing user configuration."""

import argparse
import os
from pathlib import Path
import shutil
import tempfile
import zipapp


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", type=Path, required=True, help="Stable absolute Python 3.11+ executable")
    parser.add_argument("--output", type=Path, required=True, help="New executable to create")
    parser.add_argument("--memory", action="store_true", help="Build a separate launcher limited to lifecycle and draft")
    args = parser.parse_args()
    python = args.python
    if (not python.is_absolute() or ".." in python.parts or any(char.isspace() for char in str(python))
            or not python.is_file() or not os.access(python, os.X_OK)):
        parser.error("--python must be an executable absolute path without whitespace")

    package = Path(__file__).resolve().parents[1] / "src" / "personal_context"
    with tempfile.TemporaryDirectory(dir=args.output.parent) as temporary:
        area = Path(temporary)
        source = area / "source"
        modules = source / package.name
        modules.mkdir(parents=True)
        for module in package.glob("*.py"):
            if module.is_symlink() or not module.is_file():
                parser.error(f"Package module is not a regular file: {module.name}")
            shutil.copyfile(module, modules / module.name)
        (source / "__main__.py").write_text(
            "from personal_context.cli import main\n\nraise SystemExit(main("
            + ("memory_launcher" if args.memory else "codex_launcher") + "=True))\n", encoding="utf-8"
        )
        target = area / "pctx-codex"
        zipapp.create_archive(source, target, interpreter=f"{python} -I", compressed=True)
        target.chmod(0o700)
        os.link(target, args.output)


if __name__ == "__main__":
    main()
