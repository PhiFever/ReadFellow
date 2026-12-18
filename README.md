# ReadFellow

ReadFellow 让你在 Claude Code 或 Codex 里讨论读过的长篇中文小说。你可以问某段剧情的高光在哪里，也可以说说对人物的印象，让模型翻回原文，找出支持或挑战这种读法的细节。连载作品可以讨论到你读完的最新一章。

你在客户端用订阅模型对话。ReadFellow 目前提供本地 CLI，每本书存成一个 SQLite 库。模型可以查目录、读连续章节、搜索原文、查看笔记，并用 `source_path:line_start-line_end` 标出依据。建索引和生成笔记用的模型单独配置。

[阅读实验方案](docs/spec/reading-experiment.md)说明如何检验模型能否用事先准备的材料回答新问题。[首轮结果](docs/research/reading-20261212/README.md)比较了五组材料的答题表现和等待时间。

三条贯穿全流程的不变量：

1. **源文档是唯一事实依据**。index、metadata、analysis 都是派生物，派生物 stale 时 fail closed，不猜测。
2. **讨论内容要有原文依据**。按章节阅读或检索到段落后，引用书库中的原文和对应的源文件行号。
3. **防剧透优先**。读取前必须设置进度，输出只包含进度以内的内容。

---

## 1. 前置条件

**Python 依赖**走 `uv`，无需手动装包（`pyproject.toml` 已配 `pythonpath = ["src"]`）：

```sh
uv sync
```

**Ollama** 必须运行在 `config.yaml` 配置的端点上，并已拉取 embedding 模型：

```sh
ollama serve                        # 另开一个终端
ollama pull qwen3-embedding:8b      # embedding，4096 维
```

自检（返回模型列表即正常；连不上会是 `503`）：

```sh
curl -s http://127.0.0.1:11434/api/tags
```

`index`、`search` 和 `hybrid` 需要 embedding 服务。其他读取命令、进度管理、`status` 和测试都可以离线运行。

---

## 2. 五分钟上手

```sh
# 1) 冒烟索引前 12 个 chunk，确认 Ollama 通路正常
uv run readfellow index corpus/samples/赛博英雄传.txt --collection smoke --rebuild --limit 12

# 2) 按实际阅读进度设置边界，例如已读完第一卷第二章
uv run readfellow progress set 1:2 --collection smoke
uv run readfellow toc --collection smoke
uv run readfellow read --chapters 2 --collection smoke
uv run readfellow find 尤基 --collection smoke

# 语义检索
uv run readfellow search "尤基的父亲" --collection smoke --top-k 2

# 3) 中文全文检索
uv run readfellow fts "回收站镇" --collection smoke --top-k 2

# 4) 融合检索（向量+全文打分）
uv run readfellow hybrid "基因税" --collection smoke --top-k 3

# 5) 将下面的 id 换成上一步返回的 id，取回原文
uv run readfellow fetch bdd935754e17_000001 --collection smoke
```

去掉 `--limit 12` 再跑一次 `index`，即可在冒烟库上补齐全书。续跑时省略 `--rebuild`。

---

## 3. 命令手册

所有默认值都取自根目录 `config.yaml`；命令行参数只覆盖单次运行。

### 3.1 全局参数

置于子命令**之前**，对所有子命令生效：

| 参数            | 默认值来源               | 说明                      |
| --------------- | ------------------------ | ------------------------- |
| `--config`      | `config.yaml`            | 换一份配置文件            |
| `--library-dir` | `paths.library_dir`      | 书库目录，默认 `library/` |
| `--ollama-url`  | `ollama.base_url`        | Ollama 端点               |
| `--model`       | `ollama.embedding_model` | 索引使用的 embedding 模型 |
| `--keep-alive`  | `ollama.keep_alive`      | 模型驻留时间              |

```sh
uv run readfellow --ollama-url http://192.168.1.10:11434 search "问题" --collection sample
```

### 3.2 `index` — 切块并索引

```sh
uv run readfellow index <文档.txt> --collection sample --rebuild
```

| 参数              | 默认      | 说明                                   |
| ----------------- | --------- | -------------------------------------- |
| `--collection`    | `sample`  | 集合名，支持字母、数字、下划线和连字符 |
| `--chunk-chars`   | 2400      | 目标 chunk 字符数                      |
| `--overlap-chars` | 240       | 相邻 chunk 的尾部重叠                  |
| `--batch-size`    | 8         | 每批 embedding 数量                    |
| `--limit`         | 0（不限） | 只索引前 N 个 chunk                    |
| `--rebuild`       | off       | 重建集合，换模型 / 换切块参数时必须加  |
| `--no-optimize`   | off       | 跳过最后的 FTS5 优化                   |

每批成功后，原文、分词索引和向量一起提交。重跑会跳过已存且文本哈希一致的 chunk。源文件、切块参数、模型或维度改变时需要 `--rebuild`。

