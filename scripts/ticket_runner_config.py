"""Configuration, queue selection, ready-check, and prompt helpers for `sk runner`."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from ticket_gate_io import gate_labels
from ticket_runner_io import (
    DEFAULT_CONFIG,
    DEFAULT_POLL_SECONDS,
    DEFAULT_PROMPT,
    DEFAULT_STATE_DIR,
    FEATURE_LABEL,
    FIX_LABEL,
    HOLD_LABEL,
    READY_CHECK_PROFILES,
    READY_CHECK_SCRIPT,
    TICKET_ID_RE,
    TRUSTED_AUTHOR_ASSOCIATIONS,
    ReadFailure,
    RunnerConfigError,
)


def state_dir_path() -> Path:
    override = os.environ.get("SK_RUNNER_STATE", "").strip()
    if override:
        return Path(override).expanduser()
    return DEFAULT_STATE_DIR


def poll_interval_seconds() -> float:
    raw = os.environ.get("SK_RUNNER_POLL", "").strip()
    if not raw:
        return DEFAULT_POLL_SECONDS
    try:
        seconds = float(raw)
    except ValueError as exc:
        raise RunnerConfigError(
            f"SK_RUNNER_POLL 必須為數字：{raw} / SK_RUNNER_POLL must be a number: {raw}"
        ) from exc
    if seconds < 0:
        raise RunnerConfigError(
            f"SK_RUNNER_POLL 不可小於 0：{raw} / SK_RUNNER_POLL must be >= 0: {raw}"
        )
    return seconds


def config_path() -> Path:
    override = os.environ.get("SK_RUNNER_CONFIG", "").strip()
    if override:
        return Path(override).expanduser()
    return DEFAULT_CONFIG


def prompt_path() -> Path:
    override = os.environ.get("SK_RUNNER_PROMPT", "").strip()
    if override:
        return Path(override).expanduser()
    return DEFAULT_PROMPT


def load_ready_check_labels() -> dict[str, str]:
    if not READY_CHECK_PROFILES.is_file():
        return {}
    try:
        raw = json.loads(READY_CHECK_PROFILES.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    labels: dict[str, str] = {}
    for repo_name, profile in raw.items():
        if isinstance(profile, dict) and isinstance(profile.get("waiting_label"), str):
            labels[repo_name.lower()] = profile["waiting_label"]
    return labels


def load_runner_config() -> dict[str, dict[str, Any]]:
    target = config_path()
    if not target.is_file():
        raise RunnerConfigError(
            f"找不到排程設定檔 {target} / Runner config not found: {target}"
        )
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RunnerConfigError(
            f"無法讀取排程設定檔 {target}：{exc} / Cannot read runner config {target}: {exc}"
        ) from exc
    if not isinstance(raw, dict):
        raise RunnerConfigError(
            f"排程設定檔格式錯誤：{target} / Invalid runner config format: {target}"
        )
    ready_labels = load_ready_check_labels()
    profiles: dict[str, dict[str, Any]] = {}
    for repo_name, entry in raw.items():
        if not isinstance(entry, dict):
            raise RunnerConfigError(
                f"倉庫設定格式錯誤：{repo_name} / Invalid profile for {repo_name}"
            )
        raw_path = entry.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise RunnerConfigError(
                f"{repo_name} 缺少 path 設定 / Missing path for {repo_name}"
            )
        review_label = entry.get("review_label") or ready_labels.get(repo_name.lower())
        if not isinstance(review_label, str) or not review_label.strip():
            raise RunnerConfigError(
                f"{repo_name} 缺少 review_label 設定 / Missing review_label for {repo_name}"
            )
        profiles[repo_name] = {
            "path": Path(raw_path).expanduser(),
            "enabled": bool(entry.get("enabled", False)),
            "model": str(entry.get("model") or "opus"),
            "autocompact": str(entry.get("autocompact") or "200k"),
            "max_minutes": float(entry.get("max_minutes", 180)),
            "blocked_minutes": float(entry.get("blocked_minutes", 10)),
            "review_label": review_label.strip(),
        }
    return profiles


def lookup_repo_profile(
    repo_arg: str,
    profiles: dict[str, dict[str, Any]],
) -> tuple[str, dict[str, Any]] | None:
    lowered = repo_arg.strip().lower().removeprefix("github.com/").removesuffix(".git")
    for repo_name, profile in profiles.items():
        if repo_name.lower() == lowered:
            return repo_name, profile
    return None


def resolve_target_repos(
    profiles: dict[str, dict[str, Any]],
    repo_arg: str | None,
) -> list[tuple[str, dict[str, Any]]]:
    if repo_arg:
        matched = lookup_repo_profile(repo_arg, profiles)
        if matched is None:
            raise RunnerConfigError(
                f"找不到倉庫設定：{repo_arg}（請確認 data/ticket-runner.json） / "
                f"Unknown repository: {repo_arg} (check data/ticket-runner.json)"
            )
        repo_name, profile = matched
        if not profile["enabled"]:
            raise RunnerConfigError(
                f"拒絕執行：{repo_name} 目前為停用狀態（enabled=false，請先在 data/ticket-runner.json 啟用） / "
                f"Refused: {repo_name} is disabled (enabled=false in data/ticket-runner.json)"
            )
        return [(repo_name, profile)]

    enabled_repos = [
        (repo_name, profile)
        for repo_name, profile in profiles.items()
        if profile["enabled"]
    ]
    if not enabled_repos:
        raise RunnerConfigError(
            "沒有已啟用的倉庫（data/ticket-runner.json） / "
            "No enabled repositories in data/ticket-runner.json"
        )
    return enabled_repos


def issue_labels(issue: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for label in issue.get("labels") or []:
        if isinstance(label, dict) and isinstance(label.get("name"), str):
            names.append(label["name"])
        elif isinstance(label, str):
            names.append(label)
    return names


def extract_ticket_id(issue: dict[str, Any]) -> str:
    title = str(issue.get("title") or "").strip()
    match = TICKET_ID_RE.match(title)
    if match:
        return match.group(1)
    if title:
        return title.split()[0]
    return f"#{issue.get('number')}"


def runner_gate_labels(profile: dict[str, Any]) -> tuple[str, str, str | None]:
    path = Path(profile["path"]) / ".sk" / "court.json"
    try:
        try:
            path.lstat()
        except FileNotFoundError:
            return (*gate_labels({}), None)
        data = json.loads(path.read_text(encoding="utf-8"))
        gate = data.get("gate", {}) if isinstance(data, dict) else None
        if not isinstance(gate, dict):
            raise ValueError
        hold = data.get("hold_label")
        if "hold_label" in data and (not isinstance(hold, str) or not hold.strip()):
            raise RunnerConfigError(f"{path} 的 hold_label 格式錯誤")
    except (OSError, ValueError) as exc:
        raise RunnerConfigError(
            f"無法讀取審查標籤設定 {path} / Cannot read gate labels from {path}"
        ) from exc
    return (*gate_labels(gate), hold.strip() if hold else None)


def gate_allows(repo: str, ticket: str, number: int, labels: set[str],
                names: tuple[str, str, str | None]) -> bool:
    passed, returned, hold = names
    if HOLD_LABEL in labels or hold in labels:
        return False
    if returned in labels:
        reason, detail = f"已退回（{returned}）", f"returned ({returned})"
    elif passed not in labels:
        reason, detail = f"缺少通過標籤 {passed}", f"missing passed label {passed}"
    else:
        return True
    print(f"略過 {repo} {ticket} (#{number})：{reason} / "
          f"Skipping {repo} {ticket} (#{number}): {detail}", file=sys.stderr)
    return False


def select_candidates(
    repo: str,
    profile: dict[str, Any],
    issues: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    review_label = profile["review_label"]
    names = runner_gate_labels(profile)
    selected: list[dict[str, Any]] = []
    for issue in issues:
        number = issue.get("number")
        if not isinstance(number, int) or isinstance(number, bool):
            continue
        labels = set(issue_labels(issue))
        if FIX_LABEL in labels:
            kind = "fix"
        elif FEATURE_LABEL in labels:
            kind = "feature"
        else:
            continue
        if review_label in labels:
            continue
        raw_assoc = issue.get("author_association")
        if not isinstance(raw_assoc, str) or raw_assoc not in TRUSTED_AUTHOR_ASSOCIATIONS:
            ticket = extract_ticket_id(issue)
            assoc_text = raw_assoc if isinstance(raw_assoc, str) and raw_assoc else "missing"
            print(
                f"略過非受信任作者的議題 {repo} {ticket} (#{number})：author_association={assoc_text} / "
                f"Skipping untrusted author issue {repo} {ticket} (#{number}): author_association={assoc_text}",
                file=sys.stderr,
            )
            continue
        if not gate_allows(repo, extract_ticket_id(issue), number, labels, names):
            continue
        selected.append(
            {
                "repo": repo,
                "number": number,
                "ticket": extract_ticket_id(issue),
                "title": str(issue.get("title") or ""),
                "kind": kind,
                "labels": sorted(labels),
            }
        )
    return selected


def sort_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        candidates,
        key=lambda item: (0 if item["kind"] == "fix" else 1, item["number"], item["repo"]),
    )


def run_ready_check(repo: str, ticket: str, kind: str) -> dict[str, Any]:
    """Run scripts/ready_check.py as a subprocess. Cannot be skipped."""
    command = [
        sys.executable,
        str(READY_CHECK_SCRIPT),
        ticket,
        "--repo",
        repo,
        "--kind",
        kind,
        "--json",
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ReadFailure(f"ready_check failed to run: {exc}") from exc

    if result.returncode == 2:
        detail = (result.stderr or result.stdout or "").strip()
        raise ReadFailure(f"ready_check could not read GitHub: {detail}")

    report: dict[str, Any] = {}
    if result.stdout.strip():
        try:
            parsed = json.loads(result.stdout)
            if isinstance(parsed, dict):
                report = parsed
        except json.JSONDecodeError:
            report = {}

    ready = result.returncode == 0 and report.get("ready") is True
    reasons: list[str] = []
    if not ready:
        failed_entries = report.get("failed")
        if isinstance(failed_entries, list) and failed_entries:
            for entry in failed_entries:
                if isinstance(entry, dict):
                    code = entry.get("code") or "failed"
                    message = entry.get("message") or ""
                    reasons.append(f"{code}: {message}" if message else str(code))
        elif result.stderr.strip():
            reasons.append(result.stderr.strip())
        elif result.stdout.strip():
            reasons.append(result.stdout.strip())
        else:
            reasons.append(f"ready_check exited {result.returncode}")

    return {"ready": ready, "reasons": reasons, "report": report}


def render_prompt(repo: str, ticket: str, number: int, review_label: str = "") -> str:
    template_file = prompt_path()
    if not template_file.is_file():
        raise RunnerConfigError(
            f"找不到提示詞範本 {template_file} / Prompt template not found: {template_file}"
        )
    template = template_file.read_text(encoding="utf-8")
    label_text = review_label or "review label"
    return (
        template.replace("{ticket}", ticket)
        .replace("{number}", str(number))
        .replace("{repo}", repo)
        .replace("{review_label}", label_text)
    )


def classify_done_issue(issue: dict[str, Any], review_label: str) -> tuple[str, str]:
    state_text = str(issue.get("state") or "").lower()
    if state_text == "closed":
        return "finished", "issue closed"
    labels = set(issue_labels(issue))
    if review_label in labels:
        return "finished", f"has label {review_label}"
    return "unfinished", "session done; issue still open without review label"
