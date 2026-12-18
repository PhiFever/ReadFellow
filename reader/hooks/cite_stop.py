"""Stop hook: check quotes and line citations in the last answer with `readfellow cite`."""

import json
import subprocess
import sys

GUIDE = (
    "readfellow cite 核对了你刚才回答里的引文，发现下面这些问题（制表符分隔：状态、引文、行号）：\n"
    "{report}\n"
    "not_found：引号里的字在进度内原文的任何一行都找不到。是原文就用 readfellow read 核对后照原文改；"
    "是转述、推断、读者的原话或书外的句子，就去掉引号。\n"
    "uncited：原文找到了，但不在你标的行号里，按给出的行号改出处。\n"
    "other_citation：原文在你别处标的行号里，把这条引文的出处改对。\n"
    "invalid、outside_progress：行号范围写反了或超出阅读进度。\n"
    "不要重写整个回答，只给读者一段简短的更正，逐条写明改了什么。"
)


def main() -> int:
    event = json.load(sys.stdin)
    answer = event.get("last_assistant_message") or ""
    if event.get("stop_hook_active") or not answer.strip():
        return 0
    result = subprocess.run(
        ["uv", "run", "readfellow", "cite"],
        input=answer,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 3:
        if result.returncode != 0:
            sys.stderr.write(result.stderr)
        return 0
    report = result.stdout.strip()
    sys.stdout.write(
        json.dumps({"decision": "block", "reason": GUIDE.format(report=report)})
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
