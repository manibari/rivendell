"""Shared fixtures for development console org tests."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from console import build_org  # noqa: E402

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
CARD_KEYS = {
    "id", "number", "title", "zh", "url", "station", "team", "person",
    "state", "minutes", "session_id", "started_by", "model", "round", "waits_for_owner",
}
DEFAULT_COURT = {
    "version": 1,
    "project": "rivendell",
    "repo": "manibari/rivendell",
    "teams": [
        {
            "id": "team-1",
            "name": "第一組",
            "dev": {"id": "codex-1", "name": "Codex 1", "executor": "codex"},
            "qa": {"id": "claude-1", "name": "Claude 1", "executor": "claude"},
        },
        {
            "id": "team-2",
            "name": "第二組",
            "dev": {"id": "gemini-1", "name": "Gemini 1", "executor": "gemini"},
            "qa": {"id": "codex-2", "name": "Codex 2", "executor": "codex"},
        },
    ],
    "censors": [
        {"id": "gemini-2", "name": "Gemini 2", "executor": "gemini"},
        {"id": "claude-2", "name": "Claude 2", "executor": "claude"},
    ],
    "gate": {"passed_label": "gate:passed", "returned_label": "gate:returned"},
}

FAKE_GH = """#!/usr/bin/env python3
import json
import os
import re
import sys
from pathlib import Path

log_path = os.environ.get("FAKE_GH_LOG")
if log_path:
    with open(log_path, "a", encoding="utf-8") as handle:
        handle.write(" ".join(sys.argv[1:]) + "\\n")

if os.environ.get("FAKE_GH_FAIL"):
    print(os.environ.get("FAKE_GH_STDERR", "secret token=ghp_12345678901234567890"), file=sys.stderr)
    sys.exit(int(os.environ["FAKE_GH_FAIL"]))

repo = os.environ["FAKE_GH_REPO"]
ISSUES = re.fullmatch(
    re.escape(f"api repos/{repo}/issues?state=open&per_page=100&sort=created&direction=asc&page=") + "([0-9]+)",
    " ".join(sys.argv[1:]),
)
repo_args = ["api", f"repos/{repo}"]
release_args = ["api", f"repos/{repo}/releases/latest"]
if ISSUES:
    data = json.loads(Path(os.environ["FAKE_GH_DATA"]).read_text(encoding="utf-8"))
    if isinstance(data, list):
        flat = [item for entry in data for item in (entry if isinstance(entry, list) else [entry])]
        page = int(ISSUES.group(1))
        data = flat[(page - 1) * 100:page * 100]
    print(json.dumps(data))
    sys.exit(0)
if sys.argv[1:] == repo_args:
    override = os.environ.get("FAKE_GH_OPEN_COUNT")
    if override is not None:
        count = int(override)
    else:
        data = json.loads(Path(os.environ["FAKE_GH_DATA"]).read_text(encoding="utf-8"))
        flat = [item for entry in data for item in (entry if isinstance(entry, list) else [entry])] if isinstance(data, list) else []
        count = len(flat)
    print(json.dumps({"open_issues_count": count}))
    sys.exit(0)
if sys.argv[1:] == release_args:
    if os.environ.get("FAKE_GH_RELEASE_FAIL"):
        print(os.environ.get("FAKE_GH_RELEASE_STDERR", "secret token=ghp_12345678901234567890"), file=sys.stderr)
        sys.exit(int(os.environ["FAKE_GH_RELEASE_FAIL"]))
    rel_path = os.environ.get("FAKE_GH_RELEASE")
    if rel_path and Path(rel_path).exists():
        print(Path(rel_path).read_text(encoding="utf-8"))
        sys.exit(0)
    print("gh: Not Found (HTTP 404)", file=sys.stderr)
    sys.exit(1)
