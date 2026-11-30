#!/usr/bin/env bash
set -euo pipefail

current="$(git config --local --get core.hooksPath || true)"
if [ -n "$current" ] && [ "$current" != "scripts/hooks" ]; then
  echo "已有其他 hooks 路徑：$current / Another core.hooksPath is set: $current" >&2
  exit 1
fi
git config --local core.hooksPath scripts/hooks
echo "已設定 core.hooksPath=scripts/hooks / Set core.hooksPath=scripts/hooks"
