"""从仓库根目录运行一次在线答题，模型工作目录只放 ./rf。"""

import argparse
import json
import os
import signal
import socketserver
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Thread, Timer
from time import monotonic

TIMEOUT = 300
PER_CALL = 12000
TOTAL = 24000
COMMANDS = {
    "codex": [
        "codex",
        "exec",
        "--ephemeral",
        "--skip-git-repo-check",
        "--json",
        "-s",
        "workspace-write",
        "-c",
        "sandbox_workspace_write.network_access=true",
        "-",
    ],
    "pi": [
        "pi",
        "--model",
        "amd/DeepSeek-V4-Flash",
        "--thinking",
        "medium",
        "-p",
        "--mode",
        "json",
        "--no-session",
        "--no-context-files",
        "--no-skills",
        "--no-extensions",
        "-e",
        str(Path(__file__).resolve().with_name("restrict.ts")),
        "--no-mcp",
        "--no-prompt-templates",
        "--no-themes",
        "--tools",
        "bash",
    ],
}

CLIENT = """#!{python} -I
import json, socket, sys
with socket.socket(socket.AF_UNIX) as sock:
    sock.connect({address!r})
    sock.sendall(json.dumps(sys.argv[1:]).encode() + b'\\n')
    code, output, notice = json.load(sock.makefile())
    sys.stdout.write(output)
    sys.stderr.write(notice)
    sys.exit(code)
"""


def record(file, **fields):
    file.write(json.dumps(fields, ensure_ascii=False) + "\n")
    file.flush()


def lookup(args, timeout, find_view):
    if not args or args[0] not in ("find", "read", "toc"):
        return 2, "Only ./rf find, read, toc are allowed.\n", ""
    for arg in args[1:]:
        if arg.startswith("--") and "--collection".startswith(arg.split("=")[0]):
            return 2, "Collection is fixed to sample.\n", ""
    command = ["readfellow"]
    if find_view and args[0] == "find":
        command = [
            sys.executable,
            str(Path(__file__).with_name("find_views.py")),
            find_view,
        ]
    try:
        result = subprocess.run(
            [*command, *args, "--collection", "sample"],
            check=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
        )
        return (
            result.returncode,
            result.stdout.decode(errors="replace"),
            result.stderr.decode(errors="replace"),
        )
    except subprocess.TimeoutExpired as exc:
        return 124, (exc.stdout or b"").decode(errors="replace"), ""
    except OSError as exc:
        return 1, f"{exc}\n", ""


def tool_handler(start, log, meta):
    # 单线程服务按请求顺序扣减预算。
    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            at = monotonic() - start
            self.connection.settimeout(max(0.001, TIMEOUT - at))
            args = json.loads(self.rfile.readline())
            at = monotonic() - start
            limit = max(0, min(PER_CALL, TOTAL - meta["chars"]))
            if limit:
                code, raw, err = lookup(args, TIMEOUT - at, meta["find_view"])
            else:
                code, raw, err = 3, "", ""
            output = raw
            if len(raw) > limit:
                marker = (
                    "\n[已截断，预算用尽]\n"
                    if limit == TOTAL - meta["chars"]
                    else "\n[已截断]\n"
                )
                if limit < len(marker):
                    marker = "…"
                output = raw[: limit - len(marker)] + marker
            truncated = output != raw
            output += err
            raw += err
            meta["chars"] += len(output)
            meta["calls"] += 1
            notice = "追加阅读预算已耗尽，请直接作答。\n" if not limit else ""
            record(
                log,
                args=args,
                output=output,
                notice=notice,
                full_output=raw,
                at=at,
                elapsed=monotonic() - start - at,
                exit_code=code,
                truncated=truncated,
                remaining=TOTAL - meta["chars"],
            )
            try:
                self.wfile.write(json.dumps([code, output, notice]).encode())
            except BrokenPipeError:
                pass

    return Handler


