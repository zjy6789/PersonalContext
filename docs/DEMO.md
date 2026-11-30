# Try a reviewed project memory

This demo runs on Python 3.11+ from the source checkout. It creates a temporary project and Vault, then deletes both on exit. It uses no Codex installation, model credentials, or network service.

```sh
python3 examples/quickstart.py
```

Windows PowerShell uses `py -3 examples/quickstart.py`.

```text
Before recording: matched project=demo, 0 items
After review: matched project=demo, 1 item
Decision: Use the same calibration baseline for every comparison.
Evidence: user_confirmed; source: user; state: current
Vault integrity: ok
```

The output above comes from the sample CLI run. The first lookup resolves a registered folder. The script then adds a synthetic decision, records explicit review, applies the event, and queries again. The second lookup returns the decision with its evidence status and source category.

```mermaid
flowchart LR
    A[Register project folder] --> B[Resolve empty context]
    B --> C[Add a decision]
    C --> D[Review and apply]
    D --> E[Resolve context with evidence]
```

The demo exercises the same CLI lookup used by the optional Codex integration. Automatic capture requires separate project configuration and Hook trust. See [installation and client setup](../README.md#quick-start) and [Codex integration](CODEX_INTEGRATION.md).

## 中文说明

演示用临时 Vault 录入并审核一项合成决定。第一次查询只识别项目，第二次可看到决定、来源类别和审核状态。运行结束会清理临时目录。真实项目接入和自动采集需要单独配置及授权。[中文快速开始](../README.zh-CN.md#快速开始)
