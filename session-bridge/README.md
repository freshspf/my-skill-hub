# `session-bridge` 完整设计、运维与扩展手册

> 本文档面向**未来的你**以及**任何接手排查/扩展本工具的 AI Agent**。

## 1. 为什么这样设计

多工具并用（例如 Antigravity 订阅额度紧张时切 OpenCode / Codex / Claude Code / T3 Code，或未来更换主力订阅）时，最容易出现两类问题：
1. **双写漂移**：如果手动或用 `Stop` Hook 往共享 handoff 文件里写摘要，就会制造第二份真源，很快与真实对话脱节。
2. **上下文爆炸**：如果把旧会话全量塞进新会话，几百万字符既装不下，又每轮破坏 Prompt Cache。

因此 `session-bridge` 采用 **「纯只读多 Adapter + 本地轻量水位缓存 + 薄 Hook 增量注入」**：
- **零反向写回**：所有 harness 原本就会自动落盘 SQLite / JSONL，本工具只读不写。
- **五端完全对称**：每个 harness 既是数据源，也是消费者；以后哪怕停掉 Antigravity 全切 Codex 或 Claude Code，机制原封不动生效。
- **全局跨项目隔离**：安装在全局，按 `git rev-parse --show-toplevel`（非 Git 目录按 `realpath`）自动隔离项目，零 per-project 配置。
- **默认零工具调用开销**：默认 `gate_mode = "inject_only"`，仅在会话开始/每轮首次调用模型前检查；无外部新动态时返回 `{}`（0 token 注入、不注册 `PreToolUse`、不拖慢普通工具调用）。

---

## 2. 文件布局

```text
~/.config/shared-skills/session-bridge/   (真身: ~/Gitroom/my-skill-hub/session-bridge/)
├── SKILL.md                              # Skill 发现入口与日常命令速查
├── README.md                             # 本手册（架构 / Schema / 扩展 / 排障）
├── references/
│   ├── antigravity-plugin/               # Antigravity plugin.json & hooks.json 模板
│   └── opencode-plugin.js                # OpenCode v2 零依赖 ESM 插件模板
└── scripts/
    ├── bridge.py                         # CLI + Hook 入口（~/.local/bin/session-bridge 软链目标）
    ├── db_utils.py                       # 只读 WAL 安全封装、路径归一化、脱敏截断
    ├── models.py                         # SessionMeta / Turn / SearchHit + 配置/水位读写
    ├── install.sh                        # 幂等安装 / 自检 / 卸载脚本
    ├── adapters/
    │   ├── __init__.py                   # BaseAdapter 抽象接口
    │   ├── antigravity.py                # Antigravity Desktop + T3 ACP
    │   ├── opencode.py                   # OpenCode v2 (+ v1 兜底)
    │   ├── codex.py                      # Codex state_*.sqlite + thread_history_*.sqlite
    │   ├── claude.py                     # Claude Code ~/.claude/projects/*/*.jsonl
    │   └── t3.py                         # T3 Code statev2.sqlite (+ provider_thread 自身去重)
    └── tests/
        └── test_session_bridge.py        # 隔离 fixture 单元测试
```

**运行时状态目录（仓库外，不进 Git）**：
- `~/.local/state/session-bridge/cursors/<project-key>/<harness>-<session>.json`：记录某会话已读水位（删掉整个目录完全无害，仅相当于下次重新对齐一次）。
- `~/.config/session-bridge/config.json`（可选，不存在时使用默认值）：

```json
{
  "gate_mode": "inject_only",
  "max_age_hours": 168,
  "max_sessions_in_brief": 3,
  "max_turns_per_session": 3,
  "max_inject_chars": 2600,
  "ignore_sources": [],
  "pins": {
    "/Users/joer/Gitroom/Notes": [
      {"source": "antigravity", "session_id": "d3212fa2-06bd-4e0a-9d3f-87f68c2c5d71"}
    ]
  }
}
```

---

## 3. 5 大 Harness 本地存储 Schema 备忘（已实测）