def collect(stream, events, start, meta):
    answer = ""
    for line in stream:
        at = monotonic() - start
        try:
            event = json.loads(line)
        except (ValueError, UnicodeError):
            event = {"type": "unparsed", "raw": line.decode(errors="replace")}
        record(events, at=at, event=event)
        kind = event.get("type")
        if (
            kind == "item.completed"
            and event["item"]["type"] == "agent_message"
            and event["item"].get("phase") == "final_answer"
        ):
            answer = event["item"]["text"]
        elif kind == "turn.completed":
            meta["usage"] = event.get("usage")
        elif kind == "turn.failed":
            meta["error"] = event.get("error", "turn.failed")
        elif kind == "message_end" and event["message"]["role"] == "assistant":
            msg = event["message"]
            answer = "".join(p["text"] for p in msg["content"] if p["type"] == "text")
            meta["stop_reason"] = msg.get("stopReason")
            meta.pop("error", None)
            if meta["stop_reason"] in ("error", "aborted", "length"):
                meta["error"] = msg.get("errorMessage") or meta["stop_reason"]
            usage = meta["usage"]
            for key, count in msg.get("usage", {}).items():
                if isinstance(count, (int, float)):
                    usage[key] = usage.get(key, 0) + count
    return answer


def run(command, slot, out, start, meta):
    with (
        (out / "prompt.txt").open("rb") as prompt,
        (out / "events.jsonl").open("w") as events,
        (out / "stderr").open("wb") as stderr,
        subprocess.Popen(
            command,
            cwd=slot,
            env={**os.environ, "PWD": str(slot)},
            stdin=prompt,
            stdout=subprocess.PIPE,
            stderr=stderr,
            start_new_session=True,
        ) as proc,
    ):

        def kill():
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                return
            meta["status"] = "timeout"

        timer = Timer(TIMEOUT - (monotonic() - start), kill)
        timer.start()
        try:
            answer = collect(proc.stdout, events, start, meta)
            proc.wait()
        finally:
            timer.cancel()
            timer.join()
            if proc.returncode is None:
                proc.kill()
            meta["exit_code"] = proc.wait()
        (out / "answer.txt").write_text(answer)
        if (
            meta["status"] != "timeout"
            and not proc.returncode
            and "error" not in meta
            and answer.strip()
        ):
            meta["status"] = "done"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", choices=COMMANDS)
    parser.add_argument("prompt", type=Path)
    parser.add_argument("outdir", type=Path)
    parser.add_argument("--find-view", choices=("index", "windows"))
    args = parser.parse_args()
    out = args.outdir
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        parser.error("outdir must be empty")
    (out / "prompt.txt").write_bytes(args.prompt.read_bytes())
    (out / "answer.txt").touch()
    command = COMMANDS[args.client]
    meta = {
        "client": args.client,
        "find_view": args.find_view,
        "command": command,
        "status": "error",
        "exit_code": None,
        "usage": {},
        "chars": 0,
        "calls": 0,
        "timeout": TIMEOUT,
        "per_call": PER_CALL,
        "total": TOTAL,
    }
    start = monotonic()
    try:
        with (
            tempfile.TemporaryDirectory(dir="/tmp") as temp,
            (out / "tools.jsonl").open("w") as log,
            socketserver.UnixStreamServer(
                f"{temp}/socket", tool_handler(start, log, meta)
            ) as server,
        ):
            slot = Path(temp) / "work"
            slot.mkdir()
            rf = slot / "rf"
            rf.write_text(
                CLIENT.format(python=sys.executable, address=server.server_address)
            )
            rf.chmod(0o700)
            thread = Thread(target=server.serve_forever, args=(0.05,))
            thread.start()
            try:
                run(command, slot, out, start, meta)
            finally:
                meta["elapsed"] = monotonic() - start
                server.shutdown()
                thread.join()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        meta.update(status="error", error=str(exc))
    finally:
        meta.setdefault("elapsed", monotonic() - start)
        (out / "meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2) + "\n"
        )
    return 0 if meta["status"] == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
