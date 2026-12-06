import json
import subprocess
import sys
from pathlib import Path

import pytest

GUARD = Path(__file__).resolve().parents[1] / ".claude" / "hooks" / "guard_source.py"


def run_guard(tool_name: str, tool_input: dict) -> int:
    payload = json.dumps({"tool_name": tool_name, "tool_input": tool_input})
    return subprocess.run(
        [sys.executable, str(GUARD)],
        check=False,
        input=payload,
        text=True,
        capture_output=True,
    ).returncode


@pytest.mark.parametrize(
    ("tool_name", "tool_input"),
    [
        # 消融实验里没有 skill 的读书跑次实际用过的三种绕过
        (
            "Bash",
            {
                "command": 'uv run readfellow toc --collection sample | tail -15; grep -n "卷" corpus/samples/赛博英雄传.txt | head'
            },
        ),
        (
            "Bash",
            {
                "command": 'sqlite3 library/sample.db "select ordinal, volume from chapters"'
            },
        ),
        ("Bash", {"command": "sed -n '11221,11240p' corpus/samples/赛博英雄传.txt"}),
        ("Read", {"file_path": "/repo/corpus/samples/赛博英雄传.txt"}),
    ],
)
def test_blocks_reading_source_outside_cli(tool_name, tool_input):
    assert run_guard(tool_name, tool_input) == 2


@pytest.mark.parametrize(
    ("tool_name", "tool_input"),
    [
        (
            "Bash",
            {
                "command": "uv run readfellow index corpus/samples/赛博英雄传.txt --collection smoke --rebuild"
            },
        ),
        (
            "Bash",
            {"command": "uv run readfellow read --chapters 61-66 --collection sample"},
        ),
        ("Bash", {"command": "rg -n sqlite3 src/readfellow"}),
        ("Read", {"file_path": "/repo/src/readfellow/library.py"}),
    ],
)
def test_allows_cli_and_code_access(tool_name, tool_input):
    assert run_guard(tool_name, tool_input) == 0
