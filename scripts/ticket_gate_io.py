"""I/O helpers for the Gate (門下省): GitHub, ready_check, claude, and state."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import urllib.parse

READY_CHECK_SCRIPT = Path(__file__).resolve().parent / "ready_check.py"
GH_TIMEOUT_SECONDS = 60
READY_CHECK_TIMEOUT_SECONDS = 60
MODEL_TIMEOUT_SECONDS = 120
LABEL_COLORS = {
    "gate:passed": "0E8A16",
    "gate:returned": "D93F0B",
    "owner:decide": "FBCA04",
}


class GateError(Exception):
    def __init__(self, message: str, exit_code: int, *, github_read: bool = False) -> None:
        super().__init__(message)
        self.exit_code = exit_code
        self.github_read = github_read


@dataclass(frozen=True)
class CourtConfig:
    project: str
    repo: str
    model: str
    max_returns: int
    passed_label: str
    returned_label: str
    questions: list[dict[str, str]]


@dataclass(frozen=True)
class ReadyCheckResult:
    content_failed: list[dict]
    waiting_limit: bool


@dataclass(frozen=True)
class ClaudeRawOutput:
    result_text: str
    model: str
    input_tokens: int
    output_tokens: int


def _normalize_questions(questions: list, court_path: Path) -> list[dict[str, str]]:
    seen_ids: set[str] = set()
    normalized: list[dict[str, str]] = []
    err_msg = f"{court_path} 問題設定無效或重複 / Invalid or duplicate question in {court_path}"
    for question in questions:
        if not isinstance(question, dict):
            raise GateError(err_msg, 1)
        raw_id = question.get("id")
        raw_text = question.get("text")
        qid = raw_id.strip() if isinstance(raw_id, str) else ""
        qtext = raw_text.strip() if isinstance(raw_text, str) else ""
        if not qid or not qtext or qid in seen_ids:
            raise GateError(err_msg, 1)
        seen_ids.add(qid)
        normalized.append({"id": qid, "text": qtext})
    return normalized


def gate_labels(gate: dict) -> tuple[str, str]:
    return (str(gate.get("passed_label") or "gate:passed"),
            str(gate.get("returned_label") or "gate:returned"))


def load_court(project_dir: Path) -> CourtConfig:
    court_path = project_dir / ".sk" / "court.json"
    if not court_path.is_file():
        raise GateError(f"找不到 {court_path}，不套用其他專案規則 / Missing {court_path}", 1)
    try:
        data = json.loads(court_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GateError(
            f"無法解析 {court_path}：{exc} / Cannot parse {court_path}: {exc}", 1
        ) from exc
    gate = data.get("gate") if isinstance(data, dict) else None
    questions = gate.get("questions") if isinstance(gate, dict) else None
    has_repo = isinstance(data, dict) and isinstance(data.get("repo"), str) and bool(data["repo"].strip())
    has_model = isinstance(gate, dict) and isinstance(gate.get("model"), str) and bool(gate["model"].strip())
    if not has_repo or not has_model or not isinstance(questions, list) or not questions:
        raise GateError(f"{court_path} 格式不完整 / Invalid gate configuration in {court_path}", 1)
    passed, returned = gate_labels(gate)
    return CourtConfig(
        project=str(data.get("project") or project_dir.name),
        repo=data["repo"].strip(),
        model=gate["model"].strip(),
        max_returns=int(gate.get("max_returns", 2)),
        passed_label=passed,
        returned_label=returned,
        questions=_normalize_questions(questions, court_path),
    )


def _is_gh_read(args: list[str], payload: dict | None) -> bool:
    if payload is not None:
        return False
    for idx, token in enumerate(args):
        if token == "--method" and idx + 1 < len(args):
            return args[idx + 1].upper() == "GET"
    return True


def gh_api(args: list[str], *, payload: dict | None = None, expect_json: bool = True):
    cmd = [os.environ.get("SK_GH_BIN", "gh"), "api", *args]
    is_read = _is_gh_read(args, payload)
    run_kwargs = (
        {"input": json.dumps(payload, ensure_ascii=False)}
        if payload is not None
        else {"stdin": subprocess.DEVNULL}
    )
    try:
        proc = subprocess.run(
            cmd,
            **run_kwargs,
            text=True,
            capture_output=True,
            timeout=GH_TIMEOUT_SECONDS,
            shell=False,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        msg = f"GitHub 請求逾時（{GH_TIMEOUT_SECONDS}s） / GitHub API timed out ({GH_TIMEOUT_SECONDS}s)"
        raise GateError(msg, 2, github_read=is_read) from exc
    except OSError as exc:
        raise GateError(f"無法執行 gh：{exc} / Cannot run gh: {exc}", 2, github_read=is_read) from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip() or f"exit {proc.returncode}"
        raise GateError(
            f"GitHub 請求失敗：{detail} / GitHub API failed: {detail}", 2, github_read=is_read
        )
    if not expect_json or not proc.stdout.strip():
        return None
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise GateError(
            f"GitHub 回傳非 JSON / Invalid JSON from GitHub: {exc}", 2, github_read=is_read
        ) from exc


def flatten_pages(raw: object) -> list[dict]:
    if not isinstance(raw, list):
        raise GateError("GitHub 清單格式錯誤 / Invalid list response from GitHub", 2, github_read=True)
    items: list[dict] = []
    for entry in raw:
        page = entry if isinstance(entry, list) else [entry]
        for item in page:
            if not isinstance(item, dict):
                raise GateError("GitHub 項目格式錯誤 / Invalid item in GitHub list", 2, github_read=True)
            items.append(item)
    return items


def fetch_open_issues(repo: str) -> list[dict]:
    raw = gh_api([f"repos/{repo}/issues?state=open&per_page=100", "--paginate", "--slurp"])
    issues = [
        item
        for item in flatten_pages(raw)
        if "pull_request" not in item and (item.get("state") or "open").lower() == "open"
    ]
    return sorted(issues, key=lambda issue: int(issue.get("number", 0)))


def fetch_issue_comments(repo: str, number: int) -> list[dict]:
    raw = gh_api([f"repos/{repo}/issues/{number}/comments?per_page=100", "--paginate", "--slurp"])
    return flatten_pages(raw)


def _ensure_labels_exist(repo: str, add_labels: list[str]) -> None:
    raw = gh_api([f"repos/{repo}/labels?per_page=100", "--paginate", "--slurp"])
    existing = {str(item.get("name") or "").lower() for item in flatten_pages(raw)}
    for label in add_labels:
        if label.lower() not in existing:
            color = LABEL_COLORS.get(label, "1D76DB")
            gh_api(
                ["--method", "POST", f"repos/{repo}/labels", "--input", "-"],
                payload={"name": label, "color": color},
            )
            existing.add(label.lower())


def _delete_issue_label(repo: str, number: int, label: str) -> None:
    encoded = urllib.parse.quote(label, safe="")
    gh_api(
        ["--method", "DELETE", f"repos/{repo}/issues/{number}/labels/{encoded}"],
        expect_json=False,
    )


def apply_gate_write(
    repo: str,
    number: int,
    current_labels: list[str],
    add_labels: list[str],
    remove_labels: list[str],
    comment_body: str,
) -> None:
    _ensure_labels_exist(repo, add_labels)
    newly_added = [label for label in add_labels if label not in current_labels]
    gh_api(
        ["--method", "POST", f"repos/{repo}/issues/{number}/labels", "--input", "-"],
        payload={"labels": add_labels},
    )
    try:
        gh_api(
            ["--method", "POST", f"repos/{repo}/issues/{number}/comments", "--input", "-"],
            payload={"body": comment_body},
        )
    except GateError:
        for label in newly_added:
            try:
                _delete_issue_label(repo, number, label)
            except GateError:
                pass
        raise
    for label in remove_labels:
        if label in current_labels and label not in add_labels:
            _delete_issue_label(repo, number, label)


def run_ready_check(ticket_id: str, repo: str, kind: str) -> ReadyCheckResult:
    cmd = [
        sys.executable, str(READY_CHECK_SCRIPT), ticket_id,
        "--repo", repo, "--kind", kind, "--json",
    ]
    try:
        proc = subprocess.run(
            cmd, stdin=subprocess.DEVNULL, text=True, capture_output=True,
            timeout=READY_CHECK_TIMEOUT_SECONDS, shell=False, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        msg = (
            f"ready_check 執行逾時（{READY_CHECK_TIMEOUT_SECONDS}s） / "
            f"ready_check timed out ({READY_CHECK_TIMEOUT_SECONDS}s)"
        )
        raise GateError(msg, 2, github_read=True) from exc
    except OSError as exc:
        raise GateError(f"無法執行 ready_check.py：{exc} / Cannot run ready_check.py: {exc}", 1) from exc
    if proc.returncode == 2:
        detail = (proc.stderr or proc.stdout).strip()
        raise GateError(
            f"ready_check 無法讀取 GitHub / ready_check GitHub error: {detail}", 2, github_read=True
        )
    try:
        report = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise GateError(f"ready_check 回傳非 JSON / Invalid JSON from ready_check: {exc}", 1) from exc
    failed = report.get("failed") or []
    content_failed = [item for item in failed if item.get("code") != "waiting-limit"]
    waiting_limit = any(item.get("code") == "waiting-limit" for item in failed)
    return ReadyCheckResult(content_failed=content_failed, waiting_limit=waiting_limit)


def decode_claude_envelope(stdout: str, fallback_model: str) -> ClaudeRawOutput:
    try:
        parsed = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise GateError(f"模型外層輸出非 JSON / Invalid outer JSON: {exc}", 3) from exc
    envelope = parsed if isinstance(parsed, dict) else None
    event_model: str | None = None
    if isinstance(parsed, list) and parsed:
        for event in parsed:
            message = event.get("message") if isinstance(event, dict) else None
            cand = message.get("model") if isinstance(message, dict) else None
            if isinstance(cand, str) and cand.strip():
                event_model = cand.strip()
        last = parsed[-1]
        if isinstance(last, dict) and last.get("type") == "result":
            envelope = last
        else:
            envelope = next(
                (ev for ev in reversed(parsed) if isinstance(ev, dict) and ev.get("type") == "result"),
                None,
            )
    if (
        not isinstance(envelope, dict)
        or envelope.get("is_error")
        or not isinstance(envelope.get("result"), str)
    ):
        raise GateError("模型回應缺少有效 result / Model output missing valid result", 3)
    usage = envelope.get("usage") if isinstance(envelope.get("usage"), dict) else {}
    in_tok = (
        int(usage.get("input_tokens") or 0)
        + int(usage.get("cache_creation_input_tokens") or 0)
        + int(usage.get("cache_read_input_tokens") or 0)
    )
    out_tok = int(usage.get("output_tokens") or 0)
    raw_model = envelope.get("model")
    model_usage = envelope.get("modelUsage")
    if isinstance(raw_model, str) and raw_model.strip():
        model_id = raw_model.strip()
    elif isinstance(model_usage, dict) and model_usage:
        model_id = str(next(iter(model_usage)))
    else:
        model_id = event_model or fallback_model
    return ClaudeRawOutput(
        result_text=envelope["result"],
        model=model_id,
        input_tokens=in_tok,
        output_tokens=out_tok,
    )


def run_claude_once(model: str, system_prompt: str, user_prompt: str) -> ClaudeRawOutput:
    cmd = [
        os.environ.get("SK_CLAUDE_BIN", "claude"),
        "-p", "--model", model,
        "--output-format", "json",
        "--system-prompt", system_prompt,
        "--tools", "",
        "--strict-mcp-config",
        "--setting-sources", "",
    ]
    with tempfile.TemporaryDirectory(prefix="sk-gate-") as empty_dir:
        try:
            proc = subprocess.run(
                cmd,
                input=user_prompt,
                text=True,
                capture_output=True,
                cwd=empty_dir,
                timeout=MODEL_TIMEOUT_SECONDS,
                shell=False,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise GateError(f"模型呼叫失敗：{exc} / Model call failed: {exc}", 3) from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip() or proc.returncode
        raise GateError(f"模型退出異常 / Model error: {detail}", 3)
    return decode_claude_envelope(proc.stdout, model)


def state_path(project: str) -> Path:
    override = os.environ.get("SK_GATE_STATE", "").strip()
    if override:
        target = Path(override).expanduser()
        return target if target.suffix == ".jsonl" else target / f"{project}.jsonl"
    return Path.home() / ".local" / "state" / "sk" / "gate" / f"{project}.jsonl"


def read_state(project: str) -> list[dict]:
    path = state_path(project)
    if not path.is_file():
        return []
    records: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            records.append(parsed)
    return records


def append_state(project: str, record: dict) -> None:
    target = state_path(project)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def body_sha256(issue: dict) -> str:
    return hashlib.sha256((issue.get("body") or "").encode("utf-8")).hexdigest()


def latest_body_hash(ticket_id: str, state_records: list[dict]) -> str | None:
    for record in reversed(state_records):
        if record.get("ticket") == ticket_id:
            digest = record.get("body_sha256")
            if isinstance(digest, str) and digest:
                return digest
    return None


def has_body_changed(issue: dict, ticket_id: str, state_records: list[dict]) -> bool:
    recorded = latest_body_hash(ticket_id, state_records)
    if recorded is None:
        return False
    return body_sha256(issue) != recorded
