# PersonalContext

[简体中文](README.zh-CN.md) · English

> **Local-first, persistent project memory for Codex and other AI clients.**

Give a new Codex session the project background it needs: what you decided, why, and where to check the evidence. PersonalContext keeps that knowledge in a SQLite Vault you control. It identifies registered projects, lets you review new memories, and shares approved records between Mac and Windows. The Python CLI runs without an additional model API, a vector database, or a hosted service.

[Try the demo](#try-it-with-a-sample-project) · [Stable release](https://github.com/zjy6789/PersonalContext/releases/latest) · [Install and connect](#quick-start) · [Compare alternatives](docs/COMPARISON.md)

[![License: MIT](https://img.shields.io/badge/License-MIT-0969da)](LICENSE) [![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-0969da)](https://www.python.org/)

## Try it with a sample project

Run the demo with Git and Python 3.11+. It uses synthetic data in a temporary Vault and needs no AI account or keys. On Windows PowerShell, replace `python3` with `py -3`.

```sh
git clone --branch v1.0.0 https://github.com/zjy6789/PersonalContext.git
cd PersonalContext
python3 examples/quickstart.py
```

The first query matches a project with no records. The sample then saves and explicitly applies a decision. A second query returns it with source and review status:

```text
Before recording: matched project=demo, 0 items
After review: matched project=demo, 1 item
Decision: Use the same calibration baseline for every comparison.
Evidence: user_confirmed; source: user; state: current
Vault integrity: ok
```

The CLI provides the same lookup that Codex can use after you configure read access. See the [walkthrough](docs/DEMO.md) for the actual output and the steps that produced it.

## Who is it for?

- **Developers working across AI clients.** Reuse the same project background in Codex, a compatible desktop AI client, or a browser chat. Codex can identify registered projects when configured.
- **Researchers and students.** Keep track of changes to experimental methods, decisions and their rationale, and open questions. Link conclusions to code, reports, or other evidence.
- **Knowledge workers who want control over their data.** Keep source material local and sync only approved, shareable knowledge between Mac and Windows.

| Approach | What it does | How PersonalContext fits |
| --- | --- | --- |
| ChatGPT Memory | Personalizes future conversations in ChatGPT. [Official documentation](https://help.openai.com/en/articles/8590148-memory-in-chatgpt) | Stores project knowledge in your own SQLite database so you can use it with different clients. |
| Codex `AGENTS.md` | Gives Codex workflow and repository instructions. [Official documentation](https://learn.chatgpt.com/docs/agent-configuration/agents-md) | The guidance tells Codex when to query the current project and retrieve reviewed context under a character budget. |
| Vector database | Supports retrieval by semantic similarity. | Uses project scopes and deterministic keyword search, with source references and review status in results. |
| Markdown notes | Provide a readable record for people to write and maintain. | Builds a short Markdown packet on demand so you can reuse project background in new chats. |

### When to choose this over another approach

| Your main need | Starting point |
| --- | --- |
| Reviewed project decisions in Codex, local SQLite, and selective Mac/Windows handoff | **PersonalContext** |
| An editable Markdown knowledge base for MCP clients | Basic Memory |
| Semantic retrieval over agent resources, memory, and skills | OpenViking |
| Application-level memory APIs or a knowledge graph | Mem0, MemOS, Graphiti, or Cognee |
| A plugin focused on automatic coding-session capture | Claude-Mem |

The [source-linked comparison](docs/COMPARISON.md) covers setup, licenses, and the limits of what was verified on 2026-12-01.

## Key features

1. **Project detection.** Match the working directory or a registered Git identity to a project. When there is no reliable match, return only shareable global context.
2. **Memory capture and review.** In opted-in Codex projects, eligible Git checkpoints verified by the program can take effect automatically with `project` visibility. Semantic candidates such as design decisions, experimental conclusions, and hypotheses need review.
3. **Traceable knowledge.** Records carry timestamps, evidence status, and source references. PersonalContext can index Git, project file metadata, and supported history exports. You can review and revoke knowledge.
4. **Local-first storage.** The core uses Python and local SQLite. It runs without a model API or a cloud service. Configured sync sends shareable knowledge to authorized peers. Backups and recovery run locally.

```mermaid
flowchart LR
    A["Codex CLI / Desktop"] --> B["Guidance and project hooks"]
    C["Other AI clients"] --> D["Local CLI or MCP stdio"]
    B --> E["PersonalContext Core: resolve, search, review"]
    D --> E
    E --> F[("Local Vault · SQLite")]
    F --> G["Markdown and Exchange JSON"]
    G --> J["Manual handoff to AI clients"]
    F --> H["Scoped sync between authorized devices"]
    F --> I["Local backup and restore"]
```

## Quick start

### Requirements

- **Python 3.11+**. The runtime uses the standard library. Installation builds use Setuptools.
- **Git** for repository identification and checkpoint capture. SSH/SFTP is required only for the relay sync setup.
- **Platforms.** The CLI, read-only integration, and sync have been validated on macOS and Windows. Linux can run the Python CLI. Linux desktop integration and scheduled cross-device sync do not have equivalent end-to-end verification. See the [status and validation notes (Chinese)](docs/STATUS.md) for details.
- **Windows time zones.** Start with `UTC`. If you need another IANA time zone and the data is missing, install `tzdata` in the same Python environment.

### 1. Install and initialize

Clone the repository, then install from the checkout.

```sh
git clone --branch v1.0.0 https://github.com/zjy6789/PersonalContext.git
cd PersonalContext
```

Use a virtual environment for the CLI and keep the Vault outside the repository. For installation without a Git checkout, download the universal wheel from the [stable release](https://github.com/zjy6789/PersonalContext/releases/latest) and install it in that environment with `python -m pip install /path/to/downloaded.whl`. To run directly from the checkout, use `python3 pctx --help` or `py -3 pctx --help` on Windows.

<details open>
<summary>macOS / Linux</summary>

```sh
python3 -m venv .venv
.venv/bin/python -m pip install .
PCTX="$PWD/.venv/bin/pctx"
export PCTX_VAULT="$HOME/pctx-demo-vault"
project="$HOME/pctx-demo-project"
mkdir -p "$project"

"$PCTX" --version
"$PCTX" init --timezone UTC
"$PCTX" device register local --os "$(uname -s | tr '[:upper:]' '[:lower:]')"
"$PCTX" project register demo --title "Demo project"
"$PCTX" project locate demo --device local "$project"
"$PCTX" context resolve --cwd "$project"
"$PCTX" validate
```

</details>

<details>
<summary>Windows PowerShell</summary>

```powershell
py -3 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install .
$Pctx = (Resolve-Path .\.venv\Scripts\pctx.exe).Path
$env:PCTX_VAULT = Join-Path $env:USERPROFILE 'pctx-demo-vault'
$Project = Join-Path $env:USERPROFILE 'pctx-demo-project'
New-Item -ItemType Directory -Force -Path $Project | Out-Null

& $Pctx --version
& $Pctx init --timezone UTC
& $Pctx device register local --os windows
& $Pctx project register demo --title 'Demo project'
& $Pctx project locate demo --device local $Project
& $Pctx context resolve --cwd $Project
& $Pctx validate
```

</details>

The result should show `status=matched` and `project_id=demo`. A new Vault has no knowledge records yet.

### 2. Save and read your first memory

Run this example in the same macOS or Linux shell. For Windows commands, see the [installation guide (Chinese)](docs/INSTALL.md#新项目和首条知识).

```sh
"$PCTX" event add --device local --project demo --type decision --slot evaluation-baseline \
  --summary "Use a fixed baseline for future comparisons." \
  --timestamp "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  --confirmation user_confirmed --source "user: demo project decision" --sensitivity share
"$PCTX" event list --project demo
```

Review the event, replace `EVENT_ID` with its full ID, run `"$PCTX" event apply EVENT_ID`, and then run `"$PCTX" context resolve --cwd "$project"` to read it. Use a stable ID and a trusted absolute path when registering a real project. For the same project on multiple devices, keep the ID consistent and register each local path.

## Connect your AI client

### Option A: Codex automatic reading and memory

Codex can read context at the start of relevant work after you grant access. Automatic memory uses a project-level hook. The commands below use `"$PCTX"` from the quick start. In PowerShell, use `& $Pctx` and `$Project`.

**1. Set up read-only access.** Run `"$PCTX" integration codex install --dry-run` to inspect the launcher, Vault, and managed instructions. Replace `PRECONDITION` with the preview's `precondition`, run `"$PCTX" integration codex install --expect PRECONDITION`, then check `"$PCTX" integration codex status`. [Stable launcher and Windows setup (Chinese)](docs/CODEX_INTEGRATION.md)

**2. Enable memory capture for a project.** Preview the project guidance and hooks. Both paths must be absolute.

```sh
"$PCTX" memory preview --project demo --device local --project-root "$project" --launcher "$PCTX"
```

Manually merge the previewed project configuration and review hook trust in Codex. Replace `FINGERPRINT` with the returned `policy_preview.expect` and run `"$PCTX" memory policy --project demo --device local --project-root "$project" --mode enabled --expect FINGERPRINT`. Use an executable `pctx.exe` on Windows. The Windows setup focuses on semantic candidates and lifecycle handling. [Full project setup (Chinese)](docs/INSTALL.md#codex-项目自动维护)

**3. Check, pause, or resume maintenance.**

```sh
"$PCTX" memory status --project demo
"$PCTX" memory review-brief --project demo
"$PCTX" memory pause --project demo
"$PCTX" memory resume --project demo
```

To turn it off, run `"$PCTX" memory policy --project demo --device local --project-root "$project" --mode off`, then remove the project guidance and hooks you installed. Generate a new preview to re-enable it. [Review and rollback (Chinese)](docs/MEMORY_LIFECYCLE.md)

### Option B: Other AI clients

- **Local MCP stdio.** Run `"$PCTX" mcp config --project demo` to generate scoped configuration or `"$PCTX" mcp config --global-only` to expose only global context. The server exposes read-only resolve and search tools. The client must support local stdio.
- **Local CLI.** Run `"$PCTX" context resolve --cwd "$project"` or `"$PCTX" context search --project demo --query baseline`. The `main` branch also supports a versioned candidate submission protocol. [Client protocol (Chinese)](docs/CLIENT_PROTOCOL.md)
- **Manual handoff.** For ChatGPT in the browser or another client that accepts pasted text or files, run `"$PCTX" client-packet --project demo`. Review the generated Markdown before providing it to the target chat.

## Cross-device sync and data safety

### Cross-device sync

Each device has its own Vault. Register each local path under the same project ID. Configure the endpoints, shared secret, and permitted projects through a controlled shared directory or an existing SSH alias for Mac-to-Windows relay.

- Sync copies only eligible reviewed records marked `share`. Original files, pending candidates, and knowledge marked `project` or `local` stay on the originating device.
- Snapshots use HMAC-SHA256 for authentication and integrity. Handoff files are plaintext.
- Replace `SYNC_CONFIG` with your configuration path and run `"$PCTX" sync run --config SYNC_CONFIG --dry-run`. Review the plan, then remove `--dry-run`. After verifying a manual run, use the same command in your system scheduler. [Device setup and scheduling (Chinese)](docs/INSTALL.md#mac-与-windows-同步)

### Review, backup, and migration

```sh
"$PCTX" backup
"$PCTX" backup list
```

Replace `BACKUP_PATH` with a path from the backup list and `NEW_VAULT_PATH` with a new Vault path. Preview recovery with `"$PCTX" restore BACKUP_PATH --to NEW_VAULT_PATH --dry-run`. For portable, versioned Exchange JSON, set `EXCHANGE_PATH` to the desired output file and run `"$PCTX" export --project demo --audience share --output EXCHANGE_PATH`.

- Use `memory review-brief` to see pending candidates and `source show` to check their sources. Review low-risk progress in batches and check conflicts or experimental conclusions individually. Approved semantic candidates retain their local visibility. [Operator review (Chinese)](docs/CLIENT_PROTOCOL.md#操作者审核与停用)
- To restore, remove `--dry-run` and run `validate` against the restored Vault before switching clients. Restoring on another device may require updating registered paths and permissions. [Backup, recovery, and migration (Chinese)](docs/INSTALL.md#备份恢复和迁移)
- Keep Vaults, original exports, credentials, and backups outside the Git checkout. Once you give information to an AI client, its handling is subject to that client and account's policies.

## History, verification, and limits

Supported official ChatGPT history exports can be inspected and imported as a source index. Review candidates before applying them. See the [history workflow](docs/INSTALL.md#备份恢复和迁移).

This release passed 116 engineering regression tests and a clean macOS wheel installation. The [status page](docs/STATUS.md) describes prior Mac and Windows integration checks separately from automated tests. The project does not publish performance benchmarks.

## FAQ and troubleshooting

| Symptom | What to check |
| --- | --- |
| `global` or `ambiguous` | Check the device, actual directory, and project registrations. An ambiguous match returns only global context. |
| `unavailable` | Run `status` and `validate` with the same Vault settings and check read permissions. Continue the original task if the Vault is unavailable. |
| Maintenance is enabled but no candidate appears | Check hook trust, the bound project root and policy, and the actual tool logs. Candidate generation depends on the work in that turn. |
| Windows cannot load the time zone | Use `UTC` or install IANA time-zone data with `pip install tzdata` in the active environment. |
| Sync reports sequence, signature, or permission errors | Check matching project IDs, paths, keys, and scheduler logs. Keep keys and private logs out of public reports. |

The current release provides deterministic local retrieval and review. Vector search, a hosted memory service, and automatic cross-platform chat capture are outside the current feature set. [Status and known limits (Chinese)](docs/STATUS.md)

## Versions and contributions

The public `v1.0.0` release bundles the core 1.0.0 features and the onboarding enhancements below. The [status page](docs/STATUS.md) separates engineering tests from platform evidence.

| Code baseline | Capabilities |
| --- | --- |
| `1.0.0` development baseline | Local CLI, read-only Codex integration and project hooks, history indexing and review, backup and restore, Exchange, scoped sync, and read-only MCP. |
| Later enhancements on `main` | Unified onboarding suggestions via `context resolve --onboarding`, checks for a separate maintenance Vault, and generic `memory submit`. Updated Codex guidance can use the CLI's recommendation to ask whether to register a project or enable maintenance after the guidance is installed with permission. |

Use synthetic or sanitized examples when reporting issues. [Contributing](CONTRIBUTING.md) · [Security reporting](SECURITY.md) · [Maintainer handoff (Chinese)](docs/HANDOFF.md) · [Changelog](CHANGELOG.md)

Licensed under the [MIT License](LICENSE).
