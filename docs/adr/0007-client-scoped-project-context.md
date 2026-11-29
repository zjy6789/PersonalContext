# ADR 0007 · 项目知识读取授权

状态为 M3 权限逻辑与 App Server 适配入口已实现。生产自动读取继续使用 share。

## 读取规则

三个独立条件同时成立时，客户端适配器才可读取项目范围的知识。

1. 从客户端验证过的会话目录和本机设备发现唯一项目。需要路径匹配，显式项目 ID、名称候选和仅凭 Git 身份识别不能开启此权限。
2. 操作者在本机 Vault 登记该项目、位置、接收客户端和工作区，查阅预览后确认写入。现有写入策略不会自动授权读取，恢复到新路径的 Vault 也不沿用授权。
3. 当前客户端适配器独立验证接收方和工作区身份。数据库检查与读取使用同一事务，每次查询重新比对。读取权限不随模型文本、历史摘要或工作区切换迁移。

授权后可添加本项目已应用且当前有效的 project 事件。仍只返回 share 的全局背景。其他项目、未明确选择用于上下文的 local 事件、待审、未验证推测、过时及未获本地复核的交换声明均不进入扩大后的项目上下文。缺少可信信息时保留默认 share 行为。

自动采集的语义事件保留原始 local 记录。人工核对来源后，可以用 `memory approve --project-context` 将该次审核版纳入本项目上下文。这个选择只对同样经过验证且已有项目读取授权的客户端有效。后来新增的复核版本需重新确认，撤销后停止返回。share、普通本地项目读取和交换导出都不会因此扩大。

`context access grant --dry-run` 供本地审阅配置。生效需 `--expect`，撤销用 `context access revoke`。两种操作都只更改权限记录，知识内容和写入策略不变。仓库 CLI 保留本机操作者显式的项目查阅。新构建的默认 Codex 启动器拒绝普通调用切换到 project。

一次只需验证一条知识时，授权和撤销都加 `--event <完整事件ID>`。单条授权五分钟后失效，只有同样指定该 ID 的读取才可使用，不开放项目范围搜索。正式知识的审核记录可独立保留。

```sh
./pctx --vault "$synthetic_vault" context access grant --dry-run \
  --project "$project" --device "$device" --project-root "$project_root" \
  --client "$verified_client" --workspace "$verified_workspace_uuid"
```

## 客户端接入条件

`VerifiedSession` 是进程内接口，由可以验证接收方的可信适配器构造。CLI 没有传入相同凭证的参数。它不是操作系统安全边界，同一用户权限下可自行读取数据库的程序不在这个控制范围内。

现有 Hook 提供会话 ID、cwd 和模型信息。本机 Codex 0.171.0-alpha.13.2 的实验版 App Server 契约在 `account/read` 中包含 `workspaceRouting`。只读实测取得当前 ChatGPT 后端的工作区 UUID，且未发起模型回合。标准契约未列出该字段，因此适配器必须容许字段缺失，工作区显示名仅供显示。 [Codex Hooks 通用输入](https://learn.chatgpt.com/docs/hooks#common-input-fields) · [Codex App Server](https://developers.openai.com/codex/app-server)

`app_server_context` 为由调用方独占的 App Server 连接生成本地只读上下文。按同一连接的 `thread/read` 获取会话目录与提供商，再比较 `config/read` 的 ChatGPT 登录限制和固定工作区与 `account/read` 的活动路由。对于 OpenAI 提供商，只有官方 ChatGPT 后端和完全一致的工作区 UUID 才能申请项目范围。调用方必须固定启动配置，确保该连接无法在读取到交付之间切换账号、工作区或模型提供商。应用层不得把另一个进程的 `account/read` 当作 Desktop 会话的身份凭证。

`app_server_turn` 由该调用方在同一连接开启正常模型回合。它只通过 `turn/start.additionalContext` 提供标为 `untrusted` 的有预算上下文，重复的内容指纹可省略。向模型交付项目范围资料默认关闭，需要调用方另外取得用户授权。无单独交付授权时，保持 share。单条试验可限定完整事件 ID，在查询源头排除其他资料。调用方法没有提供单轮切换模型提供商、工作区或工作目录的参数。实际本机 App Server 加回环模型的试验确认合成摘要进入正常模型请求，同时与开发者和系统指令分开。

实际试点没有固定工作区，已确认同连接只读取默认 share。Desktop 仍需受支持的接入点或独立、固定工作区的受控客户端，另外须获得用户对项目内容及接收方的明确授权后才可向模型交付。

## 验证

合成仓库用同一工具调用前后证据生成已审核 Git 检查点。合成 Stop 候选在经人工确认的审核流程中附加项目来源及发布范围。独立的合成会话能查得这两类新记录及其来源。验证覆盖待审、默认 share、错误客户端或工作区、未固定工作区、无活动路由、非官方后端、歧义、后续复核版本和撤销。App Server 适配器的扩大范围分支只在合成协议上验证。
