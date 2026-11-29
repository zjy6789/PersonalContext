# 自动增量记忆的合成试验

项目内指导让同一个 Codex 回合提炼语义候选。Stop 只处理最终消息末尾的一行结构化数据。普通闲聊、单纯查阅或没有长期价值的任务省略该行。Git 检查点由工具前后的 Hook 采集。所有 Hook 只读取当前调用的输入，既有项目文件和历史对话保持原样。

在独立的 `CODEX_HOME` 和已登记的合成工程中测试。为合成 Vault 注册本机设备、项目 ID 及本地目录。原生 Codex 要求信任非托管 Hook 的具体命令。审阅后只在试验配置的 `/hooks` 中信任。使用独立的认证或本地合成模型响应，保留现有权限策略。 [Codex Hooks 配置和信任](https://learn.chatgpt.com/docs/hooks#review-and-trust-hooks)

## 模型提交协议

在合成项目的指导中要求模型完成任务后自行判断有没有值得保留的变化。符合时最多提取四条简短候选，用自己的话概述。避免原始实验数据、历史提示、密钥和原始对话，避免复刻资料中的结构化标记。项目、会话、回合、记录时间和发布范围由工具负责，候选只含 `kind`、`slot` 和 `summary`。

```text
<!-- pctx-memory-v1 {"schema":1,"candidates":[{"kind":"state","slot":"validation-status","summary":"已添加合成检查入口，结果待人工核对。"}]} -->
```

`state`、`decision`、`experiment` 和 `preference` 使用稳定的主题 `slot`。使用 `state` 记录当前回合完成的实现进展，使用 `decision` 记录用户明确选择或仍待批准的设计路线。`knowledge`、`todo`、`hypothesis` 和 `gap` 可按需提供 `slot`。冲突使用原有语义类型和槽位，由程序追加冲突审核状态。旧候选中的 `kind=conflict` 只有在同一槽位存在唯一已生效语义类型时才可规范化。其他非法候选写入本地拒绝记录，可用 `pctx memory rejections --pilot-vault /absolute/synthetic-vault` 查看原因及经安全过滤的字段，并经正常人工审核重新录入。`git_commit` 由程序产生，Stop 拒绝模型提交的 Git 类型。客户端是否隐藏 HTML 注释由渲染方式决定。

## Hook 配置与审核

在独立试验 `CODEX_HOME` 创建如下 `hooks.json`，替换示例的绝对路径和合成设备 ID。使用仓库 CLI，生产的 `pctx-codex` 启动器只支持已有只读入口与接入管理。

```json
{
  "hooks": {
    "PreToolUse": [{
      "matcher": "Bash",
      "hooks": [{
        "type": "command",
        "command": "/absolute/python3 -B /absolute/repo/pctx memory git-hook --pilot-vault /absolute/synthetic-vault --project-root /absolute/synthetic-project --device pilot-mac",
        "timeout": 4
      }]
    }],
    "PostToolUse": [{
      "matcher": "Bash",
      "hooks": [{
        "type": "command",
        "command": "/absolute/python3 -B /absolute/repo/pctx memory git-hook --pilot-vault /absolute/synthetic-vault --project-root /absolute/synthetic-project --device pilot-mac",
        "timeout": 6
      }]
    }],
    "Stop": [{
      "hooks": [{
        "type": "command",
        "command": "/absolute/python3 -B /absolute/repo/pctx memory stop --pilot-vault /absolute/synthetic-vault --project-root /absolute/synthetic-project --device pilot-mac",
        "timeout": 4
      }]
    }]
  }
}
```

每个 Hook 明确限定一个登记的合成项目根。Git Hook 支持直接在登记根运行带 `-m` 或 `--message` 的单次 `git commit`，也支持以 `&&` 和指定的 Git 子命令串联。脚本、目录切换和复合 shell 语法暂不采集。程序只在项目、仓库、工具、提交对象、工具结果和父提交均匹配时核验归属。并发导致归属不明的 HEAD 观察保持待审，缺失基线时跳过。`--share-verified` 仅允许分享 `git-hook` 核验的 Git 检查点，默认检查点范围为 `project`。

普通候选始终为 `local`，进入人工审核。用 `event list --status pending --project <id>` 和 `event reviews <id>` 查看候选及冲突。人工核对后可用现有 `event review` 和 `event apply` 追加评估并应用。需授权分享的新摘要走既有显式录入流程。

重放合成 Hook JSON 时，可加 `--report` 查看事件计数和状态。真实 Hook 配置省略该参数，标准输出为中性的 `{}`。SQLite 事务保证不完整批次回滚，锁短时不可用便让回合正常结束。重试修复环境后可再次送同一合成输入。应用通过的 Git 检查点由之后的 `context resolve` 读取。查询已审核的记录时，优先答复 `resolve` 已提供的内容和来源。仅在记录缺失且任务需要时直接核对 Git，并说明证据来自 Git。不兼容的 Git 分支检查点和与生效主题冲突的普通候选留待复核。

## 验收范围

原始 CLI 合成端点试验验证了 Stop 与事务。第一次真实 Desktop 合成验收固定六条目标记录，命中三条。两条 Git 检查点漏采，冲突候选类型不匹配，独立新会话亦未从 Vault 读到该检查点。可靠性复测沿用同一固定基准，需同时核对工具调用、Hook 审计和合成 Vault，具体结果见 [开发状态](STATUS.md)。实际 Desktop 的生产只读状态已独立验收。
