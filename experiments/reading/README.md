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

在浏览器打开输出目录中的 `index.html`，可逐对选择、写理由并导出 JSON。评完再用同一批的 `key.json` 对照匿名编号。再次生成会重排，须使用新目录。

脚本从成功的运行中配对。人物线用 `{codex,pi}-q{0,1,2,3}-{A,B,C,D,E}`，长篇题用 `{codex,pi}-long{0,1}-{A,overview}`。比较同模型不同材料和同材料不同模型。复跑用额外后缀，避免同一个答案出现两次。原文、模型日志和个人偏好均留在本机。
