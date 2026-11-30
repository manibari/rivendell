dashboard_api_header() {
  local header_file="$HOME/.config/rivendell/dashboard-api-header"
  if ! (cd "$REPO_DIR/apps/dashboard-api" && "$REPO_DIR/apps/dashboard-api/.venv/bin/python" -m auth_cli script-token >/dev/null 2>&1); then
    return 1
  fi
  [ -f "$header_file" ] || return 1
  printf '%s\n' "$header_file"
}
