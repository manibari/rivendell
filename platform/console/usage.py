"""Read the owner's quota, weekly project totals and dispatch summaries."""
import json
import math
import re
from collections import Counter
from datetime import timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo

from .sources import OK, make_err, mask, parse_iso_timestamp

TAIPEI = ZoneInfo("Asia/Taipei")
PROVIDERS = {"claude": "Claude", "codex": "Codex"}
EMAIL = re.compile(r"[^\s，。<>@]+@[^\s，。<>@]+")


def _number(value):
    return value if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None


def _letters(index):
    text = ""
    while index:
        index, digit = divmod(index - 1, 26)
        text = chr(65 + digit) + text
    return text


def accounts(data, now):
    # Keep idle accounts in the numbering even when the quota panel hides them.
    seen = {}
    for entry in data.get("windows", []) + data["accounts"]:
        key = entry["source"], entry.get("account_id") or ""
        first = entry.get("first_seen", entry.get("first_at")) or math.inf
        seen[key] = min(first, seen.get(key, math.inf))
    names = {}
    counts = Counter()
    for source, identity in sorted(seen, key=lambda key: (seen[key], key)):
        if source in PROVIDERS:
            counts[source] += 1
            suffix = counts[source] if source == "claude" else _letters(counts[source])
            names[source, identity] = f"{PROVIDERS[source]} 帳號 {suffix}"

    rows = []
    for entry in data["accounts"]:
        source = entry["source"]
        if source not in PROVIDERS:
            continue
        advice = entry.get("advice") or {}
        quota = entry.get("quota") or {}
        blocked = advice.get("status") == "blocked"
        session = blocked and advice.get("blocked_by") == "session"
        window = quota.get("300" if session else "10080") or {}
        left = _number(window.get("remaining_percent"))
        if entry.get("error") or left is None or left > 100:
            left = None
        reset = _number(advice.get("blocked_until") or advice.get("effective_reset")
                        or window.get("resets_at"))
        reset_since_read = bool(window.get("reset_since_read"))
        if reset_since_read:
            reset = None
        end = _number(advice.get("exhaust_at"))
        if left is None or not reset or not end or end >= reset:
            end = None
        blocked = blocked and left is not None
        urgent = blocked or (end is not None and (end - now < 86400 or left <= 10))
        rows.append(dict(provider=source, name=names[source, entry.get("account_id") or ""],
                         left=left, reset=reset, end=end, blocked=blocked,
                         urgent=urgent, reset_since_read=reset_since_read,
                         rank=_number(advice.get("rank")), pace=_number(advice.get("pace_per_day"))))
    return sorted(rows, key=lambda a: (not a["blocked"], not a["urgent"], a["end"] or math.inf,
                                       a["left"] if a["left"] is not None else 101, a["name"]))


def account_summary(rows):
    if not rows:
        return "用量"
    urgent = [row for row in rows if row["urgent"]]
    if urgent:
        action = "需要處理" if any(row["blocked"] for row in urgent) else "快用完"
        return f"{len(urgent)} 個帳號{action}"
    if any(row["left"] is None for row in rows):
        return "部分帳號額度讀不到"
    if any(row["end"] is not None for row in rows):
        return "目前沒有帳號快用完"
    return "額度都夠"


def projects(result, clean):
    totals, price = result
    rows = []
    for name, values in totals.items():
        row = dict(claude=0, codex=0, gemini=0, other=0)
        for source, value in values.items():
            row[source if source in row else "other"] += value
        if sum(row.values()):
            rows.append(dict(name=clean(name) or "未分類", total=sum(row.values()), **row))
    rows.sort(key=lambda row: -row["total"])
    if len(rows) > 6:
        rest = {key: sum(row[key] for row in rows[6:]) for key in rows[0] if key != "name"}
        rows = rows[:6] + [dict(name="其他專案", **rest)]
    return dict(rows=rows, gemini_usd=price)


