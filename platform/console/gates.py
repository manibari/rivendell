"""Apply the gate, state and time tables to one snapshot."""
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime
from zoneinfo import ZoneInfo

from .records import OPEN_REASONS
from .sources import parse_iso_timestamp

LABELS = {
    "returned-to-drafter": 2, "gate": 3, "assign": 4,
    "queued": 6, "returned": 6, "work": None, "check": 9, "passed": 11,
    "merge": 12, "censor": 10, "release": 15,
}
WAITS = {
    2: "退回開票", 3: "等待審票", 4: "等待系統設計", 5: "等你確認畫面", 6: "等派工",
    8: "等待測試", 9: "等待互審", 10: "等待逐條驗收", 11: "等待同分支的票通過驗收",
    12: "等待合併前測試", 13: "等待合併", 14: "等待整體品質檢查", 15: "等待出版本", 16: "等待部署",
    17: "等待上線檢查", 18: "等待上線後品質檢查", 19: "等待結案",
}
ACTIVE = {1: "正在釐清需求", 2: "正在開票", 3: "正在審票", 4: "正在設計系統",
          5: "正在確認畫面", 6: "正在派工", 11: "正在確認同組進度", 19: "正在結案",
          7: "正在寫程式", 8: "正在測試", 9: "正在互審", 10: "正在逐條驗收",
          12: "正在執行合併前測試", 13: "正在合併", 14: "正在檢查整體品質",
          15: "正在出版本", 16: "正在部署", 17: "正在檢查上線結果", 18: "正在檢查上線後品質"}
RETURNS = (8, 9, 10, 12, 14, 17, 18)


@dataclass
class Facts:
    history: list = field(default_factory=list)
    created: float | None = None
    updated: float = 0
    recorded: tuple = (15, 18)
    label: int | None = None
    hold: bool = False
    runner_hold: bool = False
    owner: bool = False
    active: int | None = None
    stopped: tuple = ()
    work: float = 0
    main: float = 0
    merged: float = 0
    branch: float = 0
    pr: int | None = None
    draft: bool = False
    waiting: bool = False
    ticket: str | None = None
    moved: float = 0
    reviews: dict = field(default_factory=dict)
    merge_stop: float = 0
    branch_result: dict | None = None
    branch_work: float = 0
    closed: float = 0


def timestamp(record):
    return parse_iso_timestamp(record["at"])


def label_gate(labels, stations):
    return max((gate for key, gate in LABELS.items() if gate and stations[key] in labels), default=None)


def merge_reset(f):
    return max((timestamp(r) for r in f.history if r["gate"] == 13
                and r["result"] == "fail" and timestamp(r) >= f.moved), default=0)


def current(f):
    latest = {}
    for r in sorted(f.history, key=timestamp):
        g = r["gate"]
        since = f.work if g in RETURNS else 0
        if g in (8, 9, 10, 12):
            since = max(since, f.moved)
        if 14 <= g <= 18:
            since = max(since, f.merged)
        if timestamp(r) >= since:
            latest[g, r["model"] if g == 9 else ""] = r
    key = (12, "")
    if f.branch_result is not None:
        latest[key] = f.branch_result
    check = latest.get(key)
    if check and check["result"] == "fail":
        since = max(f.work, f.branch_work)
        if timestamp(check) < since:
            del latest[key]
    if check and check["result"] == "pass" and (
            timestamp(check) < max(f.main, f.branch, f.merge_stop, f.work, f.branch_work, f.moved, merge_reset(f))
            or 13 in f.stopped or 12 in f.stopped):
        del latest[key]
    return sorted(latest.values(), key=timestamp)


def release_gate(f, passed):
    return next((n for n in range(14, 19) if n in f.recorded and n not in passed), 19)


def passed_three(rows, label):
    last = next((r for r in reversed(rows) if r["gate"] == 3), None)
    return last["result"] == "pass" if last else label == 4


def open_acceptance(rows):
    return next((r for r in rows if r["gate"] == 10 and r["result"] == "open"), None)


