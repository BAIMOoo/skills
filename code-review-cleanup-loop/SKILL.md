---
name: code-review-cleanup-loop
description: "循环执行 code-review、修复审查问题和 ai-slop-cleaner，直到同一份改动同时通过双轴审查和清理复核。用于用户要求在反复复审中同时完成修复与代码清理，或调用 code-review-cleanup-loop 时。"
---

# 代码审查与清理循环

## 依赖

- 双轴审查使用 Matt Pocock 的 [mattpocock-skills:code-review](https://github.com/mattpocock/skills/blob/main/skills/engineering/code-review/SKILL.md)。
- 标准清理和 `--review` 复核使用 `BAIMOoo/skills` 中的 [ai-slop-cleaner](https://github.com/BAIMOoo/skills/blob/main/ai-slop-cleaner/SKILL.md)。

按对应的 `SKILL.md` 执行。清理优先读取本地仓库的 `ai-slop-cleaner/SKILL.md`。独立安装时，使用同一来源且支持 `--review` 的版本。

## 准备候选提交

确定本次改动范围、需求来源和比较基准，将基准固定为提交 SHA，供各轮使用。把范围内的改动完整纳入本地候选提交，审查时让该提交成为 `HEAD`，因为 `code-review` 审查的是 `<fixed-point>...HEAD`。

如果需要审查未提交改动，或现有分支含无关改动，可以在隔离的本地分支上生成候选提交，保留原分支和工作区中的无关改动。按用户明确授权发布候选版本。

## 每轮执行

1. **运行双轴审查。** 以固定的基准和需求来源重新运行 `code-review`。为 **Standards** 和 **Spec** 使用新审查上下文，并记录审查对应的候选提交 SHA。
2. **修复审查发现。** 在已定需求内处理两轴的待修复项，并验证修复。涉及未定需求或超出既定契约的改动时，请用户决定对应事项。
3. **执行清理并复核。** 对范围内的改动文件运行标准模式的 `ai-slop-cleaner`，带入上轮清理复核的待处理项，并运行相关检查。修复或清理产生改动时，更新本地候选提交。随后按 `ai-slop-cleaner` 的 `--review` 模式，对同一候选提交开展独立的只读复核，提供清理计划、改动文件和回归验证证据，记录其结论与候选提交 SHA。
4. **检查是否完成。** 用下方条件验收当前候选提交。修复或清理更新了候选提交时，回到第 1 步审查更新后的版本。仍有待处理项时，也从第 1 步继续。

## 完成条件

以下结果须对应同一个候选提交。

- `code-review` 的 **Standards** 与 **Spec** 均无待修复项。
- `ai-slop-cleaner` 的只读复核通过，且无必须跟进的项目。
- 仓库针对改动范围的验证全部通过。

如果审查跳过某个维度、存在无法解决的阻塞，或已达到用户指定的轮次上限，报告待验收项及原因。从隔离分支交付时，核对交付差异与通过复核的候选差异一致。

## 汇报

汇报最终候选提交、**Standards** 和 **Spec** 结论、清理复核结论及实跑的验证命令。简述各轮修复和清理了什么。
