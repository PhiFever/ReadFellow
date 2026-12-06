"""PreToolUse hook: book text must come through the readfellow CLI, which trims to reading progress."""

import json
import re
import sys

CORPUS_PATH = re.compile(r"(^|[\s/'\"=])corpus/")
CLI = re.compile(r"^(uv run )?readfellow\b")
SQLITE_CLI = re.compile(r"^(\S*/)?sqlite3\b")

REASON = (
    "原文只能通过 readfellow 命令读（toc、read、find、fetch、notes），它们按阅读进度裁剪。"
    "不要直接读 corpus/ 下的源文件，也不要用 sqlite3 查 library/*.db。"
    "命令给不出需要的信息就照实告诉用户；开发 ReadFellow 本身确实要看源文件时，先停下来问用户。"
)


def blocked(tool_name: str, tool_input: dict) -> bool:
    if tool_name in ("Read", "Grep", "Glob"):
        paths = [tool_input.get(k) or "" for k in ("file_path", "path")]
        if tool_name == "Glob":
            paths.append(tool_input.get("pattern") or "")
        return any(re.search(r"(^|/)corpus(/|$)", p) for p in paths)
    if tool_name == "Bash":
        for segment in re.split(r"[;&|\n]", tool_input.get("command") or ""):
            segment = segment.strip()
            if SQLITE_CLI.match(segment) or ("sqlite3" in segment and ".db" in segment):
                return True
            if CORPUS_PATH.search(segment) and not CLI.match(segment):
                return True
    return False


if __name__ == "__main__":
    event = json.load(sys.stdin)
    if blocked(event.get("tool_name", ""), event.get("tool_input") or {}):
        sys.stderr.write(REASON + "\n")
        sys.exit(2)
