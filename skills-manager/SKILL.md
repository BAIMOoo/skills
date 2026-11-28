---
name: skills-manager
description: 管理个人 Skill 库的布局与维护：真身位置、各客户端的挂载点、增删落地方式、巡检收编与跨机恢复。当用户问技能存在哪、要整理或清理技能库、怀疑各客户端看到的技能不一致，或发现新装的技能只有某个客户端能看见时使用。
---

# Skill 库管理

所有个人 Skill 只保留一份真身，其他位置都指向它：Windows 用 NTFS Junction，macOS 用符号链接。这样增删技能会立刻对所有客户端生效，没有同步步骤，也就不会出现副本漂移。

## 布局

- 真身（唯一实体）：`~/.agent-skills-repo/skills/<name>/`，本身是一个 git 仓库
- 客户端挂载点，全部指向真身：
  - `~/.agents/skills` —— Codex 和 Antigravity 都读这里
  - `~/.claude/skills` —— Claude Code 读这里
  - `~/.gemini/config/skills` —— Antigravity 的全局目录
- `~/.codex/skills` 只保留 Codex 自带的 `.system`，个人技能不放这里，Codex 经 `~/.agents/skills` 读取
- 管理脚本：`skills-manager/scripts/skillmgr.py`（随本技能分发），macOS 用 `python3`，Windows 用 `py -3`

## 操作

- 列出、查找：直接看真身目录；`skillmgr.py doctor` 可确认挂载点仍指向真身、客户端目录里没有多余的私人技能。
- 新增、修改：改真身里的文件。写法、目录结构、frontmatter 规范和校验方式见 `skill-creator`，不要在这里另立一套。
- 删除：确认后删真身里的目录，删前先确认目标不是挂载点。
- 收编：若某个安装器把技能装进了 `~/.codex/skills` 之类的客户端目录，跑 `skillmgr.py adopt` 把它搬进真身。
- 换机器：`git clone` 真身仓库后跑 `skillmgr.py link`，它会把已存在的真实目录改名备份再建链接，不会删东西。
- 校验：`quick_validate.py` 在 Windows 上用系统默认编码读文件（可能是 GBK/CP936），遇到含中文的 `SKILL.md` 会抛 `UnicodeDecodeError`，运行时带上 `PYTHONUTF8=1`；macOS 默认 UTF-8，无需处理。

## 安全底线

真身删一次就全丢，而挂载点把误删的杀伤半径放大了，所以：

- 不要对可能含链接的路径做递归删除。
  - Windows：默认 `python` 若是 2.7，它的 `shutil.rmtree` 会穿透 Junction 删掉真身；Windows PowerShell 5.1 的 `Remove-Item -Recurse` 同样会穿透。
  - macOS：`rm -rf <link>` 只删链接本身，但 `rm -rf <link>/`（带尾斜杠）会跟进去删掉真身，`find -L ... -delete` 同理。
- 需要替换挂载点时，用改名挪走再建链接，不要删。
- 判断路径是否为链接：Windows 用 `os.path.isjunction()`（对 Junction 而言 `is_symlink()` 返回 False），macOS 用 `os.path.islink()`。
- 做批量改动、删除或迁移前，先在真身仓库提交一次快照。
- 写文件一律 UTF-8，否则中文标题和标签会变成乱码。
