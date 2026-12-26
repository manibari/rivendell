"""Core TicketRunner orchestration loop for `sk runner`."""

from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import signal
import sys
import time
from typing import Any

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from ticket_runner_config import (
    classify_done_issue,
    gate_allows,
    issue_labels,
    runner_gate_labels,
    lookup_repo_profile,
    render_prompt,
    run_ready_check,
    select_candidates,
    sort_candidates,
)
from ticket_runner_io import (
    DISK_CRIT_PERCENT,
    MAX_CONSECUTIVE_FAILURES,
    MAX_LOST_POLLS,
    MAX_POLL_AWAKE_OVERHEAD_SECONDS,
    MAX_READ_FAILURES,
    STATE_FILENAME,
    STATE_VERSION,
    STOP_FILENAME,
    ReadFailure,
    RunnerConfigError,
    SignalInterrupt,
    ThreeReadFailures,
    append_history,
    atomic_write_json,
    disk_usage_percent,
    fetch_issue,
    fetch_open_issues,
    find_agent,
    find_live_session_by_name,
    format_iso,
    has_live_process,
    is_resumable_session,
    list_claude_agents,
    now_utc,
    parse_iso,
    report_non_finished,
    start_claude_session,
    stop_claude_session,
)


def _valid_pid(raw_pid: Any) -> int | None:
    if isinstance(raw_pid, int) and not isinstance(raw_pid, bool):
        return raw_pid
    return None


def _non_negative_float(raw_value: Any) -> float:
    if isinstance(raw_value, (int, float)) and not isinstance(raw_value, bool):
        return max(0.0, float(raw_value))
    return 0.0


def accumulate_awake_seconds(
    previous_seconds: float,
    last_poll: datetime,
    current_poll: datetime,
    poll_seconds: float,
) -> float:
    base = max(0.0, float(previous_seconds))
    elapsed = (current_poll - last_poll).total_seconds()
    if elapsed <= 0.0:
        return base
    cap = max(0.0, float(poll_seconds)) + MAX_POLL_AWAKE_OVERHEAD_SECONDS
    return base + min(elapsed, cap)


def _build_resumed_current(
    prev_current: dict[str, Any],
    canonical_repo: str,
    ticket: str,
    issue_number: int,
    session_id: str,
    session_name: str,
    entry: dict[str, Any] | None,
) -> dict[str, Any]:
    return {
        "repo": canonical_repo,
        "ticket": ticket,
        "issue": issue_number,
        "title": str(prev_current.get("title") or ""),
        "kind": str(prev_current.get("kind") or "feature"),
        "session_id": session_id,
        "session_name": session_name,
        "session_state": entry.get("state") if entry else None,
        "session_pid": _valid_pid(entry.get("pid") if entry else None),
        "started_at": prev_current.get("started_at") or format_iso(now_utc()),
        "blocked_since": prev_current.get("blocked_since"),
        "active_seconds": _non_negative_float(prev_current.get("active_seconds")),
        "blocked_seconds": _non_negative_float(prev_current.get("blocked_seconds")),
        "lost_polls": int(prev_current.get("lost_polls") or 0),
        "read_failures": 0,
    }


