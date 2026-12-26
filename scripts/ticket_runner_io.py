"""GitHub, Claude CLI, Telegram, disk, and state-file I/O for `sk runner`.

State files (default `~/.local/state/sk/runner/`, override with `SK_RUNNER_STATE`):

1. `state.json` (written atomically via temp file + `os.replace`):
   - `version` (int): Schema version (currently `1`).
   - `status` (str): Runner status: `"running"`, `"idle"`, `"stopped"`,
     `"interrupted"`, or `"error"`.
   - `pid` (int | null): PID of the runner process that last updated the file.
   - `started_at` (str | null): ISO-8601 UTC start timestamp of the runner run.
   - `updated_at` (str): ISO-8601 UTC timestamp of the last state write.
   - `repos` (list[str]): Enabled repository slugs (`owner/name`) targeted by the run.
   - `max_tickets` (int | null): `--max` ticket cap for this run.
   - `completed_tickets` (int): Number of tickets completed in this run.
   - `consecutive_failures` (int): Consecutive non-`finished` results in this run.
   - `stop_requested` (bool): True when `sk runner stop` asked to stop after the
     current ticket.
   - `stop_reason` (str | null): Stop reason (`"queue_empty"`, `"max_reached"`,
     `"stop_requested"`, `"two_failures"`, `"disk_full"`, `"read_error"`,
     `"signal"`, `"session_stop_failed"`, or null while running).
   - `unclosed_session_id` (str, only after `"session_stop_failed"`): The
     finished session that `claude stop` did not close.
   - `current` (dict | null): Active ticket and Claude session (or start intent
     with `session_id: null` written before `claude --bg`), or null when idle:
     - `repo` (str): Repository slug (`owner/name`).
     - `ticket` (str): Ticket ID parsed from issue title (for example `"RIV-061"`).
     - `issue` (int): GitHub issue number.
     - `title` (str): GitHub issue title.
     - `kind` (str): `"fix"` or `"feature"`.
     - `session_id` (str | null): 8-hex Claude background session ID, or null
       while `claude --bg` is starting.
     - `session_name` (str): Claude session name (`"runner <TICKET>"`).
     - `session_state` (str | null): Last observed Claude `state`
       (`"starting"`, `"working"`, `"done"`, `"blocked"`, `"missing"`, etc.).
     - `session_pid` (int | null): Last observed Claude process PID.
     - `started_at` (str): ISO-8601 UTC timestamp when the ticket session began.
     - `blocked_since` (str | null): ISO-8601 UTC timestamp when continuous
       `"blocked"` state started, or null.
     - `active_seconds` (float): Accumulated awake seconds for this session,
       capped at `poll_seconds + 60` per poll and used for `max_minutes`
       timeout checks (missing in older state files defaults to `0.0`).
     - `blocked_seconds` (float): Accumulated awake seconds in the current
       continuous `"blocked"` state, capped at `poll_seconds + 60` per poll and
       used for `blocked_minutes` checks (missing in older state files defaults
       to `0.0`).
     - `lost_polls` (int): Consecutive polls where the session was missing or had
       no live process while working.
     - `read_failures` (int): Consecutive polls where GitHub or Claude failed to read.

2. `history.jsonl` (one JSON object appended per completed ticket):
   - `repo` (str): Repository slug (`owner/name`).
   - `ticket` (str): Ticket ID.
   - `issue` (int): GitHub issue number.
   - `kind` (str): `"fix"` or `"feature"`.
   - `session_id` (str): 8-hex Claude background session ID.
   - `start` (str): ISO-8601 UTC start timestamp of the ticket session.
   - `end` (str): ISO-8601 UTC end timestamp of the ticket session.
   - `minutes` (float): Elapsed wall-clock duration in minutes.
   - `result` (str): One of `"finished"`, `"unfinished"`, `"blocked"`,
     `"timeout"`, or `"lost"`.
   - `reason` (str): Short English explanation of the outcome.
"""

from __future__ import annotations

from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / "data/ticket-runner.json"
DEFAULT_PROMPT = ROOT / "data/ticket-runner-prompt.md"
READY_CHECK_SCRIPT = ROOT / "scripts/ready_check.py"
READY_CHECK_PROFILES = ROOT / "data/ready-check.json"
SK_BIN = ROOT / "bin/sk"
DEFAULT_STATE_DIR = Path.home() / ".local/state/sk/runner"

