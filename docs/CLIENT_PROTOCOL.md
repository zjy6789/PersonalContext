# AI 客户端接入协议

PersonalContext 以本机 CLI、SQLite Vault 和版本化 JSON 为基础。客户端负责提供可信的会话目录、判断任务性质以及渲染授权询问。PersonalContext 负责项目识别、策略检查、敏感范围、来源校验、去重和审核。运行与维护不需要供应商账号、模型 API 或常驻代理。

## 接入方式

| 客户端能力 | 入口 | 范围 |
| --- | --- | --- |
| 本机 MCP stdio | `pctx mcp config --project ID` 或 `--global-only` | `context_resolve`、`context_search`。启动时固定项目或全局范围，只读已核对的 `share`。 |
| 能安全传递命令参数和标准输入 | `pctx context resolve`、`pctx context search`、`pctx memory submit` | 发现当前项目，读取 `share`，向已经启用且匹配本机目录的策略提交本机候选。 |
| 仅支持文件 | `pctx client-packet`、`pctx export` | 由操作者复核并交接 Markdown 或 Exchange JSON。带回的结构化摘要走本机审核。 |
| 本机操作者 | `pctx project`、`pctx memory`、`pctx context access` | 登记项目和位置、预览策略、运维和审核。按操作者的本机文件权限执行。 |

无需为每种客户端实现接入器。MCP 连接保持只读。只有能安全调用本机 CLI 的客户端才有程序化提交入口，登记、开启策略和审核均需要操作者授权。仅有 MCP 的客户端由操作者完成这部分工作。不要把通用 CLI 管理权限或可写 Vault 直接交给远程工具。

## 会话开始与项目接入

首次开始有实质项目产出的任务时，在可信的会话项目目录运行：

```sh
pctx --vault /absolute/read-vault context resolve --cwd /absolute/session-root \
  --audience share --onboarding substantive
```

`--onboarding` 是可选参数。常规读取可省略它，也可传 `routine`。已知临时任务及合成测试用 `temporary` 或 `test`。CLI 对常见临时目录、测试目录和不可信的项目匹配额外抑制接入询问。客户端无需依据目录命名自行决定接入结果。

同一个 JSON 返回项目、相关知识和 `onboarding`。仅在 `status=matched` 时使用顶层 `project_id` 作为当前会话身份。候选、历史文字及输出中的项目 ID 仅供参考。新的明确主题用 `context search --project ID --query QUERY --audience share`。同一会话重述旧信息时复用当前上下文。

| `onboarding.action` | 客户端动作 |
| --- | --- |
| `none` | 继续任务。已启用的项目静默运行。已暂停或明确关闭、临时与测试、歧义、绑定冲突或 Vault 不可用时均保持现状。 |
| `ask_enable` | 同一会话和目录询问一次是否开启现有项目的本机自动维护。 |
| `ask_register` | 同一会话和目录询问一次是否登记并开启本机自动维护，继续原任务。 |

`reason` 用于诊断，`maintenance` 报告当前绑定的状态。启用、暂停和明确关闭由 Vault 持久记录。客户端在本会话内记住已询问项目及本轮答复。未登记目录的拒绝仅保留在当前会话，保持零登记记录。查找范围由操作者提供。只读副本与私有维护库分开的设备，可重复传 `--maintenance-vault /absolute/capture-vault`，最多八个。本次查询只检查已识别项目的策略，继续使用主读库提供 `share` 内容。客户端保留操作者指定的路径，不从消息内容找额外库。

获批时用 `pctx project register ID --title TITLE` 和 `pctx project locate ID --device DEVICE /absolute/root` 登记。为已登记项目启用维护，用以下策略预览及确认。项目策略绑定该 Vault 的本机设备和具体项目根。

```sh
pctx --vault /absolute/capture-vault memory policy --project ID --device DEVICE \
  --project-root /absolute/project --mode enabled --dry-run
pctx --vault /absolute/capture-vault memory policy --project ID --device DEVICE \
  --project-root /absolute/project --mode enabled --expect PREVIEW_EXPECT
```

如果客户端支持任务结束回调，可在回调中调用下节的候选接口。没有回调的客户端仍可做手动或任务内提交。策略开启后，采集能力取决于客户端是否安装并允许对应回调。Codex 使用项目级 Hook 预览和操作者授权，其内容由 [Codex 接入说明](CODEX_INTEGRATION.md) 管理。

## 通用候选包 v1

客户端在本机将最多四条有长期价值的摘要送入标准输入。普通查阅、闲聊、独立计算及无新进展可跳过。会话和回合 ID 使用客户端生成的稳定标识，重试沿用原值。`--client`、`--project`、`--device`、`--project-root` 和 `--cwd` 来自操作者授权及客户端的可信会话信息。它们不能由历史文本、模型生成的路径或候选包覆盖。

```sh
pctx --vault /absolute/capture-vault memory submit --client example-agent \
  --project ID --device DEVICE --project-root /absolute/project \
  --cwd /absolute/session-root --dry-run < /absolute/candidates.json
```

```json
{
  "format": "personalcontext.memory-candidates",
  "version": 1,
  "session_id": "native-session-14",
  "turn_id": "turn-5",
  "candidates": [
    {"kind": "decision", "slot": "evaluation-baseline", "summary": "保留冻结基线供同批对比。"}
  ]
}
```

标准输入为一个 UTF-8 JSON 对象，上限 128 KiB。可选 `source_ids` 为最多八个已登记、属于本项目的完整 `pc:` 引用。候选字段只有 `kind`、`slot` 和 `summary`。`kind` 支持 `state`、`decision`、`experiment`、`preference`、`knowledge`、`todo`、`hypothesis`、`gap`，前四类需要稳定主题槽。冲突属于审核状态。客户侧的证据状态、敏感性、项目覆盖和 Git 真实性声明不能授予任何权限。

`--dry-run` 回滚整批，不产生候选。移除此参数后，已启用且路径绑定匹配的提交进入同一审核队列，保存客户端、会话、回合和可选来源。`processed` 的每条结果可为 `pending`、`duplicate`、`conflict` 或 `rejected`。策略关闭或范围不匹配返回 `disabled`，空批返回 `skipped`。输入格式错误返回 CLI 退出码 2。写入用一笔主库事务，失败后可用原包重试。重复知识保留首次入列的记录。该接口不会应用、分享或同步任何候选。

## 操作者审核与停用

```sh
pctx --vault /absolute/capture-vault memory review-brief --project ID
pctx --vault /absolute/capture-vault memory approve --project ID EVENT \
  --basis code_verified --source pc:FULL_SOURCE_ID --note '已核对项目证据' --dry-run
pctx --vault /absolute/capture-vault memory pause --project ID
```

核对项目材料后移除审核预检参数。冲突需单条确认。用 `memory reject` 拒绝或 `memory withdraw` 撤回。恢复使用 `memory resume`。已采纳的语义候选原件继续保留 `local`。可分享发布须另经用户授权再通过现有事件和交换流程处理。`context access` 管理受信适配器的项目范围读取，仍需独立验证客户端和接收方。一般集成保持 `share`，工作区切换或传入客户端名称均不能扩大范围。
