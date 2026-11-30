# 安装、部署与恢复

从 [快速开始](../README.zh-CN.md#快速开始) 初始化一个演示 Vault。发布源码可以直接运行，也可在虚拟环境执行 `python -m pip install .`。后者安装 `pctx` 控制台入口，需要能获取 Setuptools，或本机已事先安装兼容的构建工具。CLI 本身不需要第三方运行依赖。选择现有源码目录之外的 Vault、导出与备份路径。

后续命令中的 `pctx` 指你已安装的命令。macOS 可激活虚拟环境 `source .venv/bin/activate`。Windows PowerShell 可用 `& $Pctx` 执行所有示例，`$Pctx` 是 `.venv\Scripts\pctx.exe` 的绝对路径，无需调整脚本执行策略。用 `PCTX_VAULT` 或放在子命令之前的 `--vault` 选择库。涉及客户端、SSH 或任务计划的配置均使用绝对路径。

## 新项目和首条知识

```sh
pctx project register study --title "示例实验"
pctx project locate study --device local /absolute/project
pctx project show study
pctx context resolve --cwd /absolute/project
```

Git 仓库可在对应本机目录添加 `--detect-git`。设备 ID 取自 `pctx device list`。跨机器使用同一项目 ID，让每端登记自己的位置。开启 `main` 上的新版指导后，新会话的接入建议也可由 `context resolve --onboarding substantive` 给出。接受建议后仍需显式登记和启用。

Windows 首条知识示例，沿用 README 的演示环境：

```powershell
$Stamp = [DateTime]::UtcNow.ToString("yyyy-MM-ddTHH:mm:ssZ")
$Draft = & $Pctx event add --device local --project demo --type decision --slot evaluation-baseline --summary '后续对比使用固定基线。' --timestamp $Stamp --confirmation user_confirmed --source 'user: 示例项目决策' --sensitivity share | ConvertFrom-Json
& $Pctx event apply $Draft.event_ids[0]
& $Pctx context resolve --cwd $Project
```

## Codex 自动读取

见 [Codex 配置](CODEX_INTEGRATION.md)。先预览用户级管理块并核对目标 Vault。新会话使用同一库的 `share`。已有用户指导被保留，发生覆盖、意外编辑或回执不一致时先核对。需要程序级读权限边界时使用独立只读启动器或固定范围 MCP，并保留操作系统权限控制。

## Codex 项目自动维护

1. 确认项目根和设备登记正确，备份 Vault、项目指导与 Hook 文件。路径须为绝对路径。macOS 可构建独立的维护启动器。Windows 使用虚拟环境安装的 `pctx.exe`；其完整 CLI 权限取决于本机用户与客户端。
2. 取得安装预览：

   ```sh
   pctx memory preview --project study --device local --project-root PROJECT_PATH --launcher LAUNCHER_PATH
   ```

3. 将 `guidance` 合并到该项目实际生效的指导文件，将 `hooks` 对象合并到返回的 `hooks_path`。保留原配置并避免重复条目。项目内的机器路径与候选配置应保存在本机，例如通过本地 Git 排除文件保护。只有准备共享的通用项目规则才随代码提交。使用 Codex 的 Hook 审阅入口信任这次生成的确切命令。
4. 核对预览中的设备、路径、Vault 和分享选项，再使用 `policy_preview.expect`：

   ```sh
   pctx memory policy --project study --device local --project-root PROJECT_PATH --mode enabled --expect FINGERPRINT
   pctx memory status --project study
   pctx memory review-brief --project study
   ```

用 `memory pause --project study` 暂停，`memory resume --project study` 恢复。完全关闭时，用相同项目、设备和路径执行：

```sh
pctx memory policy --project study --device local --project-root PROJECT_PATH --mode off
```

随后仅撤销本次添加的项目指导、Hook 来源与信任记录。历史和已入队候选仍可管理。想跨客户端提交候选，使用 [接入协议](CLIENT_PROTOCOL.md) 中的通用 JSON。源证据和项目绑定要求继续有效。

## 本机 MCP

```sh
pctx --vault /absolute/vault mcp config --project study
```

将生成的命令、参数与固定项目范围配置到兼容 stdio 的客户端。只需要全局背景时换成 `--global-only`。服务器在本机，读取结果可能由客户端送往该客户端所使用的模型。操作者需先核对接收方与内容。只支持文件的 AI 可使用经复核的 `client-packet` Markdown。

## Mac 与 Windows 同步

每端初始化独立 Vault、登记本机设备和项目。建议双方分别使用设备 ID `mac`、`windows`，为两端登记相同 `study` 项目 ID。设备 ID 和配置字段必须一致。

1. 选好双方可访问且权限收紧的交接目录，或先通过已有 SSH 别名核对 Windows 用户的目标目录和主机指纹。
2. 在受保护的目录执行 `pctx sync keygen /absolute/private/pairing.key`。经可信通道把同一配对密钥交给获准对端。密钥独立于交接目录。
3. 双方各创建本机同步配置。Mac 使用 `local=mac`、`peer=windows`，Windows 将两字段对换，并用 Windows 本机绝对路径填写 `folder` 和 `key`。两端 `project` 相同。Mac 经 SSH 接力时可写：

   ```json
   {
     "version": 1,
     "routes": [
       {
         "version": 1,
         "local": "mac",
         "peer": "windows",
         "project": "study",
         "folder": "/absolute/mac-private/bridge",
         "key": "/absolute/mac-private/pairing.key"
       }
     ],
     "ssh": {
       "alias": "registered-windows-host",
       "folder": "AppData/Local/ExampleContext/bridge"
     }
   }
   ```

   Windows 配置一个本机通道，`folder` 使用同一个 Windows 交接目录的绝对路径。使用共享目录时可以省略 SSH 接力，双方直接使用被授权的同一交接目录。全局背景使用 `project: null` 的独立范围。配置文件和示例绝对路径需遵循真实设备权限。
4. 用 `sync run --config CONFIG --dry-run` 检查范围。经核对再运行 `sync run --config CONFIG`，随后用 `sync status --config CONFIG` 检查序号和冲突。双方至少各运行一次才能完成首轮交接。
5. 手动成功后分别在各设备运行 `sync schedule-preview --config CONFIG --platform mac --name demo --minutes 15` 或同样命令的 `--platform windows`。项目只生成计划预览。Mac 由操作者将 plist 安装到用户的 LaunchAgents，Windows 在任务计划程序导入 XML，确认当前用户、运行路径和权限。先手动触发一次。离线仍可读取本机副本。 [运行与故障排查](USAGE.md#跨设备同步)

## 备份恢复和迁移

```sh
pctx --vault /absolute/work-vault backup --directory /absolute/private-backups
pctx restore BACKUP_PATH --to /absolute/restored-vault --dry-run
pctx restore BACKUP_PATH --to /absolute/restored-vault
pctx --vault /absolute/restored-vault validate
```

把 `BACKUP_PATH` 换成备份回执的 `backup` 路径。恢复只发布到未存在的路径。检查新库后再重绑客户端和设备。主库备份包含私有数据，运行期未入列草稿与原始文件须按权限单独处理。

交换获准分享的项目知识时，用 `pctx export --project study --project-only --output /absolute/study-exchange.json`。接收端先用 `pctx import exchange /absolute/study-exchange.json --device local --expect-project study --dry-run`，核对后去掉预检参数。交换来源可追溯，接收方仍应核验证据。

如已取得官方 ChatGPT 导出，用 `pctx history inspect EXPORT_PATH --diagnostics` 了解支持的会话分片。再以 `pctx import chatgpt-history EXPORT_PATH --device local --project study --resume --dry-run` 预检所选范围，核对后才执行。正式整理保留原始历史及来源引用。 [历史工作流](USAGE.md#历史审核备份和恢复)
