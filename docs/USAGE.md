# PersonalContext 日常使用

## 安装和初始化

需要 Python 3.11+。在项目目录运行 `python -m pip install .`，Windows 可用 `py -3 -m pip install .`。也可在已有检出中使用 `./pctx` 或 `py -3 pctx`。Vault 位于软件与 Git 之外。Windows 使用 UTC，或在 Python 环境内提供所需 IANA 时区数据。

```sh
pctx --vault /absolute/vault init --timezone UTC
pctx --vault /absolute/vault setup-preview --project demo
pctx --vault /absolute/vault status
pctx --vault /absolute/vault validate
```

注册本机设备及项目，再登记该设备上的项目位置。两端用同一稳定项目 ID。默认 `share` 只含经过审核且可分享的记录。不要把整个 Vault、历史导出和备份放到共享目录。

使用 `context resolve --onboarding substantive` 查询当前任务是否应询问登记或开启维护。已启用项目静默运行，临时与测试任务不发起接入。其他 AI 可用本机 CLI 或固定范围 MCP，直接用 CLI 注册、提交、审核和停用。 [通用 AI 接入协议](CLIENT_PROTOCOL.md)

## Codex 与日常记忆

- `integration codex install --dry-run` 预览只读指导，安装后用 `integration codex status` 核对，`integration codex uninstall` 根据回执恢复原内容。说明和证据见 [Codex 接入](CODEX_INTEGRATION.md)。
- `memory preview --project … --device … --project-root … --launcher …` 生成项目级 Hooks 与指导。确认项目、数据范围和目的地后按预览启用。`memory status`、`memory review-brief`、`memory pause`、`memory resume` 处理日常运行。Windows 的预览使用已安装的 `pctx.exe`，本阶段保留 Stop 语义候选及恢复 Hook，Git 命令确定性采集仍以已验证的 Bash 路径为准。 [自动维护](MEMORY_LIFECYCLE.md)
- 项目匹配失败时只读全局 `share`。候选须复核后才能交付给任何客户端。已经保留的历史记录可用 `context build PROJECT --mode detail --audience local` 在本机查看。

## 跨设备同步

每台电脑保留本地 Vault。准备专用目录和成对密钥，目录只允许这两个获准的设备使用，密钥保存在各自设备的独立受保护位置。可使用受控共享目录，或在 Mac 用已经配置并核对过主机指纹的 SSH 别名接力到 Windows 用户目录，无需更改 SSH 配置。同步快照为明文，认证签名用于防止伪造和篡改。

```sh
pctx sync keygen /absolute/private/pairing.key
pctx sync run --config /absolute/private/sync.json --dry-run
pctx sync run --config /absolute/private/sync.json
pctx sync status --config /absolute/private/sync.json
pctx sync schedule-preview --config /absolute/private/sync.json --platform mac --name home --minutes 15
```

单通道配置例：

```json
{"version":1,"local":"mac","peer":"windows","project":"demo","folder":"/absolute/bridge","key":"/absolute/private/pairing.key"}
```

另一端将 `local` 与 `peer` 对换，使用自己的绝对路径，例如 `C:/Users/Example/AppData/Local/PersonalContext/bridge`。单独批准的全局背景通道将 `project` 设为 `null`。多范围配置使用 `{"version":1,"routes":[…]}`，Mac SSH 接力可增加 `"ssh":{"alias":"registered-host","folder":"AppData/Local/PersonalContext/bridge"}`。预检和状态只访问本机路径，`run` 连接经批准的主机。

预览可生成 macOS LaunchAgent plist 或 Windows Task Scheduler XML。确认命令和数据范围后，以当前用户在对应设备加载。Mac 可把 plist 写入 `~/Library/LaunchAgents/` 后用 `launchctl bootstrap gui/$(id -u) <plist>` 注册，停用用 `launchctl bootout gui/$(id -u)/<标签>`。Windows 应在 Windows 本机生成 XML，用任务计划程序导入并选当前用户登录时运行，禁用任务即可暂停。离线时保留现有本地知识；上线后自动取最新序号。`sync status` 会列出与本地已生效记录冲突的副本，先核对槽位和依据，再决定是否将原记录标为过期。恢复旧备份后保留现有交接快照，先核对两端序号再继续发布。

交互式终端与用户级 LaunchAgent 的本地网络权限可能不同。若后台返回无主机路由而交互式执行可以连接，在系统设置确认同步进程的本地网络权限。权限获准前可从交互式终端运行相同同步命令。 [Apple 本地网络权限说明](https://developer.apple.com/documentation/Technotes/tn3179-understanding-local-network-privacy)

## MCP 和 ChatGPT 交换

- `pctx mcp config --project demo` 生成供兼容客户端使用的 stdio 配置。需要单独的全局背景连接时用 `--global-only`。在客户端核对命令及 Vault 后，再启用连接。Codex 可按官方指导登记本机命令，启动的服务仅提供 `context_resolve` 和 `context_search`。服务的项目范围由启动配置决定，模型没有切换范围或写入权限。 [Codex MCP](https://learn.chatgpt.com/docs/extend/mcp?surface=cli) · [MCP stdio 规范](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)
- `pctx client-packet --project demo --output /absolute/project-context.md` 生成经核对的 `share` 摘要供操作者检查。获准后可显式添加到指定 ChatGPT 项目。返回的审核摘要可用 `pctx import summary FILE --device LOCAL --dry-run` 预检，再导入待审。Exchange JSON 用于其他安装了 PersonalContext 的设备或实现此格式的客户端。 [ChatGPT 项目](https://help.openai.com/en/articles/10169521-projects-in-chatgpt)
- ChatGPT Web 自定义 MCP 连接依赖工作区功能与远程服务。本机 stdio 与 ChatGPT Web 的自定义服务有独立的接入和授权流程。 [ChatGPT MCP 支持边界](https://help.openai.com/en/articles/12584461-developer-mode-and-full-mcp-connectors-in-chatgpt-beta)

## 历史审核、备份和恢复

`history review-queue --project …` 显示本地候选和来源。合并清单形如 `{"version":1,"accepted":[{"event":"evt-…","project":"demo","note":"仅接纳为历史记录"}]}`。`pctx history merge FILE --staging-vault STAGING --source EXPORT --intake PROJECT --device LOCAL` 在隔离目标预检。获准向正式 Vault 写入时，先备份并测试恢复，在同一清单后添加 `--apply --expect RECEIPT`。历史陈述、文稿与计划以原日期保留。只归入列明的项目，默认保持本地。

`backup` 保存事务一致性副本，`restore BACKUP --to NEW_PATH --dry-run` 检查后可恢复到新位置。运行 `validate` 后再切换启动器或计划任务指向新 Vault。旧数据仍可切回，设备路径与客户端配置按实际机器重新登记。 [开发与恢复说明](DEVELOPMENT.md)