| Source | 本机路径 | 关键表 / 文件格式 | 单调水位字段 | 子会话过滤依据 |
|---|---|---|---|---|
| `antigravity` | `~/.gemini/antigravity/` | `conversation_summaries.db` (`conversation_summaries`, `conversations_fts`) + `brain/<id>/.system_generated/logs/transcript.jsonl` | `step_index` | `parent_conversation_id` / `nesting_depth > 0` |
| `antigravity-t3` | `~/.t3/userdata/providers/antigravity/*/antigravity-acp/` | 与 Antigravity 桌面版完全一致 | `step_index` | 同上（与桌面版按 `session_id` 自动去重） |
| `opencode` | `~/.local/share/opencode/opencode.db` | v2: `session_v2`, `session_message`, `session_part` (`type='text'`)；v1 兜底: `session`, `message`, `part` | `seq` (v2) / 行序 (v1) | `parent_id IS NOT NULL` / `time_archived IS NOT NULL` |
| `codex` | `~/.codex/state_*.sqlite` + `thread_history_*.sqlite` | `threads` (`cwd`, `rollout_path`), `thread_spawn_edges`, `thread_items` (`item_json` 中 `userMessage` / `agentMessage`) | `rollout_ordinal` | `child_thread_id IN thread_spawn_edges` |
| `claude` | `~/.claude/projects/<encoded-cwd>/*.jsonl` | 逐行 JSON：`custom-title`、`user`、`assistant`（仅提取 `type='text'` 块） | JSONL 行号 | `isSidechain == true` |
| `t3` | `~/.t3/userdata/statev2.sqlite` | `projection_projects`, `orchestration_v2_projection_threads`, `orchestration_v2_projection_messages` (`payload_json.text`), `orchestration_v2_projection_provider_threads` | `rowid` | `deleted_at` / `archived_at`；并自动排除当前原生会话所属的 T3 线程 |

### 只读 WAL 安全策略 (`db_utils.py:open_sqlite_ro`)
1. 先尝试 `file:<path>?mode=ro` + `PRAGMA query_only = ON`。
2. 若目标库为已关闭 WAL 且无 `-shm`（Antigravity 桌面版常见）：
   - 无非空 `-wal` → 自动回退 `mode=ro&immutable=1`；
   - 有非空 `-wal` → 临时复制 db + wal + shm 到 `TemporaryDirectory` 后只读查询并立即销毁。
   - **全程保证对原库零写入、零锁争用。**

---

## 4. 全局 Hook / Plugin 注册落点

| Harness | 实际接入点 | 触发事件 | 保护既有配置机制 |
|---|---|---|---|
| **Antigravity Desktop** | `~/.gemini/config/plugins/session-bridge/` (`plugin.json` + `hooks.json`) | `SessionStart`, `PreInvocation` (`invocationNum == 0`) | 独立插件目录，可随时 `agy plugin disable session-bridge` |
| **Antigravity (T3 内置)** | `~/.t3/userdata/providers/antigravity/<hash>/config/plugins` → 软链至 `~/.gemini/config/plugins` | 同上 | 若 T3 更新换了 `<hash>`，重跑 `install.sh --install` 自动补链 |
| **OpenCode v2** | `~/.config/opencode/plugins/session-bridge.js` | `ctx.session.hook('context', ...)`（仅顶层会话，每轮 user 消息去重注入，不改历史消息保缓存） | 独立文件，与 `otty-integration.js` / `superpowers.js` 互不干扰 |
| **Claude Code** | `~/.claude/settings.json` (`hooks.SessionStart`, `hooks.UserPromptSubmit`) | 同上 | JSON 结构化合并 + 自动 `.bak` 备份；条目带标记，绝不碰 Otty hooks |
| **Codex** | `~/.codex/hooks.json` (`hooks.SessionStart`, `hooks.UserPromptSubmit`) | 同上 | 同上（带 `"_session_bridge": true` 标记，绝不碰 Otty hooks） |

---

## 5. 如何扩展第 6 个 Harness

只需 3 步：
1. 在 `scripts/adapters/` 新建 `<new_harness>.py`，继承 `BaseAdapter`，实现 `health`、`list_sessions`、`read_turns`、`search` 四个只读方法。
2. 在 `scripts/bridge.py` 的 `default_adapters()` 注册该适配器，并按需在 `handle_hook()` 添加其 Hook 输出协议。
3. 在 `scripts/tests/test_session_bridge.py` 补一个临时 fixture 单测，并在 `scripts/install.sh` 补注册/卸载段落。

---

## 6. 排障与日常维护

- **一键体检**：`session-bridge doctor`
- **跑单元测试**：`python3 -m unittest discover -s ~/.config/shared-skills/session-bridge/scripts/tests -v`
- **T3 升级后 Antigravity Hook 失效**：通常是因为 T3 更换了 provider hash 目录，运行 `bash ~/.config/shared-skills/session-bridge/scripts/install.sh --install` 自动补软链。
- **想重新触发当前会话的增量注入**：删掉对应项目的水位缓存 `rm -rf ~/.local/state/session-bridge/cursors/`。
- **临时关闭某个数据源**：在 `~/.config/session-bridge/config.json` 的 `"ignore_sources"` 里加上数据源名（如 `"t3"`）。
- **完整卸载**：`bash ~/.config/shared-skills/session-bridge/scripts/install.sh --uninstall`。
