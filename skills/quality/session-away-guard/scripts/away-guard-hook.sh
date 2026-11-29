#!/usr/bin/env bash
# session-away-guard - PreToolUse hook for Bash and PowerShell.
#
# It runs gstack's destructive-command check (destructive-guard-hook). When
# nobody is at the Mac, it tells the check that the session is unattended, so
# an "ask" becomes a warning and the command runs. A "deny" (recursive delete
# of / or of ~) stays a deny.
#
# Owner 2026-11-29 (「做自動版，門檻 20 分鐘」): on 11-28 the 24 h run stopped
# at 08:18 on an ask and waited 14 h 22 min for an answer.
#
# Nobody at the Mac = no keyboard or mouse input for SK_AWAY_MINUTES minutes
# (default 20, from HIDIdleTime of IOHIDSystem). With no idle time to read
# (not macOS), the check asks as before. A session that sets
# GSTACK_SESSION_KIND keeps that kind; this hook does not change it.
#
# Someone at the Mac still gets no ask for a cleanup of git worktrees only
# (owner 2026-11-29 「改成不跳確認」): worktree_cleanup.py decides it, for a
# folder under .worktrees/ or .claude/worktrees/ that no other process uses.
#
# Each command that ran without an ask gets one line in
# ~/.local/state/sk/away-guard.log, masked and cut to 300 characters.
#
# gstack's own registration of the check must be off: with both hooks
# registered, gstack's "ask" outranks the warning of this hook. `sk hooks
# install` removes that registration and sets `gstack-config set
# destructive_guard off`, so gstack setup does not register it again. This
# hook turns the check on for its own child with GSTACK_DESTRUCTIVE_GUARD=on.
set -u

GUARD="$HOME/.claude/skills/gstack/hosts/claude/hooks/destructive-guard-hook"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOG="${SK_AWAY_GUARD_LOG:-$HOME/.local/state/sk/away-guard.log}"
MINUTES="${SK_AWAY_MINUTES:-20}"
GSTACK_OFF_NOTE='off: gstack-config set destructive_guard off'
ASK_NOTE="rivendell session-away-guard: 鍵盤滑鼠 ${MINUTES} 分鐘沒動、或只清 worktree 時不停下"

[ -x "$GUARD" ] || exit 0
payload="$(cat)"

# Arguments are extra environment assignments for the check.
run_check() {
  printf '%s' "$payload" | env GSTACK_DESTRUCTIVE_GUARD="${GSTACK_DESTRUCTIVE_GUARD:-on}" "$@" "$GUARD"
}

idle_seconds() {
  if [ -n "${SK_AWAY_GUARD_TEST_IDLE_SECONDS:-}" ]; then
    printf '%s\n' "$SK_AWAY_GUARD_TEST_IDLE_SECONDS"
    return
  fi
  ioreg -c IOHIDSystem 2>/dev/null | awk '/HIDIdleTime/ {print int($NF/1000000000); exit}'
}

log_line() {
  mkdir -p "$(dirname "$LOG")" 2>/dev/null || return 0
  AWAY_PAYLOAD="$payload" python3 - "$1" >>"$LOG" 2>/dev/null <<'PY' || true
import datetime, json, os, re, sys
try:
    d = json.loads(os.environ.get("AWAY_PAYLOAD") or "{}")
except ValueError:
    d = {}
cmd = " ".join(str((d.get("tool_input") or {}).get("command", "")).split())
cmd = re.sub(r"(?i)\b(password|passwd|pwd|token|secret|api[_-]?key|bearer)\b([\"']?\s*[=:]?\s*)\S+",
             r"\1\2***", cmd)
cmd = re.sub(r"[A-Za-z0-9_\-]{32,}", "***", cmd)
if len(cmd) > 300:
    cmd = cmd[:300] + "..."
now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
print("\t".join([now, sys.argv[1], str(d.get("cwd", "")),
                 str(d.get("session_id", ""))[:8], cmd]))
PY
}

out="$(run_check)"
case "$out" in
  *'"permissionDecision":"ask"'*) ;;
  *) [ -n "$out" ] && printf '%s\n' "$out"; exit 0 ;;
esac

idle="$(idle_seconds)"
# The notes stay unquoted in ${out//pattern/note}: bash 3.2 keeps quotes there
# literally. They hold no "&", which bash 5.2 replaces with the match.
if [ -n "${GSTACK_SESSION_KIND:-}" ]; then
  printf '%s\n' "${out//"$GSTACK_OFF_NOTE"/$ASK_NOTE}"
  exit 0
fi

if [[ "$idle" =~ ^[0-9]+$ ]] && [ "$idle" -ge $((MINUTES * 60)) ]; then
  mins=$((idle / 60))
  label="away ${mins}m"
  note="rivendell session-away-guard: 鍵盤滑鼠 ${mins} 分鐘沒動，沒問就執行，紀錄在 ~/.local/state/sk/away-guard.log"
elif names="$(AWAY_PAYLOAD="$payload" python3 "$HERE/worktree_cleanup.py" "$GUARD" 2>/dev/null)"; then
  label="worktree"
  note="rivendell session-away-guard: 只清 worktree（${names:0:160}），不跳確認，紀錄在 ~/.local/state/sk/away-guard.log"
else
  printf '%s\n' "${out//"$GSTACK_OFF_NOTE"/$ASK_NOTE}"
  exit 0
fi

out="$(run_check GSTACK_SESSION_KIND=unattended)"
printf '%s\n' "${out//"$GSTACK_OFF_NOTE"/$note}"
case "$out" in *'"systemMessage"'*) log_line "$label" ;; esac
exit 0
