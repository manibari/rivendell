#!/bin/bash
# Open in Finder to manage the local dashboard owner account with a TTY.
set -euo pipefail
API_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../apps/dashboard-api" && pwd)"
cd "$API_DIR"
printf '擁有者電子郵件：'
read -r EMAIL
if [ -z "$EMAIL" ]; then
  echo '電子郵件不可為空。'
  exit 1
fi
printf '操作：1 新增帳號，2 變更密碼：'
read -r ACTION
if [ "$ACTION" = "1" ]; then
  .venv/bin/python -m auth_cli add "$EMAIL" --role owner
elif [ "$ACTION" = "2" ]; then
  .venv/bin/python -m auth_cli passwd "$EMAIL"
else
  echo '無效操作。'
  exit 1
fi
read -rp '按 Enter 關閉視窗。'
