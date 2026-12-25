"""Shared fake binaries and test base class for ticket runner tests."""

from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/ticket_runner.py"
RIV = "manibari/rivendell"
ERP = "Chimes-AI-Projects/Chimes-ERP"


FAKE_GH_CODE = """#!/usr/bin/env python3
import json
import sys
from pathlib import Path

root = Path(__file__).resolve().parent
state_file = root / "gh_state.json"
data = json.loads(state_file.read_text(encoding="utf-8"))
args = sys.argv[1:]

def save():
    state_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

if not args or args[0] != "api":
    sys.exit(9)

method = "GET"
path = None
use_stdin = False
idx = 1
while idx < len(args):
    token = args[idx]
    if token in ("--method", "-X"):
        method = args[idx + 1].upper()
        idx += 2
    elif token == "--input":
        use_stdin = args[idx + 1] == "-"
        idx += 2
    elif token in ("--paginate", "--slurp"):
        idx += 1
    elif path is None:
        path = token
        idx += 1
    else:
        idx += 1

data.setdefault("calls", []).append({"method": method, "path": path})

fail_remaining = int(data.get("fail_reads", 0))
if method == "GET" and fail_remaining > 0:
    data["fail_reads"] = fail_remaining - 1
    save()
    print("simulated gh read failure", file=sys.stderr)
    sys.exit(7)

body = json.loads(sys.stdin.read()) if use_stdin else None
clean_path = (path or "").split("?", 1)[0]
parts = clean_path.split("/")
if len(parts) < 4 or parts[0] != "repos":
    save()
    sys.exit(8)

repo = f"{parts[1]}/{parts[2]}"
resource = parts[3]

if method == "GET" and resource == "issues" and len(parts) == 4:
    issues = data.get("issues", {}).get(repo, [])
    open_issues = [item for item in issues if item.get("state", "open") == "open"]
    save()
    print(json.dumps([open_issues], ensure_ascii=False))
    sys.exit(0)

if method == "GET" and resource == "issues" and len(parts) == 5:
    number = int(parts[4])
    for item in data.get("issues", {}).get(repo, []):
        if item.get("number") == number:
            save()
            print(json.dumps(item, ensure_ascii=False))
            sys.exit(0)
    save()
    sys.exit(4)

if method == "GET" and resource == "labels" and len(parts) == 4:
    labels = data.get("labels", {}).get(repo, [])
    save()
    print(json.dumps([[{"name": name} for name in labels]], ensure_ascii=False))
    sys.exit(0)

if method == "POST" and resource == "labels" and len(parts) == 4:
    name = body["name"]
    repo_labels = data.setdefault("labels", {}).setdefault(repo, [])
    if name not in repo_labels:
        repo_labels.append(name)
    data.setdefault("created_labels", []).append({"repo": repo, "name": name})
    save()
    print(json.dumps({"name": name}, ensure_ascii=False))
    sys.exit(0)

if method == "POST" and resource == "issues" and len(parts) == 6 and parts[5] == "labels":
    number = int(parts[4])
    added = body.get("labels", [])
    for item in data.get("issues", {}).get(repo, []):
        if item.get("number") == number:
            existing = {entry["name"] for entry in item.get("labels", [])}
            for label_name in added:
                if label_name not in existing:
                    item.setdefault("labels", []).append({"name": label_name})
    data.setdefault("added_labels", []).append({"repo": repo, "issue": number, "labels": added})
    save()
    print(json.dumps(added, ensure_ascii=False))
    sys.exit(0)

if method == "POST" and resource == "issues" and len(parts) == 6 and parts[5] == "comments":
    number = int(parts[4])
    comment = {"repo": repo, "issue": number, "body": body.get("body", "")}
    data.setdefault("comments", []).append(comment)
    save()
    print(json.dumps({"id": len(data["comments"]), "body": comment["body"]}, ensure_ascii=False))
    sys.exit(0)

save()
sys.exit(9)
"""


