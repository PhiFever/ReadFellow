# AGENTS.md

ReadFellow 把长篇中文小说切块，每本书存成一个 SQLite 库（`library/<collection>.db`），让 agent 在读者的阅读进度内检索和阅读**原文**，并给出 `source_path:line` 出处。

## 检查

```sh
uv run pytest                                  # 离线全量；模块依赖、模型位置、工作流签名、提示词版本都在 tests/test_architecture.py
uvx ruff format . && uvx ruff check .          # pre-commit 会跑这两条和 pytest
```