print(f"unexpected args: {sys.argv[1:]}", file=sys.stderr)
sys.exit(2)
"""


def make_issue(
    number: int,
    ticket_id: str,
    slug: str,
    title: str,
    *,
    zh: str = "",
    module: str | None = None,
    labels: list[str] | None = None,
    body_extra: str = "",
    sub_issues_summary: dict | None = None,
    raw_title: str | None = None,
) -> dict:
    if zh or module is not None:
        mod = module if module is not None else "console"
        body = f"zh: {zh}\nmodule: {mod}\nversion: -\n\n{body_extra}"
    else:
        body = body_extra
    payload: dict = {
        "number": number,
        "title": raw_title if raw_title is not None else f"{ticket_id} {slug}: {title}",
        "body": body,
        "state": "open",
        "html_url": f"https://github.com/manibari/rivendell/issues/{number}",
        "labels": [{"name": label} for label in (labels or [])],
    }
    if sub_issues_summary is not None:
        payload["sub_issues_summary"] = sub_issues_summary
    return payload


def card_by_id(org: dict, ticket_id: str) -> dict:
    for card in org["cards"]:
        if card["id"] == ticket_id:
            return card
    raise AssertionError(f"card not found: {ticket_id}")


def stock_by_id(org: dict, ticket_id: str) -> dict:
    for card in org["stock"]["items"]:
        if card["id"] == ticket_id:
            return card
    raise AssertionError(f"stock item not found: {ticket_id}")


def team_by_id(org: dict, team_id: str) -> dict:
    for team in org["teams"]:
        if team["id"] == team_id:
            return team
    raise AssertionError(f"team not found: {team_id}")


class OrgFixtureTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name).resolve()
        self.project = self.home / "Code" / "Personal" / "rivendell"
        self.project.mkdir(parents=True)
        self.runs_dir = self.home / ".local" / "state" / "sk" / "code-runs"
        self.runs_dir.mkdir(parents=True)
        self.runner_dir = self.home / ".local" / "state" / "sk" / "runner"
        self.runner_dir.mkdir(parents=True)
        self.gh_data = self.home / "issues.json"
        self.gh_release = self.home / "release.json"
        self.gh_bin = self.home / "fake-gh"
        self.gh_bin.write_text(FAKE_GH, encoding="utf-8")
        self.gh_bin.chmod(self.gh_bin.stat().st_mode | stat.S_IXUSR)
        self.write_court(DEFAULT_COURT)
        self.write_issues([])

    def write_court(self, data: dict) -> None:
        sk_dir = self.project / ".sk"
        sk_dir.mkdir(parents=True, exist_ok=True)
        (sk_dir / "court.json").write_text(json.dumps(data), encoding="utf-8")

    def write_issues(self, issues: list[dict], *, paged: bool = True) -> None:
        self.gh_data.write_text(json.dumps([issues] if paged else issues), encoding="utf-8")

    def write_release(self, data: dict | None) -> None:
        if data is None:
            if self.gh_release.exists():
                self.gh_release.unlink()
        else:
            self.gh_release.write_text(json.dumps(data), encoding="utf-8")

    def write_run(self, folder_name: str, run_data: dict, summary_data: dict | None = None) -> None:
        folder = self.runs_dir / folder_name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "run.json").write_text(json.dumps(run_data), encoding="utf-8")
        if summary_data is not None:
            (folder / "summary.json").write_text(json.dumps(summary_data), encoding="utf-8")

    def write_events(self, folder_name: str, lines: list[str], filename: str = "events.jsonl") -> Path:
        folder = self.runs_dir / folder_name
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / filename
        target.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return target

    def add_finished_run(self, folder_name: str, ticket_id: str, executor: str, minutes_ago: int) -> None:
        run_data = {
            "pid": 99999999,
            "executor": executor,
            "worktree": str(self.project),
            "ticket": ticket_id,
            "started_at": (NOW - timedelta(minutes=minutes_ago)).isoformat(),
        }
        self.write_run(folder_name, run_data, {"ticket": ticket_id, "executor": executor, "exit": 0})

    def add_live_run(self, folder_name: str, ticket_id: str, executor: str, minutes_ago: int, **extra: object) -> None:
        run_data = {
            "pid": os.getpid(),
            "executor": executor,
            "worktree": str(self.project),
            "ticket": ticket_id,
            "started_at": (NOW - timedelta(minutes=minutes_ago)).isoformat(),
            **extra,
        }
        self.write_run(folder_name, run_data)

    def add_dead_run(self, folder_name: str, ticket_id: str, executor: str, minutes_ago: int, **extra: object) -> None:
        run_data = {
            "pid": 99999999,
            "executor": executor,
            "worktree": str(self.project),
            "ticket": ticket_id,
            "started_at": (NOW - timedelta(minutes=minutes_ago)).isoformat(),
            **extra,
        }
        self.write_run(folder_name, run_data)

    def write_runner(self, data: dict) -> None:
        (self.runner_dir / "state.json").write_text(json.dumps(data), encoding="utf-8")

    def run_build(self, extra_env: dict[str, str] | None = None) -> dict:
        env = {
            "SK_GH_BIN": str(self.gh_bin),
            "FAKE_GH_DATA": str(self.gh_data),
            "FAKE_GH_RELEASE": str(self.gh_release),
            "FAKE_GH_REPO": "manibari/rivendell",
        }
        if extra_env:
            env.update(extra_env)
        with patch.dict(os.environ, env, clear=False):
            return build_org(self.project, home=self.home, now=NOW)
