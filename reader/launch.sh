#!/usr/bin/env bash
# 在 bubblewrap 里开读书会话：reader/launch.sh claude|codex|pi [参数...]
# 沿用系统的 harness 和 ~ 下的配置；/mnt 整个遮掉，只挂回运行 readfellow 需要的文件。
set -euo pipefail

repo=$(cd "$(dirname "$0")/.." && pwd)
reader=$repo/reader
ws=$HOME/reading
mkdir -p "$ws"

exec bwrap \
  --ro-bind / / \
  --dev-bind /dev /dev \
  --proc /proc \
  --tmpfs /tmp \
  --bind "$HOME" "$HOME" \
  --tmpfs /mnt \
  --ro-bind "$repo/src" "$repo/src" \
  --ro-bind "$repo/pyproject.toml" "$repo/pyproject.toml" \
  --ro-bind "$repo/uv.lock" "$repo/uv.lock" \
  --symlink "$(readlink "$repo/.venv")" "$repo/.venv" \
  --tmpfs "$ws" \
  --ro-bind "$repo/config.yaml" "$ws/config.yaml" \
  --bind "$repo/library" "$ws/library" \
  --ro-bind "$reader/AGENTS.md" "$ws/AGENTS.md" \
  --ro-bind "$reader/AGENTS.md" "$ws/CLAUDE.md" \
  --ro-bind "$reader/settings.json" "$ws/.claude/settings.json" \
  --ro-bind "$reader/hooks" "$ws/.claude/hooks" \
  --ro-bind "$reader/skills" "$ws/.claude/skills" \
  --ro-bind "$reader/skills" "$ws/.agents/skills" \
  --setenv UV_PROJECT "$repo" \
  --setenv UV_NO_SYNC 1 \
  --chdir "$ws" \
  --die-with-parent \
  "$@"
