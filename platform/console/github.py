"""Read the open issues and the latest release of one repository with the gh program."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import subprocess
from typing import Any

from .sources import OK, extract_module, extract_zh, make_err, mask
from .stations import label_key

# "RIV-064 CONSOLE-ORG: text" or "ERP-3930 [FE] text"; the part between the ID and the text is optional.
TICKET_TITLE_RE = re.compile(r"^([A-Z][A-Z0-9]*-\d+)[\s:：]+(?:([A-Z0-9-]+):\s*|\[([^\]]+)\]\s*)?(.+)$", re.DOTALL)
DAILY_FOCUS_TITLE = "每日重點"
GH_TIMEOUT_S = 15
PAGE_SIZE = 100
PAGES_AT_A_TIME = 5
LIST_CHANGED_ERR = "讀取 issues 期間清單有變動，可能有遺漏"


def _run_gh(args: list[str], label: str) -> tuple[subprocess.CompletedProcess[str] | None, dict[str, Any]]:
    gh_bin = os.environ.get("SK_GH_BIN", "gh")
    try:
        return subprocess.run(
            [gh_bin, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=GH_TIMEOUT_S,
            check=False,
        ), dict(OK)
    except FileNotFoundError:
        return None, make_err("找不到 gh 執行檔")
    except subprocess.TimeoutExpired:
        return None, make_err(f"gh 讀取 {label} 逾時")
    except OSError:
        return None, make_err("無法執行 gh")


def _read_issue_page(repo: str, page: int) -> tuple[list[dict[str, Any]] | None, dict[str, Any]]:
    query = f"state=open&per_page={PAGE_SIZE}&sort=created&direction=asc&page={page}"
    proc, status = _run_gh(["api", f"repos/{repo}/issues?{query}"], "issues")
    if proc is None:
        return None, status
    if proc.returncode != 0:
        return None, make_err(f"gh 讀取 issues 失敗（exit {proc.returncode}）")
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None, make_err("gh 回傳不是有效的 JSON")
    if not isinstance(payload, list):
        return None, make_err("gh 回傳的 issues 格式錯誤")
    if not all(isinstance(item, dict) and isinstance(item.get("number"), int) for item in payload):
        return None, make_err("gh 回傳的 issue 項目格式錯誤")
    return payload, status


def _read_issue_pages_once(repo: str) -> tuple[list[dict[str, Any]] | None, dict[str, Any], bool, bool]:
    """Read page 1, then the other pages five at a time.

    One page that fails makes the whole read fail: a part of the list must not look like all of it.
    """
    first, status = _read_issue_page(repo, 1)
    if first is None:
        return None, status, False, False
    multi_page = len(first) >= PAGE_SIZE
    items, last, page = list(first), not multi_page, 2
    with ThreadPoolExecutor(max_workers=PAGES_AT_A_TIME) as pool:
        while not last:
            batch = list(pool.map(lambda number: _read_issue_page(repo, number), range(page, page + PAGES_AT_A_TIME)))
            for entries, page_status in batch:
                if entries is None:
                    return None, page_status, multi_page, False
                items.extend(entries)
                last = last or len(entries) < PAGE_SIZE
            page += PAGES_AT_A_TIME
    unique: dict[Any, dict[str, Any]] = {}
    has_dup = False
    for item in items:
        number = item.get("number")
        if number in unique:
            has_dup = True
        unique[number] = item
    return list(unique.values()), status, multi_page, has_dup


def _read_open_issues_count(repo: str) -> tuple[int | None, dict[str, Any]]:
    proc, status = _run_gh(["api", f"repos/{repo}"], "repo")
    if proc is None:
        return None, status
    if proc.returncode != 0:
        return None, make_err(f"gh 讀取 repo 資訊失敗（exit {proc.returncode}）")
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None, make_err("gh 回傳的 repo 資訊不是有效的 JSON")
    if not isinstance(payload, dict):
        return None, make_err("gh 回傳的 repo 資訊格式錯誤")
    count = payload.get("open_issues_count")
    if not isinstance(count, int) or isinstance(count, bool) or count < 0:
        return None, make_err("gh 回傳的 repo 資訊缺少 open_issues_count")
    return count, dict(OK)


def _read_issue_pages(repo: str) -> tuple[list[dict[str, Any]] | None, dict[str, Any]]:
    items, status, multi_page, first_dup = _read_issue_pages_once(repo)
    if items is None:
        return None, status
    if not multi_page:
        expected_count, count_status = _read_open_issues_count(repo)
        if expected_count is None:
            return items, count_status
        if len(items) >= expected_count:
            if first_dup:
                return items, make_err(LIST_CHANGED_ERR)
            return items, status
    retry_items, retry_status, _, second_dup = _read_issue_pages_once(repo)
    if retry_items is None:
        return items, retry_status
    first_numbers = {item.get("number") for item in items}
    second_numbers = {item.get("number") for item in retry_items}
    if first_numbers == second_numbers and not first_dup and not second_dup:
        return retry_items, dict(OK)
    merged = {item.get("number"): item for item in items}
    merged.update({item.get("number"): item for item in retry_items})
    return list(merged.values()), make_err(LIST_CHANGED_ERR)


def _extract_sub_issues(item: dict[str, Any]) -> tuple[int, int]:
    summary = item.get("sub_issues_summary")
    if not isinstance(summary, dict):
        return 0, 0
    raw_total = summary.get("total")
    raw_done = summary.get("completed")
    total = raw_total if isinstance(raw_total, int) and not isinstance(raw_total, bool) and raw_total > 0 else 0
    done = raw_done if isinstance(raw_done, int) and not isinstance(raw_done, bool) and raw_done >= 0 else 0
    return total, done


def load_issues(repo: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if not repo:
        return [], make_err("沒有設定 repo，無法讀取 issues")
    items, status = _read_issue_pages(repo)
    if items is None:
        return [], status

    tickets: list[dict[str, Any]] = []
    for item in items:
        if "pull_request" in item or str(item.get("state") or "open").lower() != "open":
            continue
        title_raw = item.get("title")
        title_text = title_raw.strip() if isinstance(title_raw, str) else ""
        masked_title = str(mask(title_text))
        # An issue with no ticket ID stays in the list as "#12". A dropped issue would look like no work.
        matched = TICKET_TITLE_RE.fullmatch(masked_title)
        raw_labels = sorted({
            lbl["name"].strip() if isinstance(lbl, dict) else lbl.strip()
            for lbl in (item["labels"] if isinstance(item.get("labels"), list) else [])
            if (isinstance(lbl, dict) and isinstance(lbl.get("name"), str) and lbl["name"].strip())
            or (isinstance(lbl, str) and lbl.strip())
        })
        labels = sorted({str(mask(label)) for label in raw_labels})
        sub_total, sub_done = _extract_sub_issues(item)
        raw_slug = (matched.group(2) or matched.group(3) or "") if matched else ""
        raw_title = matched.group(4).strip() if matched else masked_title
        raw_url = str(item.get("html_url") or item.get("url") or "")
        tickets.append({
            "id": str(mask(matched.group(1).upper())) if matched else f"#{item.get('number')}",
            "slug": str(mask(raw_slug)),
            "number": item.get("number"),
            "title": str(mask(raw_title)),
            "zh": str(mask(extract_zh(item.get("body")))),
            "module": str(mask(extract_module(labels, item.get("body")))),
            "labels": labels,
            "label_keys": [label_key(label) for label in raw_labels],
            "url": str(mask(raw_url)),
            "sub_issues_total": sub_total,
            "sub_issues_done": sub_done,
            "is_daily_focus": masked_title == DAILY_FOCUS_TITLE,
        })
    return tickets, status


def _is_release_not_found(stdout: str, stderr: str) -> bool:
    if "404" in (stderr or ""):
        return True
    try:
        data = json.loads(stdout)
    except (json.JSONDecodeError, TypeError):
        return False
    return isinstance(data, dict) and (
        str(data.get("status", "")) == "404" or str(data.get("message", "")).strip().lower() == "not found"
    )


def load_latest_release(repo: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    if not repo:
        return None, make_err("沒有設定 repo，無法讀取 release")
    proc, status = _run_gh(["api", f"repos/{repo}/releases/latest"], "release")
    if proc is None:
        return None, status
    if proc.returncode != 0:
        if _is_release_not_found(proc.stdout, proc.stderr):
            return None, dict(OK)
        return None, make_err(f"gh 讀取 release 失敗（exit {proc.returncode}）")
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None, make_err("gh 回傳的 release 不是有效的 JSON")
    if not isinstance(payload, dict):
        return None, make_err("gh 回傳的 release 格式錯誤")
    if "tag_name" not in payload and _is_release_not_found(proc.stdout, ""):
        return None, dict(OK)
    tag = payload.get("tag_name")
    if not isinstance(tag, str) or not tag.strip():
        return None, make_err("gh 回傳的 release 缺少 tag_name")
    published_raw = payload.get("published_at")
    published_at = published_raw.strip() if isinstance(published_raw, str) and published_raw.strip() else None
    url = str(payload.get("html_url") or payload.get("url") or "").strip()
    return {
        "tag": str(mask(tag.strip())),
        "published_at": published_at,
        "url": str(mask(url)),
    }, dict(OK)