FAKE_CLAUDE_CODE = """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

root = Path(__file__).resolve().parent
state_file = root / "claude_state.json"
gh_state_file = root / "gh_state.json"
data = json.loads(state_file.read_text(encoding="utf-8"))
args = sys.argv[1:]

def save():
    state_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

if not args:
    sys.exit(9)

if args[0] == "--bg":
    name = ""
    model = ""
    autocompact = ""
    permission_mode = ""
    idx = 1
    prompt = ""
    while idx < len(args):
        token = args[idx]
        if token == "-n":
            name = args[idx + 1]
            idx += 2
        elif token == "--model":
            model = args[idx + 1]
            idx += 2
        elif token == "--autocompact":
            autocompact = args[idx + 1]
            idx += 2
        elif token == "--permission-mode":
            permission_mode = args[idx + 1]
            idx += 2
        else:
            prompt = token
            idx += 1

    intent_at_start = None
    runner_state_dir = os.environ.get("SK_RUNNER_STATE", "").strip()
    if runner_state_dir:
        runner_state_path = Path(runner_state_dir) / "state.json"
        if runner_state_path.is_file():
            try:
                intent_at_start = json.loads(runner_state_path.read_text(encoding="utf-8")).get("current")
            except (OSError, json.JSONDecodeError):
                intent_at_start = None

    seq = int(data.get("next_seq", 1))
    data["next_seq"] = seq + 1
    session_id = f"a1b2c3{seq:02x}"
    cwd_now = os.getcwd()
    data.setdefault("started", []).append({
        "id": session_id,
        "name": name,
        "model": model,
        "autocompact": autocompact,
        "permission_mode": permission_mode,
        "cwd": cwd_now,
        "prompt": prompt,
        "intent_at_start": intent_at_start,
    })
    plan_map = data.get("plans_by_name", {})
    plan = plan_map.get(name, data.get("default_plan", [{"state": "done", "alive": True}]))
    data.setdefault("sessions", {})[session_id] = {
        "id": session_id,
        "name": name,
        "cwd": cwd_now,
        "plan": plan,
        "poll_index": 0,
        "stopped": False,
    }
    signal_num = data.get("signal_on_bg")
    if signal_num:
        data["signal_on_bg"] = None
    save()
    if signal_num:
        os.kill(os.getppid(), int(signal_num))
    print(f"Started background session {name}")
    print(f"claude attach {session_id}")
    sys.exit(0)

if args[:3] == ["agents", "--json", "--all"]:
    fail_remaining = int(data.get("fail_agents", 0))
    fail_after_start = bool(data.get("fail_agents_after_start", False))
    should_fail = fail_remaining > 0 and (not fail_after_start or bool(data.get("started")))
    if should_fail:
        data["fail_agents"] = fail_remaining - 1
        data["agents_calls"] = int(data.get("agents_calls", 0)) + 1
        save()
        print("simulated claude agents error", file=sys.stderr)
        sys.exit(5)

    data["agents_calls"] = int(data.get("agents_calls", 0)) + 1
    output = []
    for extra in data.get("other_sessions", []):
        entry = dict(extra)
        if entry.get("pid") == "LIVE":
            entry["pid"] = os.getppid()
        output.append(entry)

    gh_modified = False
    gh_data = None
    for session_id, session in data.get("sessions", {}).items():
        if session.get("stopped"):
            continue
        plan = session.get("plan") or []
        poll_idx = int(session.get("poll_index", 0))
        step = plan[min(poll_idx, len(plan) - 1)] if plan else {"state": "done", "alive": True}
        wait_file = step.get("wait_for_file")
        if wait_file and not Path(wait_file).exists():
            pass
        else:
            session["poll_index"] = poll_idx + 1

        gh_action = step.get("gh_action")
        if gh_action and not step.get("_applied"):
            if gh_data is None:
                gh_data = json.loads(gh_state_file.read_text(encoding="utf-8"))
            target_repo = gh_action["repo"]
            target_issue = gh_action["issue"]
            for issue in gh_data.get("issues", {}).get(target_repo, []):
                if issue.get("number") == target_issue:
                    if "close" in gh_action and gh_action["close"]:
                        issue["state"] = "closed"
                    if "add_label" in gh_action:
                        existing = {entry["name"] for entry in issue.get("labels", [])}
                        if gh_action["add_label"] not in existing:
                            issue.setdefault("labels", []).append({"name": gh_action["add_label"]})
            gh_modified = True
            if poll_idx < len(plan):
                plan[poll_idx]["_applied"] = True

        if step.get("missing"):
            continue

        item = {
            "id": session_id,
            "name": session["name"],
            "kind": session.get("kind", "background"),
            "state": step.get("state", "working"),
        }
        if "cwd" in session:
            item["cwd"] = session["cwd"]
        if step.get("alive", True):
            item["pid"] = os.getppid()
            item["status"] = "running"
        elif "dead_pid" in step:
            item["pid"] = int(step["dead_pid"])
            item["status"] = "exited"
        output.append(item)

    if gh_modified and gh_data is not None:
        gh_state_file.write_text(json.dumps(gh_data, ensure_ascii=False, indent=2), encoding="utf-8")
    save()
    print(json.dumps(output, ensure_ascii=False))
    sys.exit(0)

if len(args) == 2 and args[0] == "stop":
    session_id = args[1]
    data.setdefault("stopped", []).append(session_id)
    if session_id in data.get("sessions", {}):
        data["sessions"][session_id]["stopped"] = True
    save()
    sys.exit(0)

sys.exit(9)
"""


