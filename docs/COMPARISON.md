# Choosing a project memory or agent memory tool

Research date: 2026-12-01. Entries summarize official documentation and repository licenses. These are workflow comparisons; performance and undocumented capabilities were not independently tested. “Unverified” means this comparison found insufficient evidence for that specific workflow.

## Start with your workflow

| If you need… | Start with… |
| --- | --- |
| A local, reviewed project record that a fresh Codex session can read, with selective handoffs to trusted devices or clients | PersonalContext |
| A Markdown-first knowledge base that humans and agents can edit through MCP | Basic Memory |
| A filesystem-style context layer for agent resources, memories, and skills with semantic retrieval | OpenViking |
| An application memory SDK or memory service for integrating with your own agents | Mem0 or MemOS |
| A temporal knowledge graph or a knowledge ingestion and retrieval pipeline | Graphiti or Cognee |
| Automatic session capture and retrieval centered on a supported coding-agent plugin | Claude-Mem |

## Comparison

| Project and license | Setup, model services, and local data | Project context, device and client handoff | Provenance and review |
| --- | --- | --- | --- |
| [PersonalContext](../README.md), MIT | Python CLI and local SQLite. Core reads, writes, review, backup, and exchange need no model API. Optional Codex capture uses the configured client. | Directory or Git identity selects registered projects. Mac/Windows sync uses configured, approved scopes. Local read-only MCP, CLI, Markdown, and Exchange JSON support client handoff. | Source references, evidence state, review, conflict tracking, and revoke. |
| [Basic Memory](https://github.com/basicmachines-co/basic-memory), AGPL-3.0 | Local CLI and Markdown with indexes; managed cloud is offered. Semantic search is available; exact model dependencies depend on the mode. | Project-scoped tools and read/write MCP; its hosted option advertises cross-device sync. | Linked Markdown, observations, and navigation; a separate evidence-state approval queue was not verified. |
| [OpenViking](https://github.com/volcengine/OpenViking), AGPL-3.0 | Open-source server and SDK. Semantic processing uses configured embeddings; local storage and self-hosting are documented. | Directory and session scopes, SDK/HTTP and client plugins. A personal two-device approved-record workflow was not verified. | Inspectable source trees, layered summaries, and session memories. User review behavior depends on the workflow. |
| [Mem0](https://github.com/mem0ai/mem0), Apache-2.0 | Library, self-hosted server, and hosted platform. OSS configurations select model/embedding and vector-store backends. | Memory filtered by application entities such as user or agent. API/SDK interfaces; Codex folder identity and approved peer sync were not verified. | Memory APIs and history are documented; an operator evidence-review queue was not verified. |
| [MemOS](https://github.com/MemTensor/MemOS), Apache-2.0 | Open-source memory stack with model/backend configuration and separately offered cloud services. | APIs and integrations serve agent memory and reusable skills. Personal project-folder matching and selective device sync were not verified. | Memory organization and retrieval are documented; a comparable approval queue was not verified. |
| [Graphiti](https://github.com/getzep/graphiti), Apache-2.0 | Python temporal graph framework with supported graph databases and configured LLM/embedding providers. | Applications add episodes and query a graph; integrations include MCP. A personal project-folder or peer sync workflow was not verified. | Episodes and time-aware facts support traceability. Operator review workflow is application-specific or unverified. |
| [Cognee](https://github.com/topoteretes/cognee), Apache-2.0 | Python ingestion and retrieval pipeline with configured LLM/embedding processing and storage options. | Datasets, API and MCP are documented. Automatic Codex repo matching and selective device sync were not verified. | Graph-based retrieval and source context; a comparable decision approval queue was not verified. |
| [Claude-Mem](https://github.com/thedotmack/claude-mem), Apache-2.0 in repository metadata | Coding-agent integrations with hooks, model-assisted compression, and a local worker/store. Consult its license for component-specific notices. | Captures and retrieves session context for supported clients. A cross-device approved-project handoff was not verified. | Session observations and history are retrievable. An evidence-state approval queue was not verified. |

See the upstream projects for current setup requirements and license terms. PersonalContext currently uses deterministic keyword retrieval, scoped snapshot exchange, and user-configured adapters. It is intended for personal research and development workflows and requires explicit setup for automated capture, sync, and client access.

## 中文选型摘要

需要在 Mac 和 Windows 间延续同一个项目、在 Codex 开工时读取已审核决定、且希望保留 SQLite 与来源控制，可优先试 PersonalContext。以 Markdown 为主并希望 AI 双向编辑笔记，可看 Basic Memory。需要语义检索和资源层级可看 OpenViking；集成应用记忆可看 Mem0 或 MemOS；需要知识图谱可看 Graphiti 或 Cognee；偏重编程会话自动采集可看 Claude-Mem。上表只比较查证过的工作流。