def acceptance_why(record):
    date = datetime.fromtimestamp(timestamp(record), ZoneInfo("Asia/Taipei"))
    items = record.get("open", [])
    total = sum(item["count"] for item in items)
    reasons, actors = [], []
    for item in items:
        label, actor = OPEN_REASONS.get(item["reason"], ("沒有寫原因", "重新驗收並寫原因"))
        reasons.append(f"{label} {item['count']}")
        actors.append(actor)
    count = f"{total} 條" if total else "有項目"
    detail = "、".join(reasons) or "沒有寫原因"
    action = "、".join(actors) or "重新驗收並寫原因"
    return f"{date.month}/{date.day} 驗過，{count}判不出來：{detail}。下一步：{action}"


def gate(f):
    rows = current(f)
    g, why = next_gate(f, rows)
    if g == 10 and f.active != 10 and (record := open_acceptance(rows)):
        for item in record.get("open", []):
            if item["reason"] == "not-built":
                return 6, f"還有 {item['count']} 條沒做，等待派工"
        return 10, acceptance_why(record)
    return g, why


def next_gate(f, rows):
    passed = {r["gate"] for r in rows if r["result"] == "pass"}
    if f.active in ACTIVE:
        return f.active, ACTIVE[f.active]
    if any(r["gate"] in RETURNS and r["result"] == "fail"
           and (not r.get("cards") or f.ticket in r["cards"]) for r in rows):
        return 6, "退回重做，等待優先派工"
    if any(g in (7, 8) for g in f.stopped):
        return 6, "寫到一半，等待重新派工"
    reviews = {r["model"]: timestamp(r) for r in rows if r["gate"] == 9 and r["result"] == "pass"}
    pending = any(start >= max(f.work, f.moved) and
                  start > (reviews.get(model, 0) if model else max(reviews.values(), default=0))
                  for model, start in f.reviews.items())
    if f.pr:
        review_due = (pending or 9 in f.stopped or 9 not in passed
                      or any(r["gate"] == 9 and r["result"] != "pass" for r in rows))
        acceptance_due = 10 not in passed or 10 in f.stopped
        tests_due = 8 in f.recorded and 8 not in passed
        if f.draft:
            if tests_due or review_due or acceptance_due:
                return 6, "寫到一半，合併請求仍是草稿"
            return 11, "等待合併請求結束草稿狀態"
        if tests_due:
            return 8, WAITS[8]
        if review_due:
            return 9, WAITS[9]
        if acceptance_due:
            return 10, WAITS[10]
        if f.waiting or any(r["gate"] == 12 and r["result"] == "fail" for r in rows):
            return 11, WAITS[11]
        if 12 in passed:
            return 13, WAITS[13]
        return 12, WAITS[12]
    if f.merged and f.work > f.merged:
        return 6, "寫到一半，尚未提出合併請求"
    if not f.merged and f.stopped:
        g = 12 if f.stopped[-1] == 13 else f.stopped[-1]
        if g in (9, 10, 12):
            return g, WAITS[g]
    if f.merged:
        if 10 not in passed or 10 in f.stopped:
            return 10, WAITS[10]
        g = release_gate(f, passed)
        return g, WAITS[g]
    newest = next((r for r in reversed(rows) if 2 <= r["gate"] <= 5), None)
    if newest is None:
        if f.label == 2:
            return 2, WAITS[2]
    else:
        g, result = newest["gate"], newest["result"]
        if g in (3, 4) and result == "fail":
            return 2, WAITS[2]
        if g == 2:
            return 3, WAITS[3]
        if g == 5:
            if result in ("sent", "open"):
                return 5, WAITS[5]
            if result == "fail":
                return 4, "畫面未獲同意，等待重新設計"
            return 6, WAITS[6]
        if g == 4 and result == "pass":
            if newest.get("screen") is True:
                return 5, WAITS[5]
            if newest["note"] == "無畫面":
                return 6, WAITS[6]
    if f.label and f.label >= 6:
        g = f.label
        if g in (9, 11, 12) and 8 in f.recorded and 8 not in passed:
            g = 8
        if g == 15:
            g = release_gate(f, passed)
        return g, WAITS[g]
    if passed_three(rows, f.label):
        if f.work:
            return 6, "寫到一半，尚未提出合併請求"
        return 4, WAITS[4]
    return 3, WAITS[3]


def stop_group(g):
    return {8: 7, 13: 12}.get(g, g)


def repeated_stop(f):
    return any(count >= 2 for count in Counter(map(stop_group, f.stopped)).values())


def runner_stopped(f):
    return f.runner_hold and not (f.closed or f.hold or f.active)


