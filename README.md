# my-skill-hub

个人技能集线器：学习、开发、写作与面试等可复用工作流。

本仓库是唯一真身，各 harness 通过软链接入，不复制目录。

---

## 技能清单

| 技能 | 说明 |
|------|------|
| `add-to-agentsmd` | 把对话中出现的纠正与偏好追加进项目 AGENTS.md，只追加不覆盖，默认不动全局真身。 |
| `agent-instructions` | 统一管理所有 AI harness 的全局与项目级指令文件（AGENTS.md / CLAUDE.md / GEMINI.md 等），一个真身 + 多条软链。 |
| `ai-friends` | AI 友好化工程建设顾问：AGENTS.md 诊断、agent_docs 规划、多工具共享架构、规范文档与事故案例库。 |
| `bago-answers` | 面试八股文答案生成器，用结构化模板输出有对比、有术语的后端基础题答案。 |
| `browser-use` | 浏览器自动化：网页测试、表单填写、截图与数据提取。 |
| `code-study-doc` | 代码研读与学习文档：Markdown 深度研读，或分层导学的离线交互 HTML。 |
| `frontend-design` | 生产级前端设计，避开通用「AI 味」审美，强调字体、配色、动效与版式。 |
| `handoff` | 跨会话上下文接力，生成 HANDOFF.md 供下次会话续接。 |
| `humanizer` | 把 AI 味文本改写得像本人写的，不改变原意。 |
| `interview-playbook-generator` | 项目/实习面试话术生成器，含业务流程阐述与追问准备。 |
| `project-coach` | 项目面试辅导教练：60 秒/3 分钟话术、追问预测、技术亮点挖掘。 |
| `ptdd` | 从方案设计到 TDD 实施的完整流程，适用于新功能、重构与 bug 修复。 |
| `resume-optimizer-java` | 面向大厂 Java 后端秋招的简历优化器：诊断、ATS 版 + 面试叙事版、风险标记。 |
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