### 3.3 `search` / `fts` / `hybrid` — 三种检索

```sh
uv run readfellow search "要查询的问题" --collection sample --top-k 5   # 向量语义
uv run readfellow fts    "关键词"       --collection sample --top-k 5   # jieba 分词和 FTS5 全文检索
uv run readfellow hybrid "问题或关键词" --collection sample --top-k 5   # 向量+全文融合
```

`hybrid` 用向量和全文两路打分，融合为同一份证据列表：

```
channels: vector=12, fts=7
```

命中项带 `matched: vector#1, fts#3`，标明它在两条打分通道里的排名。

### 3.4 `fetch` — 按 id 取回原文

```sh
uv run readfellow fetch <chunk-id> --collection sample
```

打印完整原文（不截断）。三种结果：`found`、`not_found`（无此 chunk）、`outside_progress`（超出阅读进度，**不带原文**）。

### 3.5 `status` — 查看索引进度

```sh
uv run readfellow status --collection sample
```

输出包含源路径、全书章节数、切块参数、向量模型和维度。`index: 8/16 docs` 表示应有 16 个 chunk，已经提交 8 个。沿用原参数再跑 `index`，省略 `--rebuild`，即可续上。

### 3.6 `toc` / `read` / `find` — 按章节阅读

`toc [--chapters A-B]` 给出目录序号、卷章、标题、行范围和可读字数。超过 150 章时只列序号和标题，未读完的章节仍标为 `(unfinished)`。用 `read --chapters A-B` 按目录序号翻阅，或用 `read --lines A-B` 按源文件行号读取。两者都接受单个数字，也可以用逗号分隔多个范围，如 `read --lines 5230-5260,9012-9040`，各段按书中顺序输出，不连续处用 `…` 隔开。各段共用 12000 个字符的上限，超出时续读提示会用 `--lines` 列出剩下的所有范围，末行没显示完就从该行开头读起。

`find 词 [--chapters A-B] [--limit N]` 在章节原文中查找区分大小写的精确子串，汇总可读范围里的命中行数和每章计数。文本输出分两种情况。

- 省略 `--chapters` 时不展示示例行。如果至少有一章命中 5 行，就按命中行数从多到少挑选能放进 32,000 字符的章节，按书中顺序列出阅读命令。
- 指定 `--chapters` 时展示命中示例，默认最多 50 行，可用 `--limit` 调整。

命中超过 150 章时，章节列表按「目录序号:命中数」每行列 20 章。用 `--chapters A-B` 选取最多 150 章可看详情。详细格式下，整章可读且摘要通过防剧透检查时，`find` 在每章计数后附上摘要，`toc` 同时列出摘要和标签。三个命令都支持 `--json`。加上 `find --aliases` 会同时查找进度内已确认的别名，列出各称呼的命中行数。同一行可以命中多个称呼，总数只计一次。

`uv run readfellow notes --collection sample --chapters 2-5` 按目录序号查看关键时刻和别名关系。每条附原文、源路径和行号。只列整章已读的章节，没有可见条目时显示 `no notes`。支持 `--json`，超过 12000 字符时会提示缩小范围。

`uv run readfellow aliases 铁拳 --collection sample` 查询进度内已确认的别名，包括通过其他称呼连起来的关系。每对称呼附最早的引文、章节和源文件行号。支持 `--json` 和与 `read` 相同的单次进度限制。

`uv run readfellow timeline 向山 --collection sample` 按章查看人物的关键时刻，自动合并进度内已确认的别名。默认只列重要度至少为 3 的前 40 条。可用 `--min-importance 1` 查看所有重要度，用 `--kind 抉择` 筛选类别，用 `--chapters A-B` 缩小目录范围。每条附原文引文和行号，支持 `--json`。

### 3.7 `cite` — 核对回答里的引文

`uv run readfellow cite --collection sample --file answer.md` 核对 UTF-8 文件里的引文。省略 `--file` 时从标准输入读取。命令只查阅读进度内的原文，不调用模型。

用 `“…”`、`「…」` 或 `『…』` 标出引文。程序只取最外层，按省略号分段。每段都要在原文的某一行里完整出现，比对时忽略标点和空白。默认跳过不足 6 个字的片段，可用 `--min-chars N` 调整。

在引文后标出行号，如 `（赛博英雄传.txt:34561-34617、110179-110213）`。程序按文件名认书，先核对同段中紧跟引文的第一处本书引用。往后到段末都没标本书出处时，就用整篇回答里的本书引用。段落用空行分隔。

文本输出汇总各项计数，逐条列出找不到、标错或漏标的引文，以及写反或超出进度的行号范围。`--json` 会列出所有引文、片段、命中行号和引用范围。核对通过返回 0，发现问题返回 3，运行出错返回 1。

### 逐章生成摘要和笔记

