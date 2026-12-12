# AGENTS.md

ReadFellow 为 Claude Code 和 Codex 提供长篇小说的阅读材料。每本书存成一个 SQLite 库（`library/<collection>.db`）。讨论人物和剧情时，在读者进度内核对**原文**，给出 `source_path:line` 出处。当前工作见[阅读实验方案](docs/spec/reading-experiment.md)。

## 检查

```sh
uv run pytest                                  # 离线全量；模块依赖、模型位置、工作流签名、提示词版本都在 tests/test_architecture.py
uvx ruff format . && uvx ruff check .          # pre-commit 会跑这两条和 pytest
```
