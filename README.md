# my-skill-hub

个人技能集线器：学习、开发、写作与面试等可复用工作流。

本仓库是唯一真身，各 harness 通过软链接入，不复制目录。

---

## 技能清单

| 技能 | 说明 |
|------|------|
| `add-to-agentsmd` | 将用户明确的长期偏好写入适用范围最小的 AGENTS.md；去重，遇到冲突先确认。 |
| `agent-instructions` | 管理全局与项目级指令的布局、接入、迁移和排障；共享真身只保留通用规则与按需索引。 |
| `ai-friends` | 初始化和维护项目的 AI 协作体系：建立精简的项目指令、按需文档和实际需要的工具入口。 |
| `bago-answers` | 面试八股文答案生成器，用结构化模板输出有对比、有术语的后端基础题答案。 |
| `browser-use` | 浏览器自动化：网页测试、表单填写、截图与数据提取。 |
| `code-study-doc` | 代码研读与学习文档：Markdown 深度研读，或分层导学的离线交互 HTML。 |
| `frontend-design` | 生产级前端设计，避开通用「AI 味」审美，强调字体、配色、动效与版式。 |
| `handoff` | 跨会话上下文接力，生成 HANDOFF.md 供下次会话续接。 |
| `humanizer` | 把 AI 味文本改写得像本人写的，不改变原意。 |
| `interview-playbook-generator` | 项目/实习面试话术生成器，含业务流程阐述与追问准备。 |
| `pm-dispatch` | 主从分层协作工作流（主会话 PM/Planner + 子会话 Worker），支持配合 `session-bridge` 跨工具接力。 |
| `project-coach` | 项目面试辅导教练：60 秒/3 分钟话术、追问预测、技术亮点挖掘。 |
| `ptdd` | 从方案设计到 TDD 实施的完整流程，适用于新功能、重构与 bug 修复。 |
| `resume-optimizer-java` | 面向大厂 Java 后端秋招的简历优化器：诊断、ATS 版 + 面试叙事版、风险标记。 |
| `session-bridge` | 跨 AI Harness 纯只读会话上下文桥接器（Antigravity / OpenCode / Codex / Claude / T3），含全局 Hook 安装器与排障文档。 |
| `web-design-guidelines` | 按 Vercel Web Interface Guidelines 审查 UI 代码的可访问性、交互与最佳实践。 |

---

## 文件结构

```
my-skill-hub/
├── README.md
└── <skill-name>/
    ├── SKILL.md          # frontmatter 至少包含 name 和 description
    └── references/ | scripts/ | assets/   （可选）
```

## 安装

`~/.config/shared-skills` 指向本仓库，各 harness 的 skills 目录再指向它：

```bash
ln -sfn "$PWD" ~/.config/shared-skills
ln -sfn ~/.config/shared-skills ~/.claude/skills    # Claude Code
ln -sfn ~/.config/shared-skills ~/.zcode/skills     # ZCode
ln -sfn ~/.config/shared-skills ~/.dsh/skills       # DeepSeek Harness
```

- 新增 harness 只加一条软链，不复制目录、不维护第二份。
- DSH 只解析带 `name` 和 `description` 的 `SKILL.md`；根目录的 `README.md` 这类无 frontmatter 的文件会被忽略。
- 项目专属技能不要放这里，放 `<repo>/.agents/skills/`，DSH 会自动加载。
