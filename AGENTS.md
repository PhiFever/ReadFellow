# ReadFellow

ReadFellow 为 Claude Code 和 Codex 提供本地查书工具。读者已经读完手上的版本，连载小说还会增长，讨论也可能从一段剧情转向读者自己的经历。**在不牺牲讨论质量的前提下，尽量缩短读者等待的时间，减少客户端为找到有效原文消耗的上下文。**

## 职责边界

- 客户端用订阅模型理解读者的意思，决定是否翻书、查什么、何时停。文学解读、跨领域联想和对读者观点的回应都留给客户端。读者分享感受时，不必每次都先检索。
- ReadFellow 通过 CLI 提供目录、检索、连续原文和出处。每本书存成一个 SQLite 库（`library/<collection>.db`）。设计检索能力时，假设读者会提出事先没想到的问题。即使摘要没提到某个细节，客户端仍应能找到并展开原文。
- 预先计算是为了节省讨论时的开销。`index` 用 Ollama 生成向量，`analyze` 可调用外部模型生成摘要、关键时刻和别名关系。正常讨论不应等待外部生成模型临时制作笔记。

## 事实与阅读边界

以原文核对书中事实，给出 `source_path:line_start-line_end`。摘要和笔记只作线索，区分原文明说的内容、模型的推断和读者的联想。所有查书结果都受阅读进度限制。只有进度覆盖当前版本末尾时，才能用全书材料；连载更新后不能默认读者已读新增章节。

## 怎样判断优化有效

新增索引或预生成材料前，先用现有 CLI 做对照。记录从提问到首个有原文依据的观点所需的时间、工具调用和输入 token，另计离线生成与更新成本。检查是否漏掉关键段落、反例或上下文。讨论价值由读者判断，事实准确性单独核对。

[CLI 与书库用法](README.md) · [阅读实验方案](docs/spec/reading-experiment.md) · [读者盲评与续聊实验方向](docs/research/reading-20261212/reader.md)

## 检查

使用 `uv` 运行 Python。架构约束见 [tests/test_architecture.py](tests/test_architecture.py)。提交前按 [.githooks/pre-commit](.githooks/pre-commit) 检查：

```sh
uvx ruff format --check .
uvx ruff check .
uv run pytest -q
```
