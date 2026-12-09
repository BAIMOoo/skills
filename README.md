# skills

通用的 AI Agent / Codex skill 仓库。顶层每个目录就是一个可以独立安装的 skill。

## 可用技能

| Skill | 用途 |
| --- | --- |
| [ai-slop-cleaner](ai-slop-cleaner/SKILL.md) | 清理 AI 生成代码中的冗余，同时保持行为不变 |
| [analyze](analyze/SKILL.md) | 只读深度分析仓库：先回答问题，再给出带置信度的排序结论与证据边界 |
| [code-review-cleanup-loop](code-review-cleanup-loop/SKILL.md) | 循环审查、修复与清理，直至同一份改动通过双轴审查和清理复核。依赖 [mattpocock-skills:code-review](https://github.com/mattpocock/skills/blob/main/skills/engineering/code-review/SKILL.md) 和 [ai-slop-cleaner](ai-slop-cleaner/SKILL.md) |
| [code-review-loop](code-review-loop/SKILL.md) | 按轮次修复、验证和复审，直至 Standards 与 Spec 均无待修复项。依赖 Matt Pocock 的 [mattpocock-skills:code-review](https://github.com/mattpocock/skills/blob/main/skills/engineering/code-review/SKILL.md) |
| [doc-concise](doc-concise/SKILL.md) | 精简现有教程、配置说明和知识文档，在保留关键信息与可操作性的基础上消除重复、理顺结构 |
| [first-principles-review](first-principles-review/SKILL.md) | 复核已有分析与结论，区分事实、推断、假设和未知，识别幻觉与推理错误 |
| [orca-session-share](orca-session-share/SKILL.md) | 导出并分享 Orca 会话（Native Chat / Bot / CLI / 配对远端主机）与 T3 Code 线程，可按原话选取范围（如「从帮我设计限流器到修复 XXX」「只要今天的」），生成默认现代风格 Mira（支持细密像素浪花切换至全点阵字体、像素 Chrome 与像素图预览）、自带脱敏、截图灯箱、内嵌可视化与缩略目录的静态网页链接 |
| [skills-manager](skills-manager/SKILL.md) | 用一份真身统一管理多个客户端的用户级技能库（Windows 用 Junction，macOS 用 symlink），含巡检与收编脚本 |

### 来源与依赖说明

- `analyze` 转自 [oh-my-codex](https://github.com/Yeachan-Heo/oh-my-codex/blob/main/skills/analyze)。上游正文里「共享不变量见 `templates/AGENTS.md`」一句指向 OMX 仓库内部文件，脱离 OMX 环境后是悬空引用，已改写为「遵循宿主自己的 `AGENTS.md`／`CLAUDE.md`」；其余内容与上游一致。
- `code-review-loop` 与 `code-review-cleanup-loop` 依赖 Matt Pocock 的 [mattpocock-skills:code-review](https://github.com/mattpocock/skills/blob/main/skills/engineering/code-review/SKILL.md)。

## 安装方式

推荐使用 `git` 克隆（不要直接下载 zip 压缩包，zip 解压会丢失 `scripts/` 下脚本的 Unix 可执行位）：

```bash
git clone https://github.com/BAIMOoo/skills.git ~/skills
```

取得技能目录后，可通过以下任一方式启用：

- **统一真身挂载（推荐）**：将需要的技能目录放进本机唯一真身目录 `~/.agent-skills-repo/skills/`，再运行 `skills-manager` 提供的脚本把 `~/.agents/skills`、`~/.claude/skills`、`~/.gemini/config/skills` 等客户端挂载点统一指向真身并巡检：
  ```bash
  python3 ~/.agent-skills-repo/skills/skills-manager/scripts/skillmgr.py link
  python3 ~/.agent-skills-repo/skills/skills-manager/scripts/skillmgr.py doctor
  ```
  详细布局、收编（`adopt`）与跨机恢复规则见 [skills-manager](skills-manager/SKILL.md)。
- **手动安装**：也可直接将需要的顶层目录复制或链接到特定客户端目录（如 `~/.agents/skills/`、`~/.claude/skills/`、`~/.gemini/config/skills/` 或项目级 `.agents/skills/`）。

## 验证

提交或修改后运行：

```bash
python3 -m pip install PyYAML==6.0.3
python3 scripts/validate-skills.py
```

CI 会检查每个 skill 的 frontmatter、仓库内相对链接、Python/Shell 脚本语法以及 `scripts/` 下脚本的可执行位。
