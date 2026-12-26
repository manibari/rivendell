"""Apply the gate, state and time tables to one snapshot."""
from collections import Counter
from dataclasses import dataclass, field, replace

from .sources import parse_iso_timestamp

LABELS = {
    "returned-to-drafter": 2, "gate": 3, "assign": 4,
    "queued": 6, "returned": 6, "work": None, "check": 9, "passed": 11,
    "merge": 12, "censor": 10, "release": 15,
}
WAITS = {
    2: "退回開票", 3: "等待審票", 4: "等待系統設計", 5: "等你確認畫面", 6: "等待派工",
    8: "等待測試", 9: "等待互審", 10: "等待逐條驗收", 11: "等待同分支的票通過驗收",
    12: "等待合併前測試", 14: "等待整體品質檢查", 15: "等待出版本", 16: "等待部署",
    17: "等待上線檢查", 18: "等待上線後品質檢查", 19: "等待結案",
}
ACTIVE = {7: "正在寫程式", 8: "正在測試", 9: "正在互審", 10: "正在逐條驗收",
          12: "正在執行合併前測試", 13: "正在合併", 14: "正在檢查整體品質",
          15: "正在出版本", 16: "正在部署", 17: "正在檢查上線結果", 18: "正在檢查上線後品質"}
RETURNS = (8, 9, 10, 12, 14, 17, 18)


@dataclass
class Facts:
    history: list = field(default_factory=list)
    created: float = 0
    updated: float = 0
    recorded: tuple = (15, 18)
    label: int | None = None
    hold: bool = False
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


def timestamp(record):
    return parse_iso_timestamp(record["at"])


def label_gate(labels, stations):
    return max((gate for key, gate in LABELS.items() if gate and stations[key] in labels), default=None)


def current(f):
    latest = {}
    for r in f.history:
        g = r["gate"]
        since = f.work if g in RETURNS else 0
        if g == 12:
            since = max(since, f.main, f.branch)
        if 14 <= g <= 18:
            since = max(since, f.merged)
        if timestamp(r) >= since:
            latest[g, r["model"] if g == 9 else ""] = r
    return sorted(latest.values(), key=timestamp)


def gate(f):
    rows = current(f)
    passed = {r["gate"] for r in rows if r["result"] == "pass"}
    if f.active in ACTIVE:
        return f.active, ACTIVE[f.active]
    if f.stopped and f.stopped[-1] in (7, 8):
        return 6, "寫到一半，等待重新派工"
    if any(r["gate"] in RETURNS and r["result"] == "fail" for r in rows):
        return 6, "退回重做，等待優先派工"
    if f.stopped and f.stopped[-1] in (9, 10, 12, 13):
        g = min(12, f.stopped[-1])
        return g, WAITS[g]
    if f.pr:
        if f.draft:
            return 6, "寫到一半，合併請求仍是草稿"
        if 8 in f.recorded and 8 not in passed:
            return 8, WAITS[8]
        if 9 not in passed or any(r["gate"] == 9 and r["result"] != "pass" for r in rows):
            return 9, WAITS[9]
        if 10 not in passed:
            return 10, WAITS[10]
        if f.waiting:
            return 11, WAITS[11]
        return 12, WAITS[12]
    if f.merged:
        if 10 not in passed:
            return 10, WAITS[10]
        g = next((n for n in range(14, 19) if n in f.recorded and n not in passed), 19)
        return g, WAITS[g]
    early = [r for r in rows if r["gate"] in (3, 4, 5)]
    if early and early[-1]["gate"] in (3, 4) and early[-1]["result"] == "fail":
        return 2, WAITS[2]
    drawing = next((r for r in early if r["gate"] == 5), None)
    if drawing:
        if drawing["result"] in ("sent", "open"):
            return 5, WAITS[5]
        if drawing["result"] == "fail":
            return 4, "畫面未獲同意，等待重新設計"
        return 6, WAITS[6]
    if any(r["gate"] == 4 and r["result"] == "pass" and r["note"] == "無畫面" for r in early):
        return 6, WAITS[6]
    if f.label and f.label >= 6 and not any(r["gate"] == f.label for r in f.history):
        return f.label, WAITS[f.label]
    if 3 in passed or (f.label == 4 and not early):
        return 4, WAITS[4]
    if f.label == 2 and not early:
        return 2, WAITS[2]
    return 3, WAITS[3]


def repeated_stop(f):
    return len(f.stopped) >= 2 and f.stopped[-1] == f.stopped[-2]


def state(f, g, now):
    if f.hold:
        return "暫緩"
    if f.active == g:
        return "處理中"
    if g == 5 or f.owner:
        return "等你"
    if repeated_stop(f):
        return "卡住"
    if f.pr and g in (8, 9, 10, 12) and now - max(f.updated, f.work, f.branch) >= 86400:
        return "卡住"
    return "排隊"


def times(f, now):
    if not f.history or not f.created:
        return dict(open_minutes=None, here_minutes=None, longest=None)
    total = Counter()
    previous = here = f.created
    g = gate(f)[0]
    for r in f.history:
        at = max(previous, timestamp(r))
        total[r["gate"]] += at - previous
        previous = at
        if r["gate"] != g:
            here = at
    longest, seconds = total.most_common(1)[0]
    return dict(open_minutes=int(max(0, now - f.created) // 60),
                here_minutes=int(max(0, now - here) // 60),
                longest=dict(gate=longest, minutes=int(seconds // 60)))


def round_number(f):
    returns = 0
    returned = False
    merges = 0
    for row in f.history:
        if row["gate"] in (7, 13):
            returned = False
            merges += row["gate"] == 13
        if row["gate"] in RETURNS and row["result"] == "fail" and not returned:
            returns += 1
            returned = True
    return max(1 + returns, merges + bool(f.pr))


def describe(cards, now):
    blocked = {f.pr for f in cards.values() if f.pr and gate(f)[0] < 11}
    result = {}
    for number, facts in cards.items():
        f = replace(facts, waiting=facts.pr in blocked)
        g, why = gate(f)
        s = state(f, g, now)
        if s == "暫緩":
            why = "已標記暫緩"
        elif s == "等你" and g != 5:
            why = "等你決定下一步"
        elif s == "卡住":
            why = "工作兩次中止，尚無結果" if repeated_stop(f) else "合併請求已超過一天沒有進展"
        if not f.history:
            why = "沒有紀錄，" + why
        result[number] = dict(gate=g, state19=s, why=why, round=round_number(f),
                              history=f.history, time=times(f, now))
    return result