`uv run readfellow analyze --collection sample [--chapters A-B]` 将所选章节的全文发送到配置的 OpenAI 兼容端点。默认模型为 DeepSeek-V4-Flash，密钥取自环境变量或项目 `.env` 中的 `LLM_API_KEY`。省略范围时处理全书，生成范围独立于阅读进度。先生成摘要，再逐章生成关键时刻和别名关系。两轮独立缓存，每章成功后立即保存。最后从所有已有 moments 笔记的章节中找出别名候选，逐条判定。即使指定了 `--chapters`，这一步也覆盖所有有笔记的章节。命令汇报三轮结果，links 一行列出候选、缓存命中、新判定、失败和确认的数量。任一轮失败都会列出类型、章节序号和原因，退出码为 1。

使用本地 llama.cpp 时，在 `config.yaml` 的 `openai` 下把 `base_url` 设为 `http://127.0.0.1:8080/v1`，用 `generation_model` 指定服务加载的模型，设置 `api_key_env: null` 和 `reasoning_effort: none`，删去 `requests_per_minute`，再把 `analysis.concurrency` 设为 `1`。换模型后运行 `analyze` 会启用新的生成配置；要查看原有笔记，换回原配置再运行一次 `analyze`。

`status` 的 `summaries` 行显示当前配置已生成多少章、还缺多少章，以及有多少章因剧透隐藏了摘要。`moments` 行列出已有笔记和待生成的章数、因剧透隐藏的关键时刻条数，以及因引文或人物称呼检查失败而丢弃的条数。`links` 行显示本轮候选中已有判定的条数，以及其中已确认的条数。

## 4. 防剧透：阅读进度限制

每本书单独保存进度。首次读取前运行 `progress set V:N` 或 `progress set --line N`。已读完全书可用 `progress set --all`。用 `progress show` 查看。读取命令都接受以下单次限制。

| 参数                       | 语义                                                                                                                                                                                       |
| -------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `--max-chapter N` 或 `V:N` | 按书内章号定位，可以加卷号（如 `2:50`）。卷号由章号回到「第一章」推出。撞号时报错，并列出每个候选对应的 `--max-line`。只用结束行在下一节标题之前的 chunk；下一节不一定有章号，比如作者的话 |
| `--max-line N`             | 只用结束行号 ≤ N 的 chunk                                                                                                                                                                  |
| `--max-chunk-index N`      | 只用 `chunk_index` ≤ N 的 chunk                                                                                                                                                            |

```sh
uv run readfellow search "他的真实身份"  --collection sample --max-chapter 1:50
uv run readfellow hybrid "武神"          --collection sample --max-chapter 1:50
uv run readfellow fetch  <chunk-id>      --collection sample --max-chapter 1:50
```

检索在 SQL 中按结束行和 chunk 序号过滤，`fetch` 在输出前检查进度。省略单次参数时使用已存进度。要读到更远处，需要重新运行 `progress set`。

---

## 5. 书库与源文件

`library/<collection>.db` 保存书目、完整章节、chunk 原文、FTS5 索引和向量。可以单独复制这个文件。源文件在场时会核对哈希，内容发生变化后需要重新运行 `index --rebuild`，然后重新设置进度。源文件缺失时仍可用书库中的行号限制进度，检索和取回原文。

## 6. 读书工作区

和读者讨论书时，不要在仓库里开会话。运行 `reader/launch.sh claude`（也可以换成 `codex` 或 `pi`，后面的参数原样传给客户端），会在 bubblewrap 里打开 `~/reading`。客户端沿用系统里装好的程序和 `~` 下的配置。`/mnt` 整个遮掉，只挂回运行 readfellow 需要的 `src/`、`pyproject.toml`、`uv.lock`、`.venv`、`config.yaml` 和 `library/`，所以看不到 `corpus/` 和仓库里的其他文件。

工作区里的 `CLAUDE.md`、skill 和 hook 都来自 `reader/`。skill 同时挂在 `.claude/skills` 和 `.agents/skills` 下，Codex 和 pi 也能读到。hook 只对 Claude Code 生效，因为 Codex 和 pi 的 hook 桥只读全局配置。PreToolUse 的 `guard_source.py` 拦截直接读 `corpus/` 和用 sqlite3 查库。Stop 的 `cite_stop.py` 在每次回答结束时运行 `readfellow cite`。发现问题时，它把问题清单退回给模型，让模型给读者补一段更正。每轮最多退回一次。

## 7. 开发

```sh
uv run pytest                                   # 全量测试（约 3s，完全离线）
uv run pytest tests/test_analysis.py -q         # 单文件 / 单用例
uvx ruff format . && uvx ruff check .           # 格式化与 lint，两者当前均 clean
```

开发检查见 [AGENTS.md](AGENTS.md)。[归档目录](docs/archive/)保留历次设计、评测记录和旧版操作手册。