LOCK_FILENAME = "runner.lock"
STATE_FILENAME = "state.json"
HISTORY_FILENAME = "history.jsonl"
STOP_FILENAME = "stop.request"

FIX_LABEL = "runner:fix"
FEATURE_LABEL = "runner:feature"
HOLD_LABEL = "runner:hold"
HOLD_LABEL_COLOR = "D93F0B"
HOLD_LABEL_DESC = "Paused by ticket runner"
TRUSTED_AUTHOR_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})

DEFAULT_MAX_TICKETS = 3
DEFAULT_POLL_SECONDS = 30.0
MAX_POLL_AWAKE_OVERHEAD_SECONDS = 60.0
DISK_CRIT_PERCENT = 95
MAX_READ_FAILURES = 3
MAX_LOST_POLLS = 3
MAX_CONSECUTIVE_FAILURES = 2
STATE_VERSION = 1

ATTACH_RE = re.compile(r"\bclaude\s+attach\s+([0-9a-fA-F]{8})\b")
TICKET_ID_RE = re.compile(r"^([A-Za-z][A-Za-z0-9]*-\d+)(?=$|[^A-Za-z0-9-])")
PERCENT_RE = re.compile(r"^(\d+)%$")


class RunnerConfigError(Exception):
    """Raised when runner configuration or repo selection is invalid."""


class ReadFailure(Exception):
    """Raised when GitHub or Claude CLI output cannot be read."""


class ThreeReadFailures(Exception):
    """Raised after three consecutive GitHub or Claude read failures."""


