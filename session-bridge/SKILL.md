---
name: session-bridge
description: >-
  跨 AI Harness 纯只读会话上下文桥接器（Antigravity / OpenCode / Codex / Claude Code / T3 Code）。
  当需要在多个 AI 工具之间接力同一项目、查询另一工具的历史讨论与决策、安装/体检/卸载全局跨工具 Hook，或排查 session-bridge 时使用。
---

# `session-bridge` — 跨 Harness 纯只读会话桥接器

在不修改任何工具数据库、不维护第二份 handoff 真源的前提下，让 **Antigravity（桌面版 + T3 ACP）、OpenCode v2、Codex、Claude Code、T3 Code** 按当前项目目录自动读取彼此的最新对话进展。

## 工作原理

- **纯只读真源**：直接只读各 harness 原生 SQLite / JSONL，绝不反向写入任何历史库或项目仓库。
- **全局跨项目通用**：安装一次全局生效，运行时按当前工作区 `realpath` / `git rev-parse --show-toplevel` 自动隔离项目。
- **零噪声增量注入**：通过各家薄 Hook 在回合入口检测外部增量——无新动态时静默放行（0 token、不破缓存）；有新动态时仅注入 10~15 行紧凑摘要与按需深查命令。
- **水位缓存**：仅在 `~/.local/state/session-bridge/cursors/` 保存各会话已读水位（纯缓存，可随时清空）。

## 常用只读命令

```bash
# 列出当前项目在全部 5 个 harness 下的最近活跃会话
session-bridge list

# 查看其他 harness 自上次水位以来的未读增量（加 --ack 推进当前 CLI 水位）
session-bridge diff
session-bridge diff --ack

# 跨所有 harness 全文检索当前项目历史（Antigravity 走 FTS5，其余流式匹配）
session-bridge search "关键词"

# 按需精读某个会话的最近 N 轮或指定区段
session-bridge read --source antigravity --session <session_id> --tail 10
session-bridge read --source opencode --session <session_id> --from 100 --to 140

# 可选：为当前项目钉选/取消钉选主线会话（优先展示，不受默认 7 天窗口限制）
session-bridge pin --source antigravity --session <session_id>
session-bridge unpin --source antigravity --session <session_id>

# 一键体检（检查 5 个数据源、CLI 软链、4 家 Hook/Plugin 与 T3 软链）
session-bridge doctor
```

## 安装、自检与卸载（换机 / 升级后复用）

```bash
# 首次安装或 T3 升级后修复软链（幂等，自动备份并保护 Otty 等既有 Hook）
bash ~/.config/shared-skills/session-bridge/scripts/install.sh --install

# 仅体检，不修改任何文件
bash ~/.config/shared-skills/session-bridge/scripts/install.sh --check

# 可选：同时启用 PreToolUse 写操作前硬拦截（默认关闭，仅回合入口注入）
bash ~/.config/shared-skills/session-bridge/scripts/install.sh --install --gate-writes

# 干净卸载全部 Hook/Plugin 与软链（保留本 Skill 源码）
bash ~/.config/shared-skills/session-bridge/scripts/install.sh --uninstall
```

## 完整架构与排障文档

需要查看 5 大 harness 的本地路径、SQLite/JSONL Schema、新增第 6 个 harness 的扩展方式或排障细节时，读取同目录的 [README.md](./README.md)。