def _record(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError
    return data


def _tokens(record):
    usage = record.get("usage")
    if not isinstance(usage, dict) or not {"input_tokens", "output_tokens"}.intersection(usage):
        return None
    values = [usage.get(key, 0) for key in ("input_tokens", "output_tokens",
                                           "cached_input_tokens", "cache_write_input_tokens")]
    if all(type(v) is int and v >= 0 for v in values):
        inputs, output, cached, written = values
        return max(0, inputs - cached - written) + output
    return None


def _details(repo, ticket, number, catalog, clean):
    project, cards = catalog.get(repo, (None, []))
    matches = [c for c in cards if c.get("id") == ticket]
    card = matches[0] if len(matches) == 1 else None
    if not card and number:
        card = next((c for c in cards if c.get("number") == number), None)
    result = dict(title=None, gate=None, href=None)
    if card and type(card.get("number")) is int:
        number = card["number"]
        result.update(title=clean(card.get("zh") or card.get("title") or ""),
                      gate=_number(card.get("gate")))
    if project and clean(project) == project:
        if number or re.fullmatch(r"[A-Z][A-Z0-9]*-[0-9]+", clean(ticket)):
            result["href"] = f"/dev/console/{quote(project, safe='')}/card/{number or ticket}"
    elif re.fullmatch(r"[\w.-]+/[\w.-]+", repo) and clean(repo) == repo:
        base = f"https://github.com/{repo}/issues"
        result["href"] = f"{base}/{number}" if number else base + "?q=is%3Aissue+" + quote(clean(ticket), safe="")
    return result


def tickets(root, start, end, catalog, clean):
    groups = {}
    missing = broken = unsplit = 0
    for folder in root.iterdir() if root.exists() else ():
        if not folder.is_dir():
            continue
        try:
            run_path = folder / "run.json"
            summary_path = folder / "summary.json"
            run = _record(run_path) if run_path.exists() else {}
            summary = _record(summary_path) if summary_path.exists() else {}
            record = {**run, **summary}
            if not record:
                continue
            stamp = parse_iso_timestamp(record.get("started_at"))
            if stamp is None:
                stamp = (summary_path if summary else run_path).stat().st_mtime
            if not start <= stamp <= end:
                continue
            ticket = str(summary.get("ticket") or run.get("ticket") or "").strip()
            if not ticket:
                missing += 1
                continue
            repo = str(summary.get("repo") or run.get("repo") or "").strip().lower()
            key = repo, ticket
            used = _tokens(summary)
            if used is None:
                used = _tokens(run)
            if used is None and any(_number(r.get("used_tokens")) is not None for r in (summary, run)):
                unsplit += 1
                continue
            row = groups.setdefault(key, dict(id=clean(ticket), runs=0, tokens=None, number=None))
            row["runs"] += 1
            if used is not None:
                row["tokens"] = (row["tokens"] or 0) + used
            number = str(record.get("issue_number") or ticket.lstrip("#"))
            if re.fullmatch(r"[1-9][0-9]{0,12}", number):
                row["number"] = int(number)
        except (OSError, ValueError, OverflowError, RecursionError):
            broken += 1
    top = sorted(groups, key=lambda k: (groups[k]["tokens"] is None,
                                        -(groups[k]["tokens"] or 0), k))[:12]
    rows = []
    for key in top:
        row = groups[key]
        row.update(_details(*key, row.pop("number"), catalog, clean))
        rows.append(row)
    result = dict(rows=rows, missing=missing, broken=broken)
    if unsplit:
        result["unsplit"] = unsplit
    return result


def read_usage(home, now, quota_reader, project_reader, catalog_reader):
    now = now.astimezone(TAIPEI)
    start = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    result = dict(start=start.date().isoformat(), today=now.date().isoformat(), sources={})
    private = set()

    def clean(text):
        text = EMAIL.sub("***", text)
        for identity in sorted(private, key=len, reverse=True):
            text = text.replace(identity, "***")
        return mask(text)

    def quota():
        data = quota_reader()
        for entry in data["accounts"] + data.get("windows", []):
            private.update(v for v in (entry.get("account_id"), entry.get("label")) if v)
        if data.get("error"):
            raise ValueError
        rows = accounts(data, now.timestamp())
        if data.get("computed_at", True) is None and not rows:
            raise ValueError
        return rows

    readers = {
        "accounts": ("帳號額度", quota),
        "projects": ("各專案用量", lambda: projects(project_reader(start, now), clean)),
        "tickets": ("派工紀錄", lambda: tickets(home / ".local/state/sk/code-runs",
                    start.timestamp(), now.timestamp(), catalog_reader(home), clean)),
    }
    for key, (label, read) in readers.items():
        try:
            result[key] = read()
            result["sources"][key] = dict(OK)
        except Exception:
            result[key] = None
            result["sources"][key] = make_err("讀不到" + label)
    result["summary"] = account_summary(result["accounts"])
    return result
