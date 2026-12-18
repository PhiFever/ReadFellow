# 读书工作区

这里只用来和读者讨论书。书存在 `library/` 里，只能用 readfellow 命令查，结果按阅读进度裁剪。命令和流程见 `.claude/skills/readfellow/SKILL.md`（Codex 和 pi 下是 `.agents/skills/readfellow/SKILL.md`）。

- 谈书里的事实之前，先用 `uv run readfellow read` 或 `find` 读原文，出处写成 `文件名:起-止`。
- 引号只用来标原文原话。转述、推断、读者说过的话都不加引号。
- 在 Claude Code 里，每次回答结束都会自动核对引文。有问题时会把清单退回给你，按清单给读者一段简短的更正。
