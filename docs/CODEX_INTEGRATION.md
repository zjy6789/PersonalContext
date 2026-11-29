# Codex 接入

接入分为用户级只读指导和项目级自动维护。前者说明怎样查阅 `share` 知识，后者需要对项目、Vault 和 Hook 分别授权。CLI 在本机识别项目，客户端权限仍由 Codex 和操作系统控制。 [Codex 指导文件](https://learn.chatgpt.com/docs/agent-configuration/agents-md) · [Codex Hooks](https://learn.chatgpt.com/docs/hooks)

## 安装和验证只读指导

用 [安装指南](INSTALL.md) 准备 CLI 和一个已初始化的 Vault。在测试目录预览，再选择生产目标。通常使用 `CODEX_HOME`，未设置时使用用户目录下的 `.codex`。

```sh
pctx --vault /absolute/read-vault integration codex install --dry-run
pctx --vault /absolute/read-vault integration codex install --expect PRECONDITION
pctx --vault /absolute/read-vault integration codex status
```

把 `PRECONDITION` 换成预览返回值。检查管理块内的命令能从项目目录执行。更推荐使用已复核的稳定绝对入口。用 `--launcher` 指定入口时，在预览、安装、检查和卸载使用相同路径，并在 PowerShell 中用虚拟环境安装的 `pctx.exe` 作为可执行入口。标准安装的 `pctx.exe` 有完整 CLI 命令，用户指导仅约定只读调用。需要程序级固定边界时可用 MCP 或部署受限入口。

macOS 及其他使用 POSIX shell 的环境可构建独立的只读启动器。输出目录须存在，解释器路径须稳定且无空格。另给构建脚本加 `--memory` 可生成独立的维护启动器。

```sh
python3 -B scripts/build_codex_launcher.py --python /absolute/python3 --output /absolute/pctx-codex
pctx --vault /absolute/read-vault integration codex install --launcher /absolute/pctx-codex --dry-run
```

管理块保留原有指导，回执和备份在 Codex home 的 `.personalcontext/`。手动改动、覆盖文件或回执不匹配时先合并和核对。卸载使用 `integration codex uninstall --dry-run` 预览，再去掉 `--dry-run`。同样使用安装时选择的 Vault 和入口。项目 Hook 的操作另见 [自动维护](INSTALL.md#codex-项目自动维护)。

## 新会话和故障排查

- 新建一个位于登记目录的会话。首次相关任务通常尝试 `context resolve --audience share`。在工具记录核对 cwd、匹配状态及项目 ID。检索按需走 `context search`，未登记或歧义时只提供可分享的全局背景。
- `main` 的指导预览会在首次实质工作使用 `--onboarding substantive`。只有 `ask_enable` 和 `ask_register` 要求询问。操作者可显式提供经批准的 `--maintenance-vault`，让新版指导核对分离的维护库。旧部署需要先核对回执、备份和新版预览，再授权升级。
- 全局非空覆盖文件、客户端权限、目录冲突或回执变化可能影响加载。读取失败时继续原任务。工作区切换不会授予新的分享权限。
- 只读指导、项目状态和 Hook 实际触发需要分别验证。当前已验证范围见 [状态](STATUS.md)。厂商历史记录、旧账号和模型 API 不参与 PersonalContext 的核心运行。
