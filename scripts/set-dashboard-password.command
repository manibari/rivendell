#!/bin/bash
# Open in Finder to manage the local dashboard owner account with a TTY.
set -uo pipefail
API_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../apps/dashboard-api" && pwd)"
cd "$API_DIR"

finish() {
  echo
  read -rp '按 Enter 關閉視窗。'
  exit "$1"
}

printf '擁有者電子郵件：'
read -r EMAIL
if [ -z "$EMAIL" ]; then
  echo '電子郵件不可為空。'
  finish 1
fi
printf '操作：1 新增帳號，2 變更密碼：'
read -r ACTION
if [ "$ACTION" != "1" ] && [ "$ACTION" != "2" ]; then
  echo '無效操作。'
  finish 1
fi

echo
echo '接下來輸入密碼。打字時畫面不會出現任何字元或圓點，這是正常的。'
echo '密碼至少 10 個字元，打完按 Enter，再輸入一次確認。'
echo
if [ "$ACTION" = "1" ]; then
  .venv/bin/python -m auth_cli add "$EMAIL" --role owner
else
  .venv/bin/python -m auth_cli passwd "$EMAIL"
fi
STATUS=$?
if [ "$STATUS" -eq 0 ]; then
  echo "完成。到 http://localhost:3000/login 用 $EMAIL 登入。"
else
  echo '沒有完成，請重新雙擊這個檔案再試一次。'
fi
finish "$STATUS"
