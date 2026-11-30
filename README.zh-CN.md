# PersonalContext

简体中文 · [English](README.md)

> **面向 Codex 和其他 AI 客户端的本地优先项目记忆。**

新开 Codex 会话时，让它按需了解项目做过哪些决定、为什么这样做，以及去哪里核对依据。PersonalContext 把知识保存在你自己管理的 SQLite Vault 中，按工作目录识别已登记项目，审核新增记忆，并在 Mac 与 Windows 之间同步获准分享的记录。Python 命令行无需额外模型 API、向量数据库或托管服务。

[试用合成演示](#试用合成演示) · [稳定版](https://github.com/zjy6789/PersonalContext/releases/latest) · [快速开始](#快速开始) · [同类方案比较](docs/COMPARISON.md)

[![MIT 许可](https://img.shields.io/badge/License-MIT-0969da)](LICENSE) [![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-0969da)](https://www.python.org/)

## 试用合成演示

需要 Git 和 Python 3.11+。演示使用合成数据和临时 Vault，无需 AI 账号或模型密钥。Windows PowerShell 中将 `python3` 改为 `py -3`。

```sh
git clone --branch v1.0.0 https://github.com/zjy6789/PersonalContext.git
cd PersonalContext
python3 examples/quickstart.py
```

首次查询识别出项目，但没有记录。演示随后录入并显式应用一条决定，第二次查询会返回决定、来源类别和审核状态。Codex 配置读取权限后可使用相同的查询入口。[演示输出与流程](docs/DEMO.md)

## 这个项目适合你吗？

如果你符合以下任意一种情况，PersonalContext 就是为你准备的：

* 🧑‍💻 **多客户端切换的开发者**：日常同时使用 Codex、Claude Desktop、Cursor 或网页端大模型，希望在新会话中快速复用同一套项目背景。Codex 可自动识别已登记的项目，其他客户端按其支持的方式接入。
* 🔬 **科研与实验人员**：需要严谨记录每次实验口径变更、决策原因和待验证项，用来源引用把结论关联到代码、报告或其他记录。
* 💼 **注重数据主权的知识工作者**：希望在 Mac 和 Windows 之间同步工作记忆，但要求原始数据留在本机，只同步获准分享且已审核的知识。

### 和其他记忆方案有什么不同？

| 方案 | 它的定位 | PersonalContext 的优势 |
| --- | --- | --- |
| **ChatGPT Memory** | 在 ChatGPT 中个性化后续对话 | **跨客户端、本地存储**：知识在自己的 SQLite 中，可按需交给不同 AI。[官方说明](https://help.openai.com/en/articles/8590148-memory-in-chatgpt) |
| **Codex `AGENTS.md`** | 静态的仓库规则说明书 | **动态提供上下文**：指导文件告诉 Codex 何时查询，PersonalContext 按项目和字符预算返回相关知识。[官方说明](https://learn.chatgpt.com/docs/agent-configuration/agents-md) |
| **向量数据库** | 按语义相似度检索 | **确定性、可溯源**：按项目范围与关键词查询，结果包含来源和审核状态。 |
| **Markdown 笔记库** | 适合人类阅读的长文档 | **按需组装上下文**：查询可使用字符预算，也可生成简短的 Markdown 包，减少重复复制项目背景。 |

---

### 什么时候优先选择它？

| 主要需求 | 可优先试用 |
| --- | --- |
| Codex 读取已审核的项目决定、本地 SQLite、Mac/Windows 按范围同步 | **PersonalContext** |
| 通过 MCP 双向编辑 Markdown 知识库 | Basic Memory |
| 对 Agent 的资源、记忆和技能做语义检索 | OpenViking |
| 给应用接入记忆 API 或知识图谱 | Mem0、MemOS、Graphiti 或 Cognee |
| 通过插件自动采集编程会话 | Claude-Mem |

[调研对照表](docs/COMPARISON.md)列出 2026-12-01 核对的安装方式、许可证和验证边界。

## 核心亮点

1. **自动识别当前项目**：根据工作目录（`cwd`）或已登记的 Git 仓库身份匹配项目，按字符预算输出背景摘要。无法可靠匹配时，只返回可分享的全局背景。
2. **项目记忆分级审核**：在已启用维护的 Codex 项目中增量采集候选。低风险且经程序核验的 Git 检查点可自动生效（默认 `project` 范围），关键技术决策、实验结论或推测必须经你确认后才正式入库。
3. **证据溯源**：记录带时间、证据状态及来源引用（例如文件、会话或人工录入）。支持索引 Git、项目文件元数据及历史导出，也可撤回已收录的知识。
4. **纯本地、零云端依赖**：核心基于 Python 3.11+ 标准库与本地 SQLite，默认没有模型 API、公共服务器上传或后台联网代理。支持按范围同步 Mac 与 Windows 上获准分享的知识，并提供备份与恢复命令。

```mermaid
flowchart LR
    A["Codex CLI / Desktop"] --> B["指导与项目 Hooks"]
    C["其他 AI 客户端"] --> D["本机 CLI / MCP stdio"]
    B --> E["PersonalContext Core：识别、查询、审核"]
    D --> E
    E --> F[("本地 Vault · SQLite")]
    F --> G["Markdown 及 Exchange JSON"]
    G --> J["手动交接给 AI 客户端"]
    F --> H["获准设备之间的范围同步"]
    F --> I["本地备份与恢复"]
```

---

## 快速开始

### 环境准备

* **Python 3.11+**（零第三方运行依赖，纯标准库驱动；构建使用 Setuptools）
* **Git**（用于仓库识别与检查点采集；如配置远端接力同步需 **SSH/SFTP**）
* **平台支持**：Mac 和 Windows 已有原生 CLI、只读接入及同步的实际验证；Linux 可使用 Python CLI（验证范围见 [状态文档](docs/STATUS.md)）。
* *Windows 提示*：初次使用建议先设时区为 `UTC`；如需其他 IANA 时区且系统无对应数据，在同一 Python 环境中 `pip install tzdata` 即可。

### 1. 安装与初始化

克隆仓库后，在源码目录安装。

```sh
git clone --branch v1.0.0 https://github.com/zjy6789/PersonalContext.git
cd PersonalContext
```

CLI 安装在虚拟环境中，Vault 放在仓库之外。如不想克隆，可在[稳定版](https://github.com/zjy6789/PersonalContext/releases/latest)下载通用 wheel，并在虚拟环境中用 `python -m pip install /path/to/downloaded.whl` 安装。也可用 `python3 pctx --help` 或 Windows 的 `py -3 pctx --help` 直接运行源码。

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

运行后看到 `status=matched` 和 `project_id=demo`，说明你的本地记忆库已经就绪（新 Vault 的知识列表初始为空）。

### 2. 存入并读取第一条记忆

在 macOS 或 Linux 的同一终端中运行以下命令。Windows 的对应步骤见 [安装与部署](docs/INSTALL.md#新项目和首条知识)。

```sh
# 添加一条待审核的决策事件
"$PCTX" event add --device local --project demo --type decision --slot evaluation-baseline \
  --summary "后续对比使用固定基线。" --timestamp "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  --confirmation user_confirmed --source "user: 示例项目决策" --sensitivity share

"$PCTX" event list --project demo
```

确认内容后，将 `EVENT_ID` 替换为刚生成的完整事件 ID，运行 `"$PCTX" event apply EVENT_ID`，再运行 `"$PCTX" context resolve --cwd "$project"` 查看结果。

> 💡 **日常使用提示**：登记实际项目时，请使用稳定的项目 ID 和可信的绝对目录。如果你在多台电脑上开发同一个项目，两边登记时保持**相同的项目 ID** 即可实现跨机识别。

---

## 让你的 AI 真正用起来

### 方案 A：Codex 自动读取与维护

Codex 在获准访问后，可以在开始相关任务时读取背景。自动维护需要按项目配置 Hook。下方使用上面安装得到的 `"$PCTX"`，Windows PowerShell 中用 `& $Pctx`，目录变量用 `$Project`。

**1. 开启只读接入。** 先运行 `"$PCTX" integration codex install --dry-run`，核对启动器、Vault 和指导内容。将 `PRECONDITION` 替换为预览返回的 `precondition`，运行 `"$PCTX" integration codex install --expect PRECONDITION`，再用 `"$PCTX" integration codex status` 确认。[稳定启动器与 Windows 配置](docs/CODEX_INTEGRATION.md)

**2. 按项目开启自动维护。** 先预览项目指导及 Hook。示例中的项目根目录和启动器都是绝对路径。

```sh
"$PCTX" memory preview --project demo --device local --project-root "$project" --launcher "$PCTX"
```

手动合并预览中的项目配置并在 Codex 审阅 Hook 信任。将 `FINGERPRINT` 替换为 `policy_preview.expect` 的值，再运行 `"$PCTX" memory policy --project demo --device local --project-root "$project" --mode enabled --expect FINGERPRINT`。Windows 使用可执行的 `pctx.exe`，该平台的方案着重于语义候选和生命周期处理。[自动维护的完整步骤](docs/INSTALL.md#codex-项目自动维护)

**3. 查看、暂停或恢复维护。**

```sh
"$PCTX" memory status --project demo
"$PCTX" memory review-brief --project demo
"$PCTX" memory pause --project demo
"$PCTX" memory resume --project demo
```

完全关闭时，运行 `"$PCTX" memory policy --project demo --device local --project-root "$project" --mode off`，再按记录撤销项目指导和 Hook。重新启用时先生成新预览。[审核与回滚](docs/MEMORY_LIFECYCLE.md)

### 方案 B：接入其他 AI 客户端

* **支持 MCP stdio 的客户端（Claude Desktop、Cursor 等）**：
运行 `"$PCTX" mcp config --project demo` 生成项目级配置；仅需全局背景可使用 `"$PCTX" mcp config --global-only`。工具仅暴露解析和搜索，启动时固定访问范围。客户端需支持并启用本机 stdio。
* **支持本机 CLI 的客户端**：
直接运行 `"$PCTX" context resolve --cwd "$project"` 获取背景，或运行 `"$PCTX" context search --project demo --query 基线` 检索记录（`main` 分支还提供版本化候选提交，详见 [通用接入协议](docs/CLIENT_PROTOCOL.md)）。
* **只能接收文件或粘贴的客户端（ChatGPT Web 等）**：
运行 `"$PCTX" client-packet --project demo`，核对生成的 Markdown 上下文包后手动提供给目标会话即可。

---

## 进阶能力：跨设备同步与数据安全

### 跨设备同步

两台电脑各自持有独立 Vault，以相同的项目 ID 登记各自的本地目录。操作者配置双方路径、设备对、密钥和项目范围后，可通过受控共享目录或 Mac 经已有 SSH 别名接力至 Windows 进行同步：

* **严格隐私边界**：同步范围**仅包含**允许分享（`share`）且符合审核条件的记录；原始文件、待审候选以及标记为 `project` 与 `local` 的私密知识不通过同步传输。
* **安全校验**：快照用 HMAC-SHA256 校验来源与完整性，交接文件仍为明文。
* 用配置文件路径替换 `SYNC_CONFIG`，先运行 `"$PCTX" sync run --config SYNC_CONFIG --dry-run` 核对，确认无误后移除 `--dry-run`；验证稳定后可用系统计划任务定期调用同一命令。详见 [双机配置与调度](docs/INSTALL.md#mac-与-windows-同步)。

### 审核、备份与迁移

```sh
"$PCTX" backup
"$PCTX" backup list
```

将 `BACKUP_PATH` 替换为备份列表中的路径，将 `NEW_VAULT_PATH` 替换为新的 Vault 路径，再用 `"$PCTX" restore BACKUP_PATH --to NEW_VAULT_PATH --dry-run` 预检恢复。使用 `"$PCTX" export --project demo --audience share --output EXCHANGE_PATH` 生成版本化 Exchange JSON，其中 `EXCHANGE_PATH` 为你指定的输出文件。

* **审核溯源**：用 `memory review-brief` 查看待审条目，用 `source show` 核对原始来源（详见 [操作者审核与停用](docs/CLIENT_PROTOCOL.md#操作者审核与停用)）。低风险进展可集中审核，冲突或实验结论应逐条核对；语义候选经采纳后仍沿用本机范围。
* **恢复与共享**：批准恢复后移除 `--dry-run`，在新路径运行 `validate` 再切换客户端（跨设备恢复可能需重新登记本地路径及权限）。跨软件共享使用 Exchange JSON。详见 [备份、恢复和历史导入](docs/INSTALL.md#备份恢复和迁移)。
* **安全存放**：向 AI 客户端提供内容后，后续处理受该客户端及账号的策略约束；Vault、原始历史、密钥、备份与私人导出应保存在代码仓库之外。

---

## 历史导入和验证范围

支持检查和导入兼容的 ChatGPT 官方历史导出，先建立来源索引，再审核候选知识。[历史导入与迁移](docs/INSTALL.md#备份恢复和迁移)

本次发布通过 116 项工程回归及 macOS 干净环境 wheel 安装。[状态页](docs/STATUS.md)另列此前的 Mac、Windows 实际接入验证。项目目前没有发布性能基准。

## 常见问题排查

| 遇到什么情况？ | 怎么解决？ |
| --- | --- |
| **返回 `global` 或 `ambiguous`** | 检查设备名称、真实目录路径与项目登记。歧义时系统只取全局背景，确认路径后再继续。 |
| **返回 `unavailable`** | 使用相同的 Vault 设置运行 `status` 和 `validate`，确认客户端拥有对应的读取权限（任务本身仍可继续）。 |
| **维护开启但未得到候选** | 检查项目 Hook 是否已在 Codex 中信任、策略绑定、目录路径以及实际工具日志（语义候选与具体回合产出有关）。 |
| **Windows 时区启动失败** | 初始化时从 `UTC` 开始，或在当前运行环境中安装 IANA 时区数据（`pip install tzdata`）。 |
| **同步报序号、签名或权限问题** | 检查双端项目 ID、路径、密钥及计划任务日志，**切勿在公开报告中粘贴密钥或工作日志**。 |

*边界说明：当前版本专注本地确定性查询与可控审核，**不包含**向量检索、云端记忆服务或自动跨平台对话采集。新的客户端将按实际使用需求逐步接入，详见 [状态与已知限制](docs/STATUS.md)。*

---

## 版本演进与参与贡献

公开发布的 `v1.0.0` 包含下面的 1.0.0 基线与接入增强。[验证状态](docs/STATUS.md)区分了工程测试和平台实测范围。

| 代码范围 | 包含能力 |
| --- | --- |
| `1.0.0` 开发基线 | 本机 CLI、Codex 只读与项目 Hook、历史索引与审核、备份恢复、Exchange、定范围同步、只读 MCP。 |
| `main` 的后续增强 | 统一接入建议 `context resolve --onboarding`、分离维护库检查、通用 `memory submit`。新版 Codex 指导在获准安装后可按 CLI 建议询问登记或开启维护。 |

* **参与贡献**：问题复现请务必使用合成或明确脱敏的材料。 [贡献指南](CONTRIBUTING.md) · [安全问题报告](SECURITY.md) · [维护者交接](docs/HANDOFF.md) · [发布记录](CHANGELOG.md)

本项目采用 [MIT 许可证](LICENSE)。
