# 新维护者交接

从本文件、[架构](ARCHITECTURE.md)、[状态](STATUS.md) 和 [接入协议](CLIENT_PROTOCOL.md) 开始。仓库包含可运行代码、测试和架构决策。生产 Vault、部署配置、备份和真实验收证据位于仓库外，访问前确认操作者授权的设备、路径和用途。

## 从干净检出开始

1. 核对 `git status`、`git log`、标签和 `pctx --version`。标签对应已发布版本，当前提交可能有增量。保留已有工作树改动。
2. 使用 Python 3.11+。从检出运行 `python3 pctx --help`，或装入虚拟环境。Windows 使用 `py -3 pctx`。设置显式的临时 `--vault`，用 `init --timezone UTC`、`device register` 和 `project register/locate` 准备合成数据。
3. 使用 [开发与维护](DEVELOPMENT.md) 的测试与提交检查。改变项目、客户端或审核契约时，先跑相关用例，并用临时 Vault 验证真实 CLI 参数。工程扫描、服务商账号和 API 密钥均非必要条件。
4. 对获准检查的正式库执行 `pctx --vault PATH status`、`validate`、`project list/show` 和 `memory status`。区分代码存在、当前配置、实际运行证据。CLI 的默认 Vault 路径不代表已安装，先核对明确的 `--vault` 目标。

## 操作及可信记录

| 操作 | 从仓库即可执行或查证 |
| --- | --- |
| 项目登记和维护状态 | `device list`、`project list/show/detect`、`context resolve --onboarding substantive`、`memory status`。需要时加入操作者登记的独立维护库。 |
| 授权启用、暂停与恢复 | 用 `memory policy --dry-run` 比对设备、根目录、目标 Vault 和分享设置。启用传入预览 `--expect`。`memory pause/resume` 保留已有政策绑定。 |
| 候选、历史和知识审核 | `memory review-brief/approve/reject/withdraw`，`history review-queue`。使用 `source show` 跟踪已授权材料，状态和证据依据参见 [架构](ARCHITECTURE.md)。 |
| 本机客户端部署 | 普通 CLI 或固定范围 MCP 按 [接入协议](CLIENT_PROTOCOL.md) 配置。Codex 全局管理块有 `integration codex status/install/uninstall` 及回执。项目 Hook 生成和恢复见 [自动记忆](MEMORY_LIFECYCLE.md)。 |
| 跨设备运行和数据恢复 | 先定位操作者的同步配置，执行 `sync status --config FILE`，再核对系统计划任务。备份及新路径恢复见 [开发与维护](DEVELOPMENT.md) 和 [日常使用](USAGE.md)。 |

维护者应保留本地部署清单。内容包括设备 ID、Vault 路径、客户端入口、项目根、只读及维护库的关系、计划任务名称、受保护的配置和备份位置、当前验收证据。同步认证材料及原始数据由数据所有者单独控制。共享清单只能包含获准分享的元数据。文件探测应从清单、已知位置和本机工具入手。

## 更换客户端或设备

- 使用兼容版本先备份，再恢复到新的 Vault 路径。核验数据库及关键项目关系后切换。独立的运行暂存库按 [自动记忆](MEMORY_LIFECYCLE.md) 处理，备份不会恢复这个队列。
- 路径、设备及策略绑定需在目标机器重新核对。暂停旧配置，再从预览重新验证新配置。已有读取授权不会自动转给新客户端。完整迁移用备份，获准分享的知识迁移用 Exchange，日常问答用 Markdown 或 MCP。
- 停用 Codex 时，可以先停旧项目 Hook 并移除全局指导管理块。核心 Vault、CLI、同步任务及 MCP 可独立运行。通用 `memory submit` 使用同一审核队列，替换客户端无需重建正式知识。
- 独立架构评审或研发记录以仓库文档、Git 与本地证据为准。旧对话可补提供历史背景。正式数据写入、生产配置、远程设备和对外分享仍由操作者授权。