class SignalInterrupt(BaseException):
    """Raised when SIGINT or SIGTERM interrupts the runner."""

    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def format_iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_iso(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def normalize_path_str(raw: str | Path | None) -> str | None:
    if not raw:
        return None
    try:
        return str(Path(raw).expanduser().resolve())
    except OSError:
        return str(Path(raw).expanduser())


def atomic_write_json(target: Path, payload: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
            handle.flush()
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def append_history(state_dir: Path, record: dict[str, Any]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    history_path = state_dir / HISTORY_FILENAME
    line = json.dumps(record, ensure_ascii=False) + "\n"
    with open(history_path, "a", encoding="utf-8") as handle:
        handle.write(line)
        handle.flush()


def read_state(state_dir: Path) -> dict[str, Any] | None:
    state_path = state_dir / STATE_FILENAME
    if not state_path.is_file():
        return None
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def read_history(state_dir: Path, limit: int | None = None) -> list[dict[str, Any]]:
    history_path = state_dir / HISTORY_FILENAME
    if not history_path.is_file():
        return []
    records: list[dict[str, Any]] = []
    try:
        lines = history_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            item = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            records.append(item)
    if limit is not None and limit > 0:
        return records[-limit:]
    return records


def is_runner_locked(state_dir: Path) -> bool:
    lock_path = state_dir / LOCK_FILENAME
    if not lock_path.exists():
        return False
    try:
        handle = open(lock_path, "rb")
    except OSError:
        return False
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        return False
    except OSError:
        return False
    finally:
        handle.close()


def disk_usage_percent() -> int:
    home_dir = str(Path.home())
    try:
        result = subprocess.run(
            ["df", "-Pk", home_dir],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            last_line = result.stdout.strip().splitlines()[-1]
            tokens = last_line.split()
            for token in tokens:
                match = PERCENT_RE.match(token)
                if match:
                    return int(match.group(1))
    except (OSError, subprocess.SubprocessError, ValueError):
        pass

    stat = os.statvfs(home_dir)
    used_blocks = stat.f_blocks - stat.f_bfree
    total_usable = used_blocks + stat.f_bavail
    if total_usable <= 0:
        return 0
    return int(round((used_blocks / total_usable) * 100))


def extract_tg_notify_function() -> str | None:
    if not SK_BIN.is_file():
        return None
    try:
        lines = SK_BIN.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    collected: list[str] = []
    inside = False
    for line in lines:
        if not inside and line.strip() == "tg_notify() {":
            inside = True
        if inside:
            collected.append(line)
            if line.strip() == "}":
                return "\n".join(collected)
    return None


def send_telegram(message: str) -> bool:
    """Send one Telegram message using the same tg_notify code as `sk check disk --notify`."""
    tg_func = extract_tg_notify_function()
    if not tg_func:
        return False
    script = f"{tg_func}\ntg_notify \"$1\"\n"
    try:
        result = subprocess.run(
            ["bash", "-c", script, "_", message],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def gh_bin() -> str:
    return os.environ.get("SK_GH_BIN", "gh")


def claude_bin() -> str:
    return os.environ.get("SK_CLAUDE_BIN", "claude")


def gh_api_json(args: list[str], *, input_data: str | None = None) -> Any:
    try:
        result = subprocess.run(
            [gh_bin(), "api", *args],
            input=input_data,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ReadFailure(f"gh api error: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip().splitlines()
        summary = detail[0] if detail else f"exit {result.returncode}"
        raise ReadFailure(f"gh api failed ({result.returncode}): {summary}")
    output = result.stdout.strip()
    if not output:
        return None
    try:
        return json.loads(output)
    except json.JSONDecodeError as exc:
        raise ReadFailure("gh api returned invalid JSON") from exc


def flatten_pages(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        raise ReadFailure("gh api returned unexpected list structure")
    items: list[dict[str, Any]] = []
    for entry in raw:
        page = entry if isinstance(entry, list) else [entry]
        for item in page:
            if not isinstance(item, dict):
                raise ReadFailure("gh api returned invalid item entry")
            items.append(item)
    return items


def fetch_open_issues(repo: str) -> list[dict[str, Any]]:
    path = f"repos/{repo}/issues?state=open&per_page=100"
    raw = gh_api_json([path, "--paginate", "--slurp"])
    issues: list[dict[str, Any]] = []
    for item in flatten_pages(raw):
        if "pull_request" in item:
            continue
        if (item.get("state") or "open").lower() != "open":
            continue
        issues.append(item)
    return issues


def fetch_issue(repo: str, number: int) -> dict[str, Any]:
    raw = gh_api_json([f"repos/{repo}/issues/{number}"])
    if not isinstance(raw, dict):
        raise ReadFailure(f"invalid issue payload for {repo}#{number}")
    return raw


def ensure_label(repo: str, label_name: str, color: str, description: str) -> None:
    raw = gh_api_json([f"repos/{repo}/labels?per_page=100", "--paginate", "--slurp"])
    existing = {
        item.get("name")
        for item in flatten_pages(raw)
        if isinstance(item.get("name"), str)
    }
    if label_name in existing:
        return
    payload = json.dumps(
        {"name": label_name, "color": color, "description": description},
        ensure_ascii=False,
    )
    gh_api_json(
        ["--method", "POST", f"repos/{repo}/labels", "--input", "-"],
        input_data=payload,
    )


def add_issue_label(repo: str, number: int, label_name: str) -> None:
    payload = json.dumps({"labels": [label_name]}, ensure_ascii=False)
    gh_api_json(
        ["--method", "POST", f"repos/{repo}/issues/{number}/labels", "--input", "-"],
        input_data=payload,
    )


def post_issue_comment(repo: str, number: int, body: str) -> None:
    payload = json.dumps({"body": body}, ensure_ascii=False)
    gh_api_json(
        ["--method", "POST", f"repos/{repo}/issues/{number}/comments", "--input", "-"],
        input_data=payload,
    )


def start_claude_session(
    repo_path: Path,
    ticket: str,
    model: str,
    autocompact: str,
    prompt: str,
) -> tuple[str, str]:
    if not repo_path.is_dir():
        raise RunnerConfigError(
            f"找不到倉庫目錄：{repo_path} / Repository directory not found: {repo_path}"
        )
    session_name = f"runner {ticket}"
    command = [
        claude_bin(),
        "--bg",
        "-n",
        session_name,
        "--model",
        model,
        "--permission-mode",
        "auto",
        "--autocompact",
        autocompact,
        prompt,
    ]
    try:
        result = subprocess.run(
            command,
            cwd=str(repo_path),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ReadFailure(f"failed to start claude session: {exc}") from exc
    combined = "\n".join(part for part in (result.stdout, result.stderr) if part)
    if result.returncode != 0:
        first_line = combined.strip().splitlines()[0] if combined.strip() else f"exit {result.returncode}"
        raise ReadFailure(f"claude --bg failed ({result.returncode}): {first_line}")
    match = ATTACH_RE.search(combined)
    if not match:
        raise ReadFailure("claude --bg output missing 'claude attach <id>' line")
    return match.group(1), session_name


def list_claude_agents() -> list[dict[str, Any]]:
    try:
        result = subprocess.run(
            [claude_bin(), "agents", "--json", "--all"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ReadFailure(f"claude agents error: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip().splitlines()
        summary = detail[0] if detail else f"exit {result.returncode}"
        raise ReadFailure(f"claude agents failed ({result.returncode}): {summary}")
    try:
        parsed = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise ReadFailure("claude agents returned invalid JSON") from exc
    if not isinstance(parsed, list):
        raise ReadFailure("claude agents returned non-list JSON")
    return [entry for entry in parsed if isinstance(entry, dict)]


def stop_claude_session(session_id: str, owned_sessions: set[str]) -> bool:
    if session_id not in owned_sessions:
        raise RuntimeError(f"Refusing to stop unowned session: {session_id}")
    try:
        result = subprocess.run(
            [claude_bin(), "stop", session_id],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def find_agent(agents: list[dict[str, Any]], session_id: str) -> dict[str, Any] | None:
    for entry in agents:
        if entry.get("id") == session_id:
            return entry
    return None


def has_live_process(entry: dict[str, Any]) -> bool:
    pid = entry.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def is_resumable_session(entry: dict[str, Any] | None) -> bool:
    if entry is None:
        return False
    if entry.get("state") == "done":
        return True
    return has_live_process(entry)


def find_live_session_by_name(
    agents: list[dict[str, Any]],
    session_name: str,
    repo_path: Path,
    *,
    require_background: bool = True,
) -> dict[str, Any] | None:
    target_cwd = normalize_path_str(repo_path)
    if target_cwd is None:
        return None
    for entry in agents:
        if entry.get("name") != session_name:
            continue
        if require_background and entry.get("kind") != "background":
            continue
        entry_id = entry.get("id")
        if not isinstance(entry_id, str) or not entry_id:
            continue
        entry_cwd = normalize_path_str(entry.get("cwd"))
        if entry_cwd is None or entry_cwd != target_cwd:
            continue
        if not has_live_process(entry):
            continue
        return entry
    return None


def report_non_finished(
    *,
    repo: str,
    ticket: str,
    issue_number: int,
    session_id: str,
    result: str,
    minutes: float,
    reason: str,
) -> None:
    try:
        ensure_label(repo, HOLD_LABEL, HOLD_LABEL_COLOR, HOLD_LABEL_DESC)
        add_issue_label(repo, issue_number, HOLD_LABEL)
    except ReadFailure as exc:
        print(
            f"警告：無法加上 {HOLD_LABEL} 標籤於 {repo}#{issue_number}：{exc} / "
            f"Warning: failed to add {HOLD_LABEL} on {repo}#{issue_number}: {exc}",
            file=sys.stderr,
        )

    comment_body = (
        f"排程器已暫停此票（結果：{result}，耗時：{minutes:.1f} 分鐘，原因：{reason}），"
        f"已加上 `{HOLD_LABEL}`。接續工作：`claude attach {session_id}`\n"
        f" / \n"
        f"Ticket runner paused this ticket (result: {result}, duration: {minutes:.1f} min, "
        f"reason: {reason}) and added `{HOLD_LABEL}`. Resume with: `claude attach {session_id}`"
    )
    try:
        post_issue_comment(repo, issue_number, comment_body)
    except ReadFailure as exc:
        print(
            f"警告：無法張貼留言於 {repo}#{issue_number}：{exc} / "
            f"Warning: failed to post comment on {repo}#{issue_number}: {exc}",
            file=sys.stderr,
        )

    alert_text = (
        f"排程器暫停 {repo} {ticket} (#{issue_number})：結果 {result}，"
        f"耗時 {minutes:.1f} 分鐘，接續：claude attach {session_id} / "
        f"Runner paused {repo} {ticket} (#{issue_number}): result={result}, "
        f"{minutes:.1f} min, attach: claude attach {session_id}"
    )
    send_telegram(alert_text)
