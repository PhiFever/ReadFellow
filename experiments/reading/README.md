# 阅读对照实验

从仓库根目录运行。实验使用本机已登录的 Codex 和 pi，以及已设置阅读进度的 `sample` 书库。会消耗模型额度。先核对书库版本和进度，预置材料通过标准输入交给模型，不经过 CLI 的进度检查。

## 分别答题

每份 UTF-8 提示词包括同一套查书说明、一行 `读者问题：题干` 和该组材料。先封存阅读材料，再独立命题。每题每组使用新的输出目录。例如，复跑某份已经保存的提示词可以用下面的命令。

```sh
base=metadata/sample/eval/reading-20261212
uv run python experiments/reading/run.py codex "$base/runs/codex-q0-A/prompt.txt" "$base/replay/codex-q0-A"
uv run python experiments/reading/run.py pi "$base/runs/pi-q0-A/prompt.txt" "$base/replay/pi-q0-A"
```

每次最多 300 秒。模型可以运行 `./rf find`、`./rf toc` 和 `./rf read`，单次最多返回 6,000 字符，累计最多 24,000 字符。运行器只统计通过 `./rf` 取到的内容。预置材料大小需在运行前核对。Codex 在临时目录中使用允许联网的 workspace-write，pi 通过 `restrict.ts` 拦截查书命令以外的 shell 输入。只用于可信输入。检查实际命令、客户端二次截断、重试和超时后再计入结果。

| 文件 | 用途 |
|---|---|
| prompt.txt、answer.txt | 客户端输入和最终回答 |
| tools.jsonl | 命令参数、原始输出、截断后的输出和剩余额度 |
| events.jsonl | 客户端事件及相对秒数，可核对哪些内容真正返回了模型 |
| stderr、meta.json | 错误、退出状态、耗时和客户端报告的用量 |

## 生成盲评页

```sh
uv run python experiments/reading/blind.py "$base/runs" "$base/new-ballot"
```

在浏览器打开输出目录中的 `index.html`。每题随机打乱答案，先看两份。选「平局，都留下」可同时保留两份。选「核心相同，归为一组」会保留两份，先用左边那份代表整组参加后续比较。点编号切换左侧回答。也可以单独移除某份、撤回上一轮或切题。旧版保存的平局会按原比较对象恢复。每题的轮数比答案数少一，未交手的答案不能据此排出名次。

最后一轮结束后，切换编号对照原文。点「用这份做底稿」可替换草稿，也可以选中文字追加到末尾，或者追加全文。草稿自动保存在当前浏览器里，确认后才算人工对照。每题只确认一份答案。

已判平的回答也可以归组。例如，先选 05，再点「将 05 并入 04 组」，04 会继续当代表。如果 05 已经是组代表，会连同组内其他回答一起并入。展开左侧下方的同组回答，可以换代表、拆出单列，写答案时还可以直接摘录。淘汰代表只移除这一份，页面自动选同组下一份当代表。撤回上一轮会恢复到该轮比较前的分组。

点「导出 JSON」保存整批结果。`reviews` 记录每轮选择和理由，平局和归组（`same`）都不计胜负。`answers` 每题一条，含题干、最终分组 `groups`（`representative` 为代表，`members` 包含代表）、保留的全部编号与原文 `retained`、底稿编号 `base`、底稿原文 `original` 和确认后的 `humanAnswer`。多份并列时 `winner` 为空。`additions` 记录用追加按钮加入的文字及其来源，即使后续手动删改也保留这条记录。未确认的改写放在 `draft`。导出文件与同批 `key.json` 按题号和匿名编号对应。重新生成会打乱顺序，须使用新目录。

脚本只读成功的首轮记录。人物线用 `{codex,pi}-q{0,1,2,3}-{A,B,C,D,E}`，长篇题用 `{codex,pi}-long{0,1}-{A,overview}`。复跑用额外后缀，避免重复。原文、模型日志和个人偏好均留在本机。
