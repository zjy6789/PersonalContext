"""Demonstrate a reviewed project memory using disposable, synthetic data."""

import json
from pathlib import Path
import platform
import subprocess
import sys
from tempfile import TemporaryDirectory


def main():
    checkout = Path(__file__).resolve().parent.parent
    summary = "Use the same calibration baseline for every comparison."
    with TemporaryDirectory(prefix="pctx-demo-") as folder:
        root = Path(folder).resolve()
        project = root / "example-project"
        project.mkdir()
        command = [sys.executable, "-B", str(checkout / "pctx"), "--vault", str(root / "vault")]

        def cli(*args):
            result = subprocess.run([*command, *args], capture_output=True, cwd=project)
            if result.returncode:
                raise SystemExit(result.stderr.decode("utf-8", errors="replace").strip())
            return json.loads(result.stdout)

        cli("init", "--timezone", "UTC")
        cli("device", "register", "demo-device", "--os", platform.system().lower())
        cli("project", "register", "demo", "--title", "Calibration demo")
        cli("project", "locate", "demo", "--device", "demo-device", str(project))
        resolve = ("context", "resolve", "--cwd", str(project), "--device", "demo-device", "--audience", "share")
        before = cli(*resolve)
        event, = cli("event", "add", "--project", "demo", "--device", "demo-device",
                     "--type", "decision", "--slot", "baseline", "--summary", summary,
                     "--source", "user: synthetic calibration demo", "--confirmation", "user_confirmed",
                     "--sensitivity", "share", "--timestamp", "2026-01-01T00:00:00Z")["event_ids"]
        cli("event", "review", event, "--basis", "user_explicit", "--state", "current",
            "--note", "Synthetic demonstration of an explicitly reviewed decision.")
        cli("event", "apply", event)
        after = cli(*resolve)
        item, = after["items"]
        if before["items"] or item["id"] != event or not cli("validate")["ok"]:
            raise SystemExit("The demo did not return the expected reviewed record.")
        print(f'Before recording: {before["status"]} project={before["project_id"]}, 0 items')
        print(f'After review: {after["status"]} project={after["project_id"]}, 1 item')
        print(f'Decision: {item["summary"]}')
        print(f'Evidence: {item["confirmation"]}; source: {item["sources"][0]}; state: {item["state"]}')
        print("Vault integrity: ok")


if __name__ == "__main__":
    main()