FAKE_CURL_CODE = """#!/usr/bin/env python3
import json
import sys
from pathlib import Path

root = Path(__file__).resolve().parent
log_file = root / "telegram_log.json"
entries = json.loads(log_file.read_text(encoding="utf-8")) if log_file.exists() else []
text_value = ""
chat_id = ""
for idx, token in enumerate(sys.argv[1:]):
    if token.startswith("text="):
        text_value = token[len("text="):]
    elif token.startswith("chat_id="):
        chat_id = token[len("chat_id="):]
entries.append({"chat_id": chat_id, "text": text_value})
log_file.write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")
print('{"ok":true}')
"""


def write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def riv_issue(
    number: int,
    ticket: str | None = None,
    *,
    labels: list[str] | None = None,
    state: str = "open",
    author_association: str | None = "OWNER",
) -> dict:
    key = ticket or f"RIV-{number:03d}"
    payload = {
        "number": number,
        "title": f"{key} TEST: Sample ticket {number}",
        "state": state,
        "type": None,
        "labels": [{"name": name} for name in (labels or [])],
        "body": "zh: 測試\nmodule: runner\nversion: -",
    }
    if author_association is not None:
        payload["author_association"] = author_association
    return payload


def erp_issue(
    number: int,
    ticket: str | None = None,
    *,
    labels: list[str] | None = None,
    body: str = "",
    issue_type: str = "Feature",
    state: str = "open",
    author_association: str | None = "OWNER",
) -> dict:
    key = ticket or f"ERP-{number}"
    payload = {
        "number": number,
        "title": f"{key} [FE] Sample issue {number}",
        "state": state,
        "type": {"name": issue_type},
        "labels": [{"name": name} for name in (labels or [])],
        "body": body,
    }
    if author_association is not None:
        payload["author_association"] = author_association
    return payload


