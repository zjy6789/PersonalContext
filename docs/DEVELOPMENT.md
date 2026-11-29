# 开发和维护

程序需要 Python 3.11+，测试入口为 `PYTHONPATH=src python3 -m unittest discover -s tests -v`。在 Windows PowerShell 中可先运行 `$env:PYTHONPATH="src"`，再运行 `py -3 -m unittest discover -s tests -v`。

新维护者从 [交接清单](HANDOFF.md) 开始。只需核对通用客户端入口时，用 `PYTHONPATH=src python3 -B -m unittest discover -s tests -p 'test_client_protocol.py' -v`，该套用例启动本地 CLI 并使用临时 Vault。

新增采集器时，在 collect.py 定义输入格式和最小读取字段，将结果交给统一清单校验及入库事务。依照来源域确定共同身份与观测版本。至少覆盖损坏输入、重复导入、跨设备识别和范围限制。对于实际格式变化先在用户批准范围内核对 schema。

日常维护检查 `pctx status` 和 `pctx validate`。重新采集使用原项目 ID、设备 ID 与目录。注册新增位置后重跑对应来源以补建关联。多工作区遇到冲突时保存出处，审核人员决定哪些更新应成为当前状态。

## Git 提交前检查

`git status --short --untracked-files=all` 查看内容，`git check-ignore -v --no-index <路径>` 核对规则。首次提交的历史清单在 [commit-files.txt](commit-files.txt)。检查当前暂存区用：

```sh
python3 -B scripts/check_git.py
git config --local --get core.hooksPath
```

本仓库采用 `.githooks/pre-commit`，接收新克隆后可通过 `git config --local core.hooksPath .githooks` 启用。提交前检查读取暂存区 blob，支持识别常见明文凭据、私钥、SQLite 文件和个人会话导出 ZIP/JSON。检查只报告命中的路径和类型，每文件上限为 16 MiB。规则无法识别所有形式的秘密，正常测试数据可用合成 JSON 或在临时目录生成。按审阅清单逐项暂存后，再运行 `python3 -B scripts/check_git.py` 检查实际暂存内容。

## 备份与恢复演练

```sh
./pctx --vault /absolute/demo-vault backup --directory /absolute/demo-backups
./pctx --vault /absolute/demo-vault backup list --directory /absolute/demo-backups
./pctx restore /absolute/demo-backups/pctx-backup-example --to /absolute/demo-restored --dry-run
./pctx restore /absolute/demo-backups/pctx-backup-example --to /absolute/demo-restored
./pctx --vault /absolute/demo-restored validate
```

恢复目标的父目录应存在，目标本身须为新路径。预览会在临时目录校验整个备份，清理临时目录后返回。完整恢复后再比对项目、来源、事件和上下文，在确认前可继续使用原 Vault。上下文由恢复出的事件重新构建，生成时间按当次调用计算。备份清单的文件列表与哈希用于校验，`backup list` 只检查清单结构。备份包括 `imports/summary.json` 或 `imports/*-summary.json` 中符合结构的摘要，跳过的导入项会计数。

## 交换格式

```sh
./pctx --vault /absolute/demo-vault export --project demo --output /absolute/demo-exchange.json
```

文件为 UTF-8 JSON。接收方先检查 `format=personalcontext.exchange` 和 `version=1`，用项目 ID 和来源 ID 连接三个数组。`events.project_id` 可为空，表示全局事件。`events.sources` 中 `type=asset` 时附来源 ID。人工引用使用 `user`、`review` 或 `gap` 类别。`sources.project_ids` 仅含本次导出的已登记项目。默认 `share`，可显式扩大到 `project` 或 `local` 级事件，三种模式均省略设备和原始定位。省略 `--project` 会列出全部项目。指定项目时也会纳入符合分享范围的全局事件。将文件交给其他客户端前应检查项目标题和事件摘要的实际内容。
