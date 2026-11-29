# 项目级自动记忆试运行

v0.3.3 已完成合成 Vault 工程验证。M3 真实试运行仅为已授权的 `personal-context` 项目启用自动维护，现有全局只读接入继续运行。

## 日常操作

工程命令用 `./pctx --vault "$vault"` 开头。下面的 `$project`、`$root`、`$device` 都指已登记的本机项目。审核一般按实验或开发阶段集中一次。队列默认显示最近 20 条待审，只采纳能核对的长期知识。语义事件始终保留 local 原始记录。如已单独处理客户端及资料传输授权，可在经核对的审批中加 `--project-context`，将这次审核版提供给有授权的项目客户端。当前生产自动接入仍使用 share。详见 [项目读取授权](adr/0007-client-scoped-project-context.md)。

```sh
./pctx --vault "$vault" memory status --project "$project"
./pctx --vault "$vault" memory review-brief --project "$project"
./pctx --vault "$vault" memory queue --project "$project" --limit 20
./pctx --vault "$vault" memory rejections --project "$project"
./pctx --vault "$vault" event reviews "$event"
./pctx --vault "$vault" source show "$source"

./pctx --vault "$vault" memory approve --project "$project" "$event" \
  --basis code_verified --source "$source" --note '已逐项核对代码与测试' --dry-run
./pctx --vault "$vault" memory reject --project "$project" "$event" --note '缺少数据依据'
./pctx --vault "$vault" memory withdraw --project "$project" "$applied_event" --note '当前事实需要重新复核'
```

每次最多审核 30 项，需同一项目，采纳用项目内已登记的完整来源 ID。需要采纳冲突候选时，先核对队列的 `related` 事件和证据，再用 `approve --resolve-conflict` 单条处理。冲突采纳会给原事实追加过时审核，两条原始记录继续保留。撤销采纳后的候选会让它停止进入自动上下文和新交换导出。此前已生成的文档副本保留其时间点内容，原事实需要人工复核才能重新成为当前状态。推测转正式结论须新增带证据的事实。

集中审核摘要默认显示 8 项，优先列出冲突、决策和有关证据，并保留来源与剩余数量。该命令用于阶段末按需查阅。

基本语义去重以项目、槽位和规范化摘要为准，不能判定任意改写等义。保持摘要短，只记录有来源的新进展，跳过查阅与闲聊。主库仅处理有限的待恢复批次，每次结构化提交最多四条候选。运行库每项目最多保存 128 个待提交批次和 100 条近期日志。同一会话的最终回复遇到满队列时，先移交一批当前会话的草稿，再尝试保留最终候选。无空间时报告 `inbox_full`，旧草稿继续保留。

## 安装预览

将候选 Hook 运行器放在工程之外受保护的本机路径。macOS 或 Linux 上可构建独立、仅开放 lifecycle 和 draft 的启动器。现有生产只读启动器继续独立运行。

```sh
python3 -B scripts/build_codex_launcher.py --memory \
  --python "$absolute_python_311_or_newer" --output "$new_versioned_launcher"
./pctx --vault "$vault" memory preview --project "$project" --project-root "$root" \
  --device "$device" --launcher "$new_versioned_launcher"
./pctx --vault "$vault" memory status --project "$project"
```

预览返回项目级指导原文、`.codex/hooks.json` 配置和策略指纹。默认 Git 可见性为 project。确实需要客户端用默认 share 范围自动读到低风险 Git 检查点时，需在预览与启用两条命令里明确提供 `--share-git`。语义待审和阶段草稿不对 share 开放。

正式试运行须先获授权。授权后按以下顺序发布。

1. 新建一致性 Vault 备份，记下返回的备份路径。用 `restore --dry-run` 验证到一个尚不存在的目录。将项目级指导原文件、已有 Hooks 和候选启动器哈希保存在仓库外的受保护目录。记录原文件不存在的情况。
2. 逐项审阅预览配置与现有项目设置。追加管理块并合并项目 Hook 条目。检测到同名、旧试验 Hook、重复来源或未经审阅的项目改动时先处理冲突。记下安装后这两份文件的哈希。保留生产全局配置。
3. 使用 Codex 本机界面信任该项目本次显示的确切定义。用刚核对的指纹启用。查看状态及安装文件。其他项目无需配置。

```sh
./pctx --vault "$vault" backup
./pctx restore "$backup" --to "$unused_restore_directory" --dry-run
./pctx --vault "$vault" memory policy --project "$project" --project-root "$root" --device "$device" \
  --mode enabled --expect "$reviewed_fingerprint"
./pctx --vault "$vault" memory status --project "$project"
```

## 暂停和回滚

```sh
./pctx --vault "$vault" memory pause --project "$project"
./pctx --vault "$vault" memory resume --project "$project"
./pctx --vault "$vault" memory recover --project "$project"
./pctx --vault "$vault" memory policy --project "$project" --project-root "$root" --device "$device" --mode off
./pctx --vault "$vault" memory discard-retired-drafts --project "$project" --dry-run
```

暂停时保留草稿。`resume` 只恢复原有登记、项目范围与分享设置。两条快捷命令可加 `--dry-run` 预览。启用时才执行 `recover`，用于恢复其他会话中已持久化但尚未入列的草稿，每次最多 8 批。完全关闭后旧草稿退出自动恢复范围，重新启用须核对安装预览。只有明确确认删除这些未成为正式知识的草稿时，才移除 `discard-retired-drafts` 的预览标记。关闭后比较安装时记录的哈希，移除项目管理块和这七个 Hook，恢复旧配置或移除试运行前没有的文件。发现用户改动时只合并复核过的改动。必要时从 Codex 的 Hooks 界面撤销信任。现有只读启动器继续服务。

停止写入一般只需关闭策略和撤销项目接入，保留试运行期间产生的记录，错误记录用撤销入口处理。如果 Vault 本身需要恢复，用 `restore` 发布验证后的备份到新的路径并先检查数据，原路径保留。主库备份不包含 `.state/memory-runtime.sqlite3`，有待恢复草稿时可在暂停后另做仅限本机的 SQLite Online Backup 快照。主库还原到新位置后原策略默认失效。运行日志和待恢复草稿不适合放入 Git 或交换包。

## 已验证与待验证

本机 Codex App Server 通过官方生命周期接口连接回环合成模型端点。已观测 PostToolUse 持久化阶段草稿，真实中断把草稿补入待审，正常 Stop 保存语义候选，真实手动压缩触发 PreCompact，压缩后的 SessionStart 提示进入下一次模型请求。随后实际执行只读 CLI，返回合成已审核决定。会话结束触发 SessionEnd。模型端点响应是预设的合成数据。

登录态 Desktop 的压缩和中断留作正常使用观察。遇到自然压缩或取消时，核对运行记录、后续项目解析和已暂存候选是否只入列一次。App Server 的压缩恢复证据单独记录。

客户端强制退出时可能没有 Hook 回调，已持久化的草稿可在 resume 或显式恢复时处理。从未交给 Hook 的内容需要原会话再次提供。数据库完全无法读取时无法确认授权，自动维护停止。真实 Token 开销、登录态 Desktop 的手动压缩和退出、Windows 新启动器仍待单独验证。
