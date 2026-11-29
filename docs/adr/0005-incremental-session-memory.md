# ADR 0005 · 语义候选与 Git 检查点分工

状态为 v0.3.2 合成试验。生产环境继续运行经审核的只读入口。

在正常工作回合由当前模型提炼少量候选，项目指导限定协议。Stop 接受最后一条助手消息、会话 ID、回合 ID、会话 cwd 和 `stop_hook_active`。Hook 负责确定性校验和持久化。它返回中性的 JSON，已经由 Stop 继续执行的回合会跳过。不发模型请求、不读取 `transcript_path`。本机 CLI 已通过正常 Hook 信任与合成端点验证运行。 [Stop 输入和继续机制](https://learn.chatgpt.com/docs/hooks#stop)

`PreCompact` 可在压缩前获得会话标识和触发类型，当前无同等的最终助手消息。`SessionEnd` 可能推迟到用户退出或闲置。语义提取在当前工作回合中完成，由 Stop 接收。真实压缩验收单独安排。 [Hooks 事件](https://learn.chatgpt.com/docs/hooks#precompact)

Git 事实由程序生成。`SessionStart` 只记会话起点，无法隔离同一仓库里的并发工具。对受支持的直接 Git 命令，`PreToolUse` 记录仓库身份和 HEAD，由 `PostToolUse` 按同一会话、回合、工具 ID 和命令配对。程序读回真实 Git 对象，并验证工具输出中的提交前缀解析为新 HEAD、第一父提交等于基线。若 HEAD 变化而归属不明，候选仍待审且不关联为该会话的提交。配对失败不推断提交。基线保存在合成 Vault 内，超过一天的记录随下一次 Git 采集清理。 [PreToolUse](https://learn.chatgpt.com/docs/hooks#pretooluse) · [PostToolUse](https://learn.chatgpt.com/docs/hooks#posttooluse)

普通候选为 `local`，保留来源说明、会话、回合和捕获时间。审核状态记录冲突。只在槽位对应唯一已生效语义类型时规范化旧候选的 `conflict`；无法安全映射或不符合白名单的记录留在合成 Vault 的拒绝表中，且不会进入上下文。语言模型没有权限声明事实已经核验。

暂存、去重、质量评估和应用在同一写事务。普通候选按项目、类型、槽位、摘要和敏感级别去重；Git 按登记项目内的仓库身份与提交哈希去重。Git 分支分歧保持待审。已应用历史保留，通过新的已应用事件派生当前状态。生产 SQLite Schema 不变。真实 Vault 自动写入需要另行授权和部署设计。
