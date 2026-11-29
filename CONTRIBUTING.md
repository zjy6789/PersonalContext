# 贡献指南

感谢你帮助维护 PersonalContext。先用临时 Vault 复现问题，记录操作系统、Python 版本、Git 版本或提交、执行命令和预期结果。客户端问题请附脱敏的版本信息和状态字段。

- 从 [维护交接](docs/HANDOFF.md) 和 [架构](docs/ARCHITECTURE.md) 了解边界。修改聚焦一个问题，保留现有 CLI、交换格式和 SQLite 兼容性。
- 新测试使用合成夹具和仓库之外的临时 Vault。涉及数据格式、依赖或权限变化时，同步更新文档及必要的架构决策。
- 启用本机提交检查 `git config --local core.hooksPath .githooks`，只暂存确认需要的文件。

```sh
python3 -B -m unittest discover -s tests -v
git diff --cached --check
python3 -B scripts/check_git.py
```

从尚未安装的源码运行测试时，先设置 `PYTHONPATH=src`。Windows PowerShell 使用 `$env:PYTHONPATH = 'src'` 和 `py -3`。

公开报告仅使用合成或明确获准的脱敏材料。安全问题通过 [安全报告流程](SECURITY.md) 反馈。供合并的贡献适用本项目的 [MIT 许可证](LICENSE)。