class TicketRunner:
    """Foreground single-machine ticket runner."""

    def __init__(
        self,
        *,
        state_dir: Path,
        profiles: dict[str, dict[str, Any]],
        target_repos: list[tuple[str, dict[str, Any]]],
        max_tickets: int,
        poll_seconds: float,
    ) -> None:
        self.state_dir = state_dir
        self.profiles = profiles
        self.target_repos = target_repos
        self.max_tickets = max_tickets
        self.poll_seconds = poll_seconds
        self.owned_sessions: set[str] = set()
        self.seen_issues: set[tuple[str, int]] = set()
        self.state: dict[str, Any] = {
            "version": STATE_VERSION,
            "status": "running",
            "pid": os.getpid(),
            "started_at": format_iso(now_utc()),
            "updated_at": format_iso(now_utc()),
            "repos": [repo_name for repo_name, _ in target_repos],
            "max_tickets": max_tickets,
            "completed_tickets": 0,
            "consecutive_failures": 0,
            "stop_requested": False,
            "stop_reason": None,
            "current": None,
        }

    @property
    def state_path(self) -> Path:
        return self.state_dir / STATE_FILENAME

    @property
    def stop_path(self) -> Path:
        return self.state_dir / STOP_FILENAME

    def save_state(self) -> None:
        self.state["updated_at"] = format_iso(now_utc())
        self.state["stop_requested"] = self.stop_path.exists()
        atomic_write_json(self.state_path, self.state)

    def clear_stop_request(self) -> None:
        if self.stop_path.exists():
            try:
                self.stop_path.unlink()
            except OSError:
                pass
        self.state["stop_requested"] = False

    def sleep_poll(self) -> None:
        if self.poll_seconds > 0:
            time.sleep(self.poll_seconds)

    def call_with_read_retries(self, operation, label: str) -> Any:
        failures = 0
        while True:
            try:
                return operation()
            except ReadFailure as exc:
                failures += 1
                if self.state.get("current") is not None:
                    self.state["current"]["read_failures"] = failures
                    self.save_state()
                if failures >= MAX_READ_FAILURES:
                    raise ThreeReadFailures(f"{label}: {exc}") from exc
                self.sleep_poll()

    def check_disk_limit(self) -> bool:
        used_percent = disk_usage_percent()
        if used_percent >= DISK_CRIT_PERCENT:
            self.state["status"] = "stopped"
            self.state["stop_reason"] = "disk_full"
            self.save_state()
            print(
                f"磁碟使用率已達 {used_percent}%（上限 {DISK_CRIT_PERCENT}%），停止排程器 / "
                f"Disk usage is {used_percent}% (limit {DISK_CRIT_PERCENT}%); stopping runner.",
                file=sys.stderr,
            )
            return False
        return True

    def settle_ticket(
        self,
        *,
        repo: str,
        ticket: str,
        issue_number: int,
        kind: str,
        session_id: str,
        started_dt,
        result: str,
        reason: str,
    ) -> str:
        end_dt = now_utc()
        minutes = round(max(0.0, (end_dt - started_dt).total_seconds()) / 60.0, 2)

        if result != "finished":
            report_non_finished(
                repo=repo,
                ticket=ticket,
                issue_number=issue_number,
                session_id=session_id,
                result=result,
                minutes=minutes,
                reason=reason,
            )

        history_record = {
            "repo": repo,
            "ticket": ticket,
            "issue": issue_number,
            "kind": kind,
            "session_id": session_id,
            "start": format_iso(started_dt),
            "end": format_iso(end_dt),
            "minutes": minutes,
            "result": result,
            "reason": reason,
        }
        append_history(self.state_dir, history_record)

        self.seen_issues.add((repo, issue_number))
        self.state["current"] = None
        self.state["completed_tickets"] += 1
        if result == "finished":
            self.state["consecutive_failures"] = 0
        else:
            self.state["consecutive_failures"] += 1
        self.save_state()

        print(
            f"票 {repo} {ticket} (#{issue_number}) 結束：結果={result}，耗時={minutes:.1f} 分鐘（{reason}） / "
            f"Ticket {repo} {ticket} (#{issue_number}) ended: result={result}, {minutes:.1f} min ({reason})"
        )
        return result

    def watch_current_session(self, profile: dict[str, Any]) -> str:
        current = self.state["current"]
        assert current is not None
        repo = str(current["repo"])
        ticket = str(current["ticket"])
        issue_number = int(current["issue"])
        kind = str(current["kind"])
        session_id = str(current["session_id"])
        self.owned_sessions.add(session_id)

        started_dt = parse_iso(current.get("started_at")) or now_utc()
        current["started_at"] = format_iso(started_dt)
        blocked_since_dt = parse_iso(current.get("blocked_since"))
        active_seconds = _non_negative_float(current.get("active_seconds"))
        blocked_seconds = _non_negative_float(current.get("blocked_seconds"))
        current["active_seconds"] = round(active_seconds, 6)
        current["blocked_seconds"] = round(blocked_seconds, 6)
        lost_polls = int(current.get("lost_polls") or 0)
        read_failures = int(current.get("read_failures") or 0)
        max_minutes = float(profile["max_minutes"])
        blocked_minutes = float(profile["blocked_minutes"])
        review_label = str(profile["review_label"])

        self.save_state()
        last_poll_dt = now_utc()
        result = ""
        reason = ""

        while True:
            try:
                agents = list_claude_agents()
            except ReadFailure as exc:
                read_failures += 1
                current["read_failures"] = read_failures
                self.save_state()
                if read_failures >= MAX_READ_FAILURES:
                    raise ThreeReadFailures(f"claude agents: {exc}") from exc
                self.sleep_poll()
                continue

            read_failures = 0
            current["read_failures"] = 0
            entry = find_agent(agents, session_id)
            now = now_utc()
            prev_poll_dt = last_poll_dt
            last_poll_dt = now
            active_seconds = accumulate_awake_seconds(
                active_seconds, prev_poll_dt, now, self.poll_seconds
            )
            current["active_seconds"] = round(active_seconds, 6)
            active_minutes = active_seconds / 60.0

            if entry is None:
                current["session_state"] = "missing"
                current["session_pid"] = None
                lost_polls += 1
                current["lost_polls"] = lost_polls
                self.save_state()
                if lost_polls >= MAX_LOST_POLLS:
                    result = "lost"
                    reason = "session missing from claude agents for 3 consecutive polls"
                    break
                self.sleep_poll()
                continue

            agent_state = str(entry.get("state") or "")
            current["session_state"] = agent_state
            current["session_pid"] = _valid_pid(entry.get("pid"))

            if agent_state == "done":
                lost_polls = 0
                blocked_since_dt = None
                blocked_seconds = 0.0
                current["lost_polls"] = 0
                current["blocked_since"] = None
                current["blocked_seconds"] = 0.0
                try:
                    issue = fetch_issue(repo, issue_number)
                except ReadFailure as exc:
                    read_failures += 1
                    current["read_failures"] = read_failures
                    self.save_state()
                    if read_failures >= MAX_READ_FAILURES:
                        raise ThreeReadFailures(f"gh issue {repo}#{issue_number}: {exc}") from exc
                    self.sleep_poll()
                    continue
                result, reason = classify_done_issue(issue, review_label)
                self.save_state()
                break

            if agent_state == "working":
                blocked_since_dt = None
                blocked_seconds = 0.0
                current["blocked_since"] = None
                current["blocked_seconds"] = 0.0
                if not has_live_process(entry):
                    lost_polls += 1
                    current["lost_polls"] = lost_polls
                    self.save_state()
                    if lost_polls >= MAX_LOST_POLLS:
                        result = "lost"
                        reason = "session had no live process while working for 3 consecutive polls"
                        break
                    self.sleep_poll()
                    continue
                lost_polls = 0
                current["lost_polls"] = 0
                self.save_state()
                if active_minutes > max_minutes:
                    result = "timeout"
                    reason = f"exceeded max_minutes ({max_minutes:g})"
                    break
                self.sleep_poll()
                continue

            if agent_state == "blocked":
                lost_polls = 0
                current["lost_polls"] = 0
                if blocked_since_dt is None:
                    blocked_since_dt = now
                    current["blocked_since"] = format_iso(now)
                    if blocked_seconds > 0.0:
                        blocked_seconds = accumulate_awake_seconds(
                            blocked_seconds, prev_poll_dt, now, self.poll_seconds
                        )
                else:
                    blocked_seconds = accumulate_awake_seconds(
                        blocked_seconds, prev_poll_dt, now, self.poll_seconds
                    )
                current["blocked_seconds"] = round(blocked_seconds, 6)
                self.save_state()
                blocked_elapsed_min = blocked_seconds / 60.0
                if blocked_elapsed_min > blocked_minutes:
                    result = "blocked"
                    reason = f"blocked for {blocked_elapsed_min:.2f} min (limit {blocked_minutes:g})"
                    break
                if active_minutes > max_minutes:
                    result = "timeout"
                    reason = f"exceeded max_minutes ({max_minutes:g})"
                    break
                self.sleep_poll()
                continue

            if not has_live_process(entry):
                lost_polls += 1
                current["lost_polls"] = lost_polls
                self.save_state()
                if lost_polls >= MAX_LOST_POLLS:
                    result = "lost"
                    reason = f"session in state '{agent_state}' with no live process for 3 consecutive polls"
                    break
            else:
                lost_polls = 0
                current["lost_polls"] = 0
                self.save_state()
                if active_minutes > max_minutes:
                    result = "timeout"
                    reason = f"exceeded max_minutes ({max_minutes:g})"
                    break
            self.sleep_poll()

        try:
            final_agents = list_claude_agents()
            final_entry = find_agent(final_agents, session_id)
            if final_entry is not None:
                final_state = str(final_entry.get("state") or "")
                current["session_state"] = final_state
                if result != "finished" and final_state == "done":
                    try:
                        issue = fetch_issue(repo, issue_number)
                        result, reason = classify_done_issue(issue, review_label)
                    except ReadFailure:
                        pass
        except ReadFailure:
            pass

        if not self.close_session(session_id):
            self.state.update(status="error", stop_reason="session_stop_failed",
                              unclosed_session_id=session_id)
            print(f"無法確認工作階段 {session_id} 已關閉，排程器停止接票 / "
                  f"Cannot confirm session {session_id} closed. Runner stopped.", file=sys.stderr)
        return self.settle_ticket(
            repo=repo,
            ticket=ticket,
            issue_number=issue_number,
            kind=kind,
            session_id=session_id,
            started_dt=started_dt,
            result=result,
            reason=reason,
        )

    def close_session(self, session_id: str) -> bool:
        for _ in range(3):
            if stop_claude_session(session_id, self.owned_sessions):
                return True
            try:
                if find_agent(list_claude_agents(), session_id) is None:
                    return True
            except ReadFailure:
                continue
        return False

    def settle_previous_session(
        self,
        *,
        canonical_repo: str,
        profile: dict[str, Any],
        prev_current: dict[str, Any],
        session_id: str,
        entry: dict[str, Any] | None,
    ) -> str:
        issue_number = int(prev_current["issue"])
        ticket = str(prev_current.get("ticket") or f"#{issue_number}")
        kind = str(prev_current.get("kind") or "feature")
        started_dt = parse_iso(prev_current.get("started_at")) or now_utc()
        issue = self.call_with_read_retries(
            lambda: fetch_issue(canonical_repo, issue_number),
            f"gh issue {canonical_repo}#{issue_number}",
        )
        done_result, done_reason = classify_done_issue(issue, str(profile["review_label"]))
        if done_result == "finished":
            result, reason = done_result, done_reason
        else:
            result = "lost"
            reason = (
                "previous session missing after restart"
                if entry is None
                else "previous session had no live process after restart"
            )
        return self.settle_ticket(
            repo=canonical_repo,
            ticket=ticket,
            issue_number=issue_number,
            kind=kind,
            session_id=session_id,
            started_dt=started_dt,
            result=result,
            reason=reason,
        )

    def maybe_resume_existing(self, previous_state: dict[str, Any] | None) -> bool:
        if not previous_state:
            return False
        prev_current = previous_state.get("current")
        if not isinstance(prev_current, dict):
            return False

        repo = prev_current.get("repo")
        issue_number = prev_current.get("issue")
        if not isinstance(repo, str) or not isinstance(issue_number, int) or isinstance(issue_number, bool):
            self.state["current"] = None
            self.save_state()
            return False

        matched = lookup_repo_profile(repo, self.profiles)
        if matched is None:
            self.state["current"] = None
            self.save_state()
            return False
        canonical_repo, profile = matched

        ticket = str(prev_current.get("ticket") or f"#{issue_number}")
        raw_name = prev_current.get("session_name")
        session_name = raw_name if isinstance(raw_name, str) and raw_name.strip() else f"runner {ticket}"
        session_id = prev_current.get("session_id")
        agents = self.call_with_read_retries(list_claude_agents, "claude agents")

        if not isinstance(session_id, str) or not session_id:
            recovered = find_live_session_by_name(
                agents, session_name, profile["path"], require_background=True
            )
            if recovered is None:
                self.state["current"] = None
                self.save_state()
                print(
                    f"找不到對應的執行中背景工作階段（{session_name}），清除未完成的啟動意圖 / "
                    f"No matching live background session ({session_name}); dropping unfinished start intent."
                )
                return False
            recovered_id = str(recovered["id"])
            self.state["current"] = _build_resumed_current(
                prev_current, canonical_repo, ticket, issue_number, recovered_id, session_name, recovered
            )
            self.seen_issues.add((canonical_repo, issue_number))
            print(
                f"從啟動意圖找回執行中的工作階段 {recovered_id}（{canonical_repo} {ticket} #{issue_number}） / "
                f"Recovered live session {recovered_id} from start intent ({canonical_repo} {ticket} #{issue_number})"
            )
            self.watch_current_session(profile)
            return True

        entry = find_agent(agents, session_id)
        if not is_resumable_session(entry):
            self.settle_previous_session(
                canonical_repo=canonical_repo,
                profile=profile,
                prev_current=prev_current,
                session_id=session_id,
                entry=entry,
            )
            return True

        self.state["current"] = _build_resumed_current(
            prev_current, canonical_repo, ticket, issue_number, session_id, session_name, entry
        )
        self.seen_issues.add((canonical_repo, issue_number))
        print(
            f"接續監看既有工作階段 {session_id}（{canonical_repo} {ticket} #{issue_number}） / "
            f"Resuming live session {session_id} ({canonical_repo} {ticket} #{issue_number})"
        )
        self.watch_current_session(profile)
        return True

    def start_session_with_intent(
        self,
        candidate: dict[str, Any],
        profile: dict[str, Any],
    ) -> str | None:
        repo = candidate["repo"]
        ticket = candidate["ticket"]
        issue_number = candidate["number"]
        kind = candidate["kind"]
        session_name = f"runner {ticket}"

        agents = self.call_with_read_retries(list_claude_agents, "claude agents")
        existing = find_live_session_by_name(
            agents, session_name, profile["path"], require_background=False
        )
        if existing is not None:
            existing_id = existing.get("id")
            print(
                f"略過 {repo} {ticket} (#{issue_number})：此倉庫已有執行中的工作階段 "
                f"'{session_name}' ({existing_id}) / "
                f"Skipping {repo} {ticket} (#{issue_number}): live session "
                f"'{session_name}' ({existing_id}) already exists in {profile['path']}"
            )
            return None

        names = runner_gate_labels(profile)
        latest = self.call_with_read_retries(
            lambda: fetch_issue(repo, issue_number), f"gh issue {repo}#{issue_number}"
        )
        if not gate_allows(repo, ticket, issue_number, set(issue_labels(latest)), names):
            return None

        prompt = render_prompt(repo, ticket, issue_number, str(profile["review_label"]))
        deferred_signals: list[int] = []

        def defer_signal(signum: int, _frame: Any) -> None:
            deferred_signals.append(signum)

        prev_int = signal.signal(signal.SIGINT, defer_signal)
        prev_term = signal.signal(signal.SIGTERM, defer_signal)
        try:
            self.state["current"] = {
                "repo": repo,
                "ticket": ticket,
                "issue": issue_number,
                "title": candidate["title"],
                "kind": kind,
                "session_id": None,
                "session_name": session_name,
                "session_state": "starting",
                "session_pid": None,
                "started_at": format_iso(now_utc()),
                "blocked_since": None,
                "active_seconds": 0.0,
                "blocked_seconds": 0.0,
                "lost_polls": 0,
                "read_failures": 0,
            }
            self.save_state()
            try:
                session_id, actual_name = start_claude_session(
                    profile["path"],
                    ticket,
                    profile["model"],
                    profile["autocompact"],
                    prompt,
                )
            except RunnerConfigError:
                self.state["current"] = None
                self.save_state()
                raise
            self.owned_sessions.add(session_id)
            self.state["current"]["session_id"] = session_id
            self.state["current"]["session_name"] = actual_name
            self.state["current"]["session_state"] = "working"
            self.save_state()
        finally:
            signal.signal(signal.SIGINT, prev_int)
            signal.signal(signal.SIGTERM, prev_term)

        if deferred_signals:
            raise SignalInterrupt(deferred_signals[0])
        return session_id

    def next_ready_candidate(self) -> tuple[dict[str, Any], dict[str, Any]] | None:
        all_candidates: list[dict[str, Any]] = []
        profile_map = dict(self.target_repos)
        for repo_name, profile in self.target_repos:
            issues = self.call_with_read_retries(
                lambda target_repo=repo_name: fetch_open_issues(target_repo),
                f"gh open issues ({repo_name})",
            )
            all_candidates.extend(select_candidates(repo_name, profile, issues))

        for candidate in sort_candidates(all_candidates):
            issue_key = (candidate["repo"], candidate["number"])
            if issue_key in self.seen_issues:
                continue
            check = self.call_with_read_retries(
                lambda item=candidate: run_ready_check(item["repo"], item["ticket"], item["kind"]),
                f"ready_check ({candidate['repo']} {candidate['ticket']})",
            )
            if not check["ready"]:
                self.seen_issues.add(issue_key)
                detail = "; ".join(check["reasons"])
                print(
                    f"略過未通過派工前檢查的票 {candidate['repo']} {candidate['ticket']} (#{candidate['number']})：{detail} / "
                    f"Skipping unready ticket {candidate['repo']} {candidate['ticket']} (#{candidate['number']}): {detail}"
                )
                continue
            return candidate, profile_map[candidate["repo"]]
        return None

    def check_post_ticket_stop_rules(self) -> tuple[bool, int]:
        if self.state["stop_reason"] == "session_stop_failed":
            return True, 1
        if self.state["consecutive_failures"] >= MAX_CONSECUTIVE_FAILURES:
            self.state["status"] = "stopped"
            self.state["stop_reason"] = "two_failures"
            self.save_state()
            print(
                f"連續 {self.state['consecutive_failures']} 張票未完成，停止排程器 / "
                f"{self.state['consecutive_failures']} consecutive non-finished results; stopping runner.",
                file=sys.stderr,
            )
            return True, 1

        if self.stop_path.exists():
            self.clear_stop_request()
            self.state["status"] = "stopped"
            self.state["stop_reason"] = "stop_requested"
            self.save_state()
            print("已依停止請求結束排程器 / Stopped runner as requested.")
            return True, 0

        if self.state["completed_tickets"] >= self.max_tickets:
            self.state["status"] = "stopped"
            self.state["stop_reason"] = "max_reached"
            self.save_state()
            print(
                f"已完成上限 {self.max_tickets} 張票，結束排程器 / "
                f"Reached max tickets ({self.max_tickets}); stopping runner."
            )
            return True, 0

        return False, 0

    def run(self, previous_state: dict[str, Any] | None) -> int:
        self.clear_stop_request()
        if isinstance(previous_state, dict) and isinstance(previous_state.get("current"), dict):
            self.state["current"] = dict(previous_state["current"])
        self.save_state()

        try:
            resumed = self.maybe_resume_existing(previous_state)
            if resumed:
                should_stop, exit_code = self.check_post_ticket_stop_rules()
                if should_stop:
                    return exit_code

            while True:
                if not self.check_disk_limit():
                    return 1
                if self.stop_path.exists():
                    self.clear_stop_request()
                    self.state["status"] = "stopped"
                    self.state["stop_reason"] = "stop_requested"
                    self.save_state()
                    print("已依停止請求結束排程器 / Stopped runner as requested.")
                    return 0

                chosen = self.next_ready_candidate()
                if chosen is None:
                    self.state["status"] = "idle"
                    self.state["stop_reason"] = "queue_empty"
                    self.save_state()
                    print("佇列已空，沒有可執行的票 / Queue is empty; no tickets to run.")
                    return 0

                candidate, profile = chosen
                repo = candidate["repo"]
                ticket = candidate["ticket"]
                issue_number = candidate["number"]
                kind = candidate["kind"]
                self.seen_issues.add((repo, issue_number))

                session_id = self.start_session_with_intent(candidate, profile)
                if session_id is None:
                    continue

                print(
                    f"開始執行 {repo} {ticket} (#{issue_number}, {kind})：工作階段 {session_id} / "
                    f"Started {repo} {ticket} (#{issue_number}, {kind}): session {session_id}"
                )

                self.watch_current_session(profile)

                should_stop, exit_code = self.check_post_ticket_stop_rules()
                if should_stop:
                    return exit_code

        except ThreeReadFailures as exc:
            self.state["status"] = "error"
            self.state["stop_reason"] = "read_error"
            self.save_state()
            current = self.state.get("current")
            if isinstance(current, dict) and current.get("session_id"):
                session_id = current["session_id"]
                print(
                    f"連續三次無法讀取 GitHub 或 claude（{exc}），保留工作階段 {session_id} 並離開。"
                    f"接續：claude attach {session_id} / "
                    f"Three consecutive GitHub or claude read failures ({exc}); "
                    f"keeping session {session_id} alive. Attach: claude attach {session_id}",
                    file=sys.stderr,
                )
            else:
                print(
                    f"連續三次無法讀取 GitHub 或 claude（{exc}），排程器離開 / "
                    f"Three consecutive GitHub or claude read failures ({exc}); exiting.",
                    file=sys.stderr,
                )
            return 2

        except ReadFailure as exc:
            self.state["status"] = "error"
            self.state["stop_reason"] = "read_error"
            self.save_state()
            print(
                f"無法啟動或讀取工作階段：{exc} / Cannot start or read session: {exc}",
                file=sys.stderr,
            )
            return 2

        except SignalInterrupt as sig:
            self.state["status"] = "interrupted"
            self.state["stop_reason"] = "signal"
            self.save_state()
            current = self.state.get("current")
            if isinstance(current, dict) and current.get("session_id"):
                session_id = current["session_id"]
                print(
                    f"收到中斷訊號，保留工作階段持續執行。接續：claude attach {session_id} / "
                    f"Interrupted; session kept alive. Attach with: claude attach {session_id}",
                    file=sys.stderr,
                )
            else:
                print(
                    "收到中斷訊號，排程器已停止 / Interrupted; runner stopped.",
                    file=sys.stderr,
                )
            return 128 + sig.signum
