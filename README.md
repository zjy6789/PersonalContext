# PersonalContext

**把项目背景、关键决策和长期记忆保存在自己电脑上，让不同 AI 客户端按需使用。**

PersonalContext 是一个本地知识库与命令行工具。它把经过核对的摘要关联到项目、时间和来源。新会话可以识别当前项目、获取短上下文，并在需要时追查相关依据。换模型、换客户端或换电脑时，知识库仍由你持有。

[快速开始](#快速开始) · [Codex 接入](#codex-自动读取与维护) · [其他 AI 客户端](#其他-ai-客户端) · [跨设备同步](#跨设备同步) · [安装与部署](docs/INSTALL.md)

## 适合谁

- **科研人员**可以保留实验口径、决策原因和待验证事项。项目摘要通过来源引用关联已有报告、数据或代码。
- **开发者**可以让新会话快速了解当前仓库。受支持的 Codex 工作流还能记录可核验的 Git 检查点。
- **多平台用户及知识工作者**可以维护一套个人背景和项目档案，按需要提供给不同 AI，在 Mac 和 Windows 间同步获准分享的内容。

| 工具 | 适合的用途 |
| --- | --- |
| ChatGPT Memory | 在 ChatGPT 中个性化后续聊天，由产品提供记忆来源和管理功能。 [官方说明](https://help.openai.com/en/articles/8590148-memory-in-chatgpt) |
| Codex `AGENTS.md` | 向 Codex 提供操作入口和仓库协作规则。 [官方说明](https://learn.chatgpt.com/docs/agent-configuration/agents-md) |
| Markdown 笔记库 | 由人编写、查阅和维护长文资料。PersonalContext 可生成短的 Markdown 上下文包。 |
| 向量数据库 | 按嵌入向量做相似度检索。PersonalContext 采用确定性关键词查询，并保留项目归属、证据和审核状态。 |
| PersonalContext | 本地管理可追溯的项目知识。CLI、SQLite、备份、交换格式和同步可以独立运行。Codex、MCP 与手工文件交接都是可选入口。 |

## 核心功能

- 按设备路径、已登记的 Git 身份识别项目，按字符预算返回带来源及证据状态的摘要。
- 在获准的项目中采集增量候选，集中审核、处理冲突或撤回。普通语义候选保持本机待审。
- 索引 Git、项目文件元数据和支持的历史导出。历史原件仍保留在原处，整理出的知识需要复核。
- 生成 Markdown 和版本化 Exchange JSON。使用一致性备份恢复 Vault，按已配置范围同步获准分享的知识。

```mermaid
flowchart LR
    A["Codex CLI / Desktop"] --> B["指导与项目 Hooks"]
    C["其他 AI 客户端"] --> D["本机 CLI / MCP stdio"]
    B --> E["PersonalContext Core：识别、查询、审核"]
    D --> E
    E --> F[("本地 Vault · SQLite")]
    F --> G["Markdown 及 Exchange JSON"]
    F --> H["获准设备之间的范围同步"]
    F --> I["本地备份与恢复"]
```

## 版本和运行环境

| 代码范围 | 使用能力 |
| --- | --- |
| `1.0.0` 开发基线 | 本机 CLI、Codex 只读与项目 Hook、历史索引与审核、备份恢复、Exchange、定范围同步、只读 MCP。 |
| `main` 的后续增强 | 统一接入建议 `context resolve --onboarding`、分离维护库检查、通用 `memory submit`。新版 Codex 指导在获准安装后可以按 CLI 建议询问登记或开启维护。 |

需要 **Python 3.11+**。运行时使用 Python 标准库，安装构建使用 Setuptools。Git 用于仓库识别或采集，SSH/SFTP 用于配置了远端接力的设备。Windows 可先用 `UTC`；如需其他 IANA 时区且系统无对应数据，在同一 Python 环境安装 `tzdata`。

Mac 和 Windows 已有原生 CLI、只读接入及同步的实际验证。Codex 自动维护依客户端支持的 Hook，Windows 方案着重于语义候选及生命周期处理。Linux 可使用 Python CLI；本轮验证范围见 [状态](docs/STATUS.md)。完整客户端兼容性按具体版本和权限核对。

## 快速开始

克隆仓库后，在源码目录运行。仓库处于私有审阅阶段时，GitHub 账号需要有访问权限。

```sh
git clone https://github.com/zjy6789/PersonalContext.git
cd PersonalContext
```

独立的虚拟环境用于安装，独立的目录用于 Vault 和示例项目。也可用 `python3 pctx --help` 或 Windows 的 `py -3 pctx --help` 直接运行源码。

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
"$PCTX" project register demo --title "示例项目"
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
& $Pctx project register demo --title '示例项目'
& $Pctx project locate demo --device local $Project
& $Pctx context resolve --cwd $Project
& $Pctx validate
```

</details>

首次解析会看到 `status=matched` 和 `project_id=demo`，新 Vault 的知识列表为空。在 macOS 或 Linux 上可继续运行下方示例加入经你确认的首条可分享决策。Windows 的操作命令使用同一个 `$Pctx`，完整示例见 [安装与部署](docs/INSTALL.md)。

```sh
"$PCTX" event add --device local --project demo --type decision --slot evaluation-baseline \
  --summary "后续对比使用固定基线。" --timestamp "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  --confirmation user_confirmed --source "user: 示例项目决策" --sensitivity share
"$PCTX" event list --project demo
```

复制刚生成的完整事件 ID，再运行 `"$PCTX" event apply EVENT_ID` 和 `"$PCTX" context resolve --cwd "$project"`。登记实际项目时使用稳定项目 ID 和可信的绝对目录。同一项目的多设备目录保持相同 ID。

## Codex 自动读取与维护

**只读接入**先查看 `pctx integration codex install --dry-run`。核对固定入口、Vault 和管理块后，以预览的 `precondition` 运行 `pctx integration codex install --expect PRECONDITION`，再用 `pctx integration codex status` 确认。指导会在相关项目任务时解析上下文，权限取决于客户端与本机设置。稳定只读启动器及 Windows 的安装方式见 [Codex 配置](docs/CODEX_INTEGRATION.md)。

**自动维护**按项目开启。先用 `pctx memory preview --project demo --device local --project-root PROJECT_PATH --launcher LAUNCHER_PATH` 生成项目指导和 Hook。操作者手动合并并在 Codex 审阅信任，再用 `pctx memory policy --project demo --device local --project-root PROJECT_PATH --mode enabled --expect FINGERPRINT` 确认启用。两个路径都用绝对路径，指纹取自预览中的 `policy_preview.expect`。在 Windows 使用可执行的 `pctx.exe`。完整步骤见 [自动记忆](docs/INSTALL.md#codex-项目自动维护)。

```sh
pctx memory status --project demo
pctx memory review-brief --project demo
pctx memory pause --project demo
pctx memory resume --project demo
```

完全关闭时把已绑定项目根和设备传给 `memory policy --mode off`，之后按记录撤销项目指导及 Hook。重新开启需要新的预览。低风险且由程序核验并归属到当前回合的 Git 检查点可自动生效，默认范围为 `project`。技术决策、实验结论、推测等语义候选须经审核。 [审核与回滚](docs/MEMORY_LIFECYCLE.md)

## 其他 AI 客户端

- 本机支持 MCP stdio 的客户端可用 `pctx mcp config --project demo` 生成配置。全局背景使用 `pctx mcp config --global-only`。工具只有解析和搜索，启动时固定范围。
- 支持本机 CLI 的客户端可运行 `pctx context resolve --cwd PROJECT_PATH` 和 `pctx context search --project demo --query 基线`。`main` 还提供版本化候选提交。 [通用接入协议](docs/CLIENT_PROTOCOL.md)
- 只能接收文件的客户端，可在本机运行 `pctx client-packet --project demo`，核对内容后手动提供给目标会话。ChatGPT 的日常交接采用此方式。

## 跨设备同步

两台电脑各持有独立 Vault，以相同项目 ID 登记自己的目录。使用受控共享目录，或配置 Mac 经已有 SSH 别名接力至 Windows。操作者配置双方路径、设备对、密钥和项目范围。先运行 `pctx sync run --config CONFIG --dry-run`，核对后运行 `pctx sync run --config CONFIG`。确认手动交接后，可用系统计划任务调用同一命令。 [双机配置与调度](docs/INSTALL.md#mac-与-windows-同步)

同步范围只包含允许分享且符合审核条件的记录。原始文件、待审候选、`project` 与 `local` 知识保留在本机。快照经过认证签名，交接文件仍是明文。

## 审核、备份与迁移

用 `memory review-brief` 查看待审，用 `source show` 核对来源。低风险进展可集中审核，冲突或实验结论应逐条核对。语义候选经采纳仍沿用本机范围。 [审核指南](docs/CLIENT_PROTOCOL.md#操作者审核与停用)

```sh
pctx backup
pctx backup list
pctx restore BACKUP_PATH --to NEW_VAULT_PATH --dry-run
pctx export --project demo --audience share --output EXCHANGE_PATH
```

批准恢复后，移除 `--dry-run`，在新路径运行 `validate`，再切换客户端。跨软件共享用 Exchange JSON。完整恢复用备份，跨设备可能需重新登记本地路径及权限。 [备份、恢复和历史导入](docs/INSTALL.md#备份恢复和迁移)

## 隐私、安全与故障排查

PersonalContext 在本机处理 Vault，默认没有模型 API、公共服务器上传或后台联网代理。用户启用的同步仅向获准的对端传输已审核的可分享知识。向 AI 客户端提供内容时，后续处理受该客户端及账号的策略约束。Vault、原始历史、密钥、备份与私人导出应保存在仓库之外。

| 场景 | 处理 |
| --- | --- |
| `global` 或 `ambiguous` | 检查设备、真实目录与项目登记。歧义时只取全局背景，确认路径后再继续。 |
| `unavailable` | 用相同 Vault 参数运行 `pctx status` 和 `pctx validate`，确认客户端拥有相应的读取权限。任务可以继续。 |
| 维护开启但未得到候选 | 检查项目 Hook 信任、策略绑定、目录和实际工具日志。语义候选与具体回合产出有关。 |
| Windows 时区启动失败 | 从 `UTC` 开始，或在运行环境安装 IANA 时区数据。 |
| 同步序号、签名或权限问题 | 检查双端项目 ID、路径、密钥及计划任务，不在公开报告粘贴密钥或工作日志。 |

当前没有向量检索、云端记忆服务或自动跨平台对话采集。新的客户端按实际使用需求接入。 [状态与已知限制](docs/STATUS.md)

## 贡献与许可

问题复现使用合成或明确脱敏材料。 [贡献指南](CONTRIBUTING.md) · [安全问题报告](SECURITY.md) · [维护者交接](docs/HANDOFF.md) · [发布记录](CHANGELOG.md)

本项目采用 [MIT 许可证](LICENSE)。
