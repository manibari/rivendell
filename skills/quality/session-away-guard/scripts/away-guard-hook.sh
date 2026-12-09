#!/usr/bin/env bash
# session-away-guard - PreToolUse hook for Bash and PowerShell.
#
# It runs gstack's destructive-command check (destructive-guard-hook) and
# decides what happens to its "ask", so that a session nobody watches never
# waits for a person:
#   - Someone watches the session: the ask stays an ask.
#   - Nobody watches it: the command runs with a warning, or, for the kinds in
#     unattended_policy.py (force push, history rewrite, cloud deletes, a
#     discard in a main checkout), it gets a deny with the reason. A deny tells
#     the session at once, so it goes on with other work.
#   - The command only cleans git worktrees or temp outputs: it runs with a
#     warning, also when someone watches (worktree_cleanup.py).
# A "deny" of the check (recursive delete of / or ~) stays a deny.
#
# Someone watches = keyboard or mouse input on the Mac in the last
# SK_AWAY_MINUTES minutes (default 20, HIDIdleTime of IOHIDSystem), and a
# message that the owner typed in this session in the same time (presence.py
# reads the transcript). With no transcript, only the Mac input counts. With
# neither (not macOS, no transcript), the check asks as before. A session that
# sets GSTACK_SESSION_KIND keeps that kind; this hook does not change it.
#
# Owner decisions:
# - 2026-11-29 「做自動版，門檻 20 分鐘」: on 11-28 the 24 h run stopped at 08:18
#   on an ask and waited 14 h 22 min. Rule: no Mac input for 20 min.
# - 2026-11-29 「改成不跳確認」: a cleanup of git worktrees never asks.
# - 2026-12-07 「好，照這三點改」: on 12-05 at 10:14 the ChimesERP dispatcher
#   session asked about `rm -rf` of its own scan output under ~/.local/state
#   and waited 38.5 h. The owner was at the Mac in another window, but nobody
#   had typed in that session since 03:27. Rules added: the session's own
#   messages count, temp outputs never ask, and the dangerous kinds get a deny
#   instead of an ask when nobody watches.
#
# Each command that ran without an ask, and each deny, gets one line in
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
ASK_NOTE="rivendell session-away-guard: 這個 session ${MINUTES} 分鐘沒有你打的訊息、或鍵盤滑鼠 ${MINUTES} 分鐘沒動時不停下；只清 worktree 或暫存輸出時不問"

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

if [ -n "${GSTACK_SESSION_KIND:-}" ]; then
  printf '%s\n' "${out//"$GSTACK_OFF_NOTE"/$ASK_NOTE}"
  exit 0
fi

# Does anybody watch this session? label is empty when someone does.
label=""
idle="$(idle_seconds)"
if [[ "$idle" =~ ^[0-9]+$ ]] && [ "$idle" -ge $((MINUTES * 60)) ]; then
  mins=$((idle / 60))
  label="away ${mins}m"
  why="鍵盤滑鼠 ${mins} 分鐘沒動"
  why_en="no keyboard or mouse input for ${mins} min"
elif owner="$(AWAY_PAYLOAD="$payload" python3 "$HERE/presence.py" "$MINUTES" 2>/dev/null)"; then
  # presence.py prints the minutes since the owner's last message here, or "none".
  case "$owner" in
    none) owner="${MINUTES}+" ;;
    *) [[ "$owner" =~ ^[0-9]+$ ]] && [ "$owner" -ge "$MINUTES" ] || owner="" ;;
  esac
  if [ -n "$owner" ]; then
    label="unattended ${owner}m"
    why="這個 session ${owner} 分鐘沒有你打的訊息"
    why_en="no message from the owner in this session for ${owner} min"
  fi
fi

if [ -n "$label" ]; then
  if res="$(AWAY_PAYLOAD="$payload" ASK_REASON="$out" python3 "$HERE/unattended_policy.py" "$GUARD" "$why_en" 2>/dev/null)"; then
    printf '%s\n' "$res" | sed -n '2,$p'
    log_line "deny $(printf '%s\n' "$res" | head -1) (${label})"
    exit 0
  fi
  note="rivendell session-away-guard: ${why}，沒問就執行，紀錄在 ~/.local/state/sk/away-guard.log"
elif names="$(AWAY_PAYLOAD="$payload" python3 "$HERE/worktree_cleanup.py" "$GUARD" 2>/dev/null)"; then
  label="cleanup"
  note="rivendell session-away-guard: 只清 worktree 或暫存輸出（${names:0:160}），不跳確認，紀錄在 ~/.local/state/sk/away-guard.log"
else
  printf '%s\n' "${out//"$GSTACK_OFF_NOTE"/$ASK_NOTE}"
  exit 0
fi

out="$(run_check GSTACK_SESSION_KIND=unattended)"
printf '%s\n' "${out//"$GSTACK_OFF_NOTE"/$note}"
case "$out" in *'"systemMessage"'*) log_line "$label" ;; esac
exit 0
