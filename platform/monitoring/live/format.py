"""Format the live board for terminal output."""
from __future__ import annotations

from datetime import datetime
from typing import Any


def format_board(board: dict) -> str:
    labels = {"waiting": "等待回覆", "long_tool": "工具執行超過 10 分鐘",
              "failed": "執行失敗", "no_result": "沒有結果",
              "busy": "忙碌", "idle": "閒置", "shell": "終端執行中",
              "running": "執行中", "done": "完成"}
    lines = ["需要處理："]
    now = datetime.fromisoformat(board["generated_at"]).astimezone()

    def when(value: str | None) -> str:
        if not value:
            return "無時間"
        try:
            at = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone()
        except ValueError:
            return flat(value)
        clock = at.strftime("%H:%M" if at.date() == now.date() else "%m-%d %H:%M")
        seconds = max(0, int((now - at).total_seconds()))
        if seconds < 60:
            age = "剛剛"
        elif seconds < 3600:
            age = f"{seconds // 60} 分鐘前"
        elif seconds < 86400:
            age = f"{seconds // 3600} 小時前"
        else:
            age = f"{seconds // 86400} 天前"
        return f"{clock}，{age}"

    def flat(value: Any) -> str:
        return " ".join(str(value).splitlines())[:200]

    for need in board["needs_owner"]:
        reasons = need.get("reasons", [need.get("reason")])
        lines.append(f"  {flat(need['project'])}：{'、'.join(labels.get(r, r) for r in reasons)} {flat(need.get('session_id') or need.get('ticket'))}")
    if not board["needs_owner"]:
        lines.append("  無")
    for project in board["projects"]:
        lines.extend(["", flat(project["name"]), f"  工作樹：{project['worktrees']['count']}"])
        for session in project["sessions"]:
            lines.append(f"  工作階段：{flat(session['name'])} [{session['session_id']}] {labels.get(session['status'], session['status'])}（自 {when(session['status_since'])}）")
            agents = session.get("agents") or {}
            if agents.get("total", 0) > 0:
                lines.append(f"    派出 agent：{agents['total']}（執行中 {agents.get('running', 0)}、完成 {agents.get('done', 0)}、失敗 {agents.get('failed', 0)}）")
            tool = session.get("running_tool")
            if tool:
                lines.append(f"    執行工具：{flat(tool['name'])} {flat(tool['detail'])}（自 {when(tool['started_at'])}）")
            if session.get("last_assistant"):
                reply = session["last_assistant"]
                lines.append(f"    最近回覆：{flat(reply['text'])}（{when(reply.get('at'))}）")
            if session.get("context_tokens") is not None:
                lines.append(f"    上下文大小：{session['context_tokens']} tokens")
        active = sorted((run for run in project["runs"] if run["state"] != "done"),
                        key=lambda run: run.get("started_at") or "", reverse=True)
        done = sorted((run for run in project["runs"] if run["state"] == "done"),
                      key=lambda run: run.get("started_at") or "", reverse=True)
        shown = (active + done)[:8]
        for run in shown:
            lines.append(f"  執行任務：{flat(run['ticket'])} {labels.get(run['state'], run['state'])}（最後事件：{flat(run['last_event_type'] or '無')}，{when(run['last_event_at'])}）")
        hidden_done = len(done) - sum(run["state"] == "done" for run in shown)
        if hidden_done:
            lines.append(f"  另有 {hidden_done} 個已完成")
        for merge in project["merges"][:5]:
            lines.append(f"  合併紀錄：{merge['sha']} {flat(merge['subject'])}（{when(merge['at'])}）")
        if project["scheduled_deploy"]:
            lines.append(f"  最近一次排程部署：{flat(project['scheduled_deploy']['last_line'])}")
    for error in board["errors"]:
        lines.append(f"讀取錯誤：{flat(error['path'])}：{flat(error['reason'])}")
    return "\n".join(lines)
