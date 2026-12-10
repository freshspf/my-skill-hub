# `pm-dispatch` 跨 Harness 接力手册（配合 `session-bridge`）

当你在多个 AI 工具（Antigravity / OpenCode / Codex / Claude Code / T3 Code）之间切换继续同一个项目的 PM 主从工作流时，按本手册用**纯只读**方式衔接，避免双写漂移与重复派单。

## 接力标准动作

1. **查看全局自动感知提示**：开局或切换工具后，若 Hook 注入了 `[session-bridge]` 增量简报，先核对其中列出的最近外部会话与 Git HEAD。
2. **按需深查细节（不猜、不重做）**：
   ```bash
   # 查看当前项目在各工具下的最新会话
   session-bridge list

   # 拉取未读增量（加 --ack 确认已同步）
   session-bridge diff --ack

   # 按关键词定位历史决策或某次方案讨论
   session-bridge search "关键词"

   # 精读特定外部主会话的最近 N 轮
   session-bridge read --source antigravity --session <session_id> --tail 10
   ```
3. **可选钉选项目主线**：若当前项目在某一侧有长期 `main` 会话，可运行 `session-bridge pin --source <src> --session <id>` 置顶追踪。
4. **单活 PM 防冲突约定**：
   - **同一时刻只在一个主会话里派发写代码/部署任务单**；
   - 切到另一工具继续当 PM 前，确保前一个工具的后台构建/部署/提交已收口，并在新工具先用 `git status` + `session-bridge diff` 对齐现场后再派单。

## 排障与安装参考

- Skill 入口：[session-bridge/SKILL.md](../../session-bridge/SKILL.md)
- 完整架构与 Schema 手册：[session-bridge/README.md](../../session-bridge/README.md)