def state(f, g, now):
    if f.hold and not f.closed:
        return "暫緩"
    if f.active == g:
        return "處理中"
    if runner_stopped(f):
        return "卡住"
    if g == 10:
        record = open_acceptance(current(f))
        if record:
            return "等你" if any(i["reason"] == "owner" for i in record.get("open", [])) else "卡住"
        # The source requires a valid creation time. A missing snapshot supplies zero.
        if f.created == 0:
            return "卡住"
    if g == 5 or f.owner:
        return "等你"
    if repeated_stop(f):
        return "卡住"
    changed = max(f.updated, f.work, f.branch, max(map(timestamp, f.history), default=0))
    if f.pr and g in (8, 9, 10, 12) and now - changed >= 86400:
        return "卡住"
    return "排隊"


def times(f, now):
    if not f.created:
        return dict(open_minutes=None, here_minutes=None, longest=None)
    end = f.closed or now
    total = Counter()
    previous = here = f.created
    records = [r for r in f.history if timestamp(r) <= end]
    g = gate(replace(f, history=records))[0]
    records = [r for r in records if r["gate"] != 15]
    for r in sorted(records, key=timestamp):
        at = max(previous, timestamp(r))
        total[r["gate"]] += at - previous
        previous = at
        if r["gate"] != g:
            here = at
    longest = None
    if total:
        total[g] += max(0, end - previous)
        number, seconds = total.most_common(1)[0]
        longest = dict(gate=number, minutes=int(seconds // 60))
    return dict(open_minutes=int(max(0, end - f.created) // 60),
                here_minutes=int(max(0, end - here) // 60) if records else None, longest=longest)


def round_number(f):
    returns = 0
    returned = False
    merges = 0
    for row in f.history:
        if row["gate"] in (7, 13):
            returned = False
            merges += row["gate"] == 13
        if row["gate"] in RETURNS and row["result"] == "fail" and not returned and (
                not row.get("cards") or f.ticket in row["cards"]):
            returns += 1
            returned = True
    return max(1 + returns, merges + bool(f.pr))


def branch_checks(cards):
    groups = {}
    for number, f in cards.items():
        if f.pr:
            groups.setdefault(f.pr, {})[number] = f
    result = cards.copy()
    for group in groups.values():
        checks = [r for f in group.values() for r in f.history
                  if r["gate"] == 12 and timestamp(r) >= f.moved]
        if not checks:
            continue
        check = max(reversed(checks), key=timestamp)
        # An unnamed failure ends with any repair. Named cards clear individually.
        names = check.get("cards")
        work = max(c.work for c in group.values())
        if names:
            repaired = {c.ticket for c in group.values() if c.work > timestamp(check)}
            if not repaired.issuperset(names):
                work = 0
        stopped = max(max(c.merge_stop, merge_reset(c)) for c in group.values())
        for number, f in group.items():
            if timestamp(check) >= f.moved:
                result[number] = replace(f, branch_result=check, branch_work=work, merge_stop=stopped)
    return result


def describe(cards, now):
    cards = branch_checks(cards)
    blocked = {f.pr for f in cards.values() if f.pr and gate(f)[0] < 11}
    result = {}
    for number, facts in cards.items():
        f = replace(facts, waiting=facts.pr in blocked)
        g, why = gate(f)
        s = state(f, g, now)
        unreadable = g == 10 and f.created == 0
        specific = g == 10 and open_acceptance(current(f)) is not None
        if s == "暫緩":
            why = "老闆已決定暫緩，移除暫緩標籤後會依票的狀況更新狀態。"
        elif runner_stopped(f):
            why = "自動派工中止，原因在票的留言"
        elif unreadable and s == "卡住":
            why = "讀不到 GitHub 留言，無法確認驗收結果"
        elif s == "等你" and g not in (5, 6) and not specific:
            why = "等你決定下一步"
        elif s == "卡住" and g != 6 and not specific:
            why = "工作兩次中止，尚無結果" if repeated_stop(f) else "合併請求已超過一天沒有進展"
        if not f.history and not unreadable and s != "暫緩" and not runner_stopped(f):
            why = "沒有紀錄，" + why
        result[number] = dict(gate=g, state19=s, why=why, round=round_number(f),
                              history=f.history, time=times(f, now))
    return result