class TicketRunnerTestBase(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        self.home_dir = self.root / "home"
        self.home_dir.mkdir()
        self.state_dir = self.root / "state"
        self.repo_dir = self.root / "repos/rivendell"
        self.repo_dir.mkdir(parents=True)
        self.erp_dir = self.root / "repos/chimes-erp"
        self.erp_dir.mkdir(parents=True)

        self.fake_gh = self.bin_dir / "gh"
        self.fake_claude = self.bin_dir / "claude"
        self.fake_curl = self.bin_dir / "curl"
        write_executable(self.fake_gh, FAKE_GH_CODE)
        write_executable(self.fake_claude, FAKE_CLAUDE_CODE)
        write_executable(self.fake_curl, FAKE_CURL_CODE)

        self.telegram_token = "FAKE_SECRET_BOT_TOKEN_987654321"
        tg_env = self.home_dir / ".config/claude-telegram/env"
        tg_env.parent.mkdir(parents=True, exist_ok=True)
        tg_env.write_text(
            f"TELEGRAM_BOT_TOKEN={self.telegram_token}\nTELEGRAM_CHAT_ID=555000\n",
            encoding="utf-8",
        )

        self.config_file = self.root / "ticket-runner.json"
        self.write_config()
        self.write_gh_state(issues={RIV: [], ERP: []}, labels={RIV: ["status:review"], ERP: []})
        self.write_claude_state()

    def write_config(
        self,
        *,
        riv_enabled: bool = True,
        erp_enabled: bool = False,
        max_minutes: float = 180,
        blocked_minutes: float = 10,
    ) -> None:
        config = {
            RIV: {
                "path": str(self.repo_dir),
                "enabled": riv_enabled,
                "model": "opus",
                "autocompact": "200k",
                "max_minutes": max_minutes,
                "blocked_minutes": blocked_minutes,
                "review_label": "status:review",
            },
            ERP: {
                "path": str(self.erp_dir),
                "enabled": erp_enabled,
                "model": "opus",
                "autocompact": "200k",
                "max_minutes": max_minutes,
                "blocked_minutes": blocked_minutes,
                "review_label": "狀態：等驗收",
            },
        }
        self.config_file.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")

    def write_gh_state(self, **kwargs) -> None:
        payload = {
            "issues": kwargs.get("issues", {RIV: []}),
            "labels": kwargs.get("labels", {RIV: ["status:review"]}),
            "fail_reads": kwargs.get("fail_reads", 0),
            "calls": [],
            "created_labels": [],
            "added_labels": [],
            "comments": [],
        }
        (self.bin_dir / "gh_state.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def read_gh_state(self) -> dict:
        return json.loads((self.bin_dir / "gh_state.json").read_text(encoding="utf-8"))

    def write_claude_state(self, **kwargs) -> None:
        payload = {
            "next_seq": 1,
            "started": [],
            "stopped": [],
            "sessions": kwargs.get("sessions", {}),
            "plans_by_name": kwargs.get("plans_by_name", {}),
            "default_plan": kwargs.get("default_plan", [{"state": "done", "alive": True}]),
            "other_sessions": kwargs.get(
                "other_sessions",
                [
                    {
                        "id": "deadbeef",
                        "name": "other unrelated session",
                        "kind": "background",
                        "state": "working",
                        "pid": "LIVE",
                        "status": "running",
                    }
                ],
            ),
            "fail_agents": kwargs.get("fail_agents", 0),
            "fail_agents_after_start": kwargs.get("fail_agents_after_start", False),
            "signal_on_bg": kwargs.get("signal_on_bg"),
            "agents_calls": 0,
        }
        (self.bin_dir / "claude_state.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def read_claude_state(self) -> dict:
        return json.loads((self.bin_dir / "claude_state.json").read_text(encoding="utf-8"))

    def write_runner_state(self, payload: dict) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        (self.state_dir / "state.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def read_telegram_log(self) -> list[dict]:
        log_file = self.bin_dir / "telegram_log.json"
        if not log_file.exists():
            return []
        return json.loads(log_file.read_text(encoding="utf-8"))

    def read_history(self) -> list[dict]:
        history_file = self.state_dir / "history.jsonl"
        if not history_file.exists():
            return []
        return [
            json.loads(line)
            for line in history_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def read_runner_state(self) -> dict:
        return json.loads((self.state_dir / "state.json").read_text(encoding="utf-8"))

    def runner_env(self, *, use_default_config: bool = False, poll: str = "0.005") -> dict[str, str]:
        env = os.environ.copy()
        env["HOME"] = str(self.home_dir)
        env["PATH"] = f"{self.bin_dir}:{env.get('PATH', '')}"
        env["SK_GH_BIN"] = str(self.fake_gh)
        env["SK_CLAUDE_BIN"] = str(self.fake_claude)
        env["SK_RUNNER_STATE"] = str(self.state_dir)
        env["SK_RUNNER_POLL"] = poll
        if use_default_config:
            env.pop("SK_RUNNER_CONFIG", None)
        else:
            env["SK_RUNNER_CONFIG"] = str(self.config_file)
        return env

    def run_cli(
        self,
        *args: str,
        use_default_config: bool = False,
        poll: str = "0.005",
        timeout: float = 15.0,
    ) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            env=self.runner_env(use_default_config=use_default_config, poll=poll),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    def assert_no_token_leaked(self, proc: subprocess.CompletedProcess) -> None:
        self.assertNotIn(self.telegram_token, proc.stdout)
        self.assertNotIn(self.telegram_token, proc.stderr)
        for filename in ("state.json", "history.jsonl"):
            path = self.state_dir / filename
            if path.exists():
                self.assertNotIn(self.telegram_token, path.read_text(encoding="utf-8"))
        for comment in self.read_gh_state().get("comments", []):
            self.assertNotIn(self.telegram_token, comment["body"])

    def _cleanup_proc(self, proc: subprocess.Popen) -> None:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)
