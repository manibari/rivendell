"""Join issue numbers to local tickets and run records."""
import json
import re

from .gates import ACTIVE, Facts, describe, label_gate, timestamp
from .git_facts import TICKET, WORK
from .records import settings
from .sources import load_court as base_court, make_err, parse_iso_timestamp
from .stations import classify_runs, find_team_by_labels

PURPOSES = {"writer": 7, "write": 7, "dev": 7, "code": 7, "test": 8, "tests": 8,
            "review": 9, "reviewer": 9, "cross review": 9, "accept": 10,
            "acceptance": 10, "qa": 10, "pre-merge": 12, "merge": 13}


def load_court(path, home):
    court, status = base_court(path, home)
    if court is None:
        return None, status
    try:
        raw = json.loads((path / ".sk/court.json").read_text(encoding="utf-8"))
        court.update(settings(raw))
    except (OSError, ValueError, AttributeError):
        return None, make_err("court.json 的 records、hold_label 或 record_forms 設定錯誤")
    return court, status


def purpose(data, folder, fallback):
    role = data.get("purpose") or data.get("role")
    if role:
        g = PURPOSES.get(str(role).lower())
        return None if data.get("read_only") and g in (7, 8) else g
    if "gate" in data:
        return data["gate"] if type(data["gate"]) is int and data["gate"] in ACTIVE else None
    if folder and (folder / "brief.md").is_file():
        with (folder / "brief.md").open(errors="replace") as handle:
            brief = handle.read(600)
        if re.search(r"\bcross[- ]review\b", brief, re.I):
            return 9
        if re.search(r"\b(?:scout|read[- ]only)\b", brief, re.I):
            return None
    return None if data.get("read_only") else fallback


def activity(f, runs, runner, change, home, court, labels):
    _, _, qa, _ = classify_runs(runs, court["teams"], find_team_by_labels(court["teams"], labels))
    ended = 0
    stops = []
    for run in runs:
        folder = home / ".local/state/sk/code-runs" / run["folder"]
        path = folder / "run.json"
        data = json.loads(path.read_text())
        g = purpose(data, folder, 10 if run in qa else 7)
        if g is None:
            continue
        if run["live"]:
            f.active = g
            continue
        summary = folder / "summary.json"
        if run["finished"]:
            data = json.loads(summary.read_text())
            path = summary
        end = (parse_iso_timestamp(data.get("ended_at") or data.get("finished_at"))
               or path.stat().st_mtime)
        if g in (7, 8):
            ended = max(ended, end)
        if run["finished"] and data.get("exit") == 0 and not data.get("stopped"):
            stops.clear()
            continue
        last = max([f.work] + [timestamp(r) for r in f.history if r["gate"] == g])
        if end >= last and (g in (7, 8) or (run["started_ts"] or end) >= last):
            stops.append(g)
    if runner and runner["live"]:
        data = json.loads((home / ".local/state/sk/runner/state.json").read_text())
        f.active = purpose(data.get("current") or {}, None, 7) or f.active
    if not f.active and change > ended:
        f.active = 7
    f.stopped = tuple(stops)


def build_facts(issues, snapshot, local, court, runs, runner, home, duplicates, now):
    nodes, pulls = snapshot or ({}, {})
    rows, merges, main, changes = local
    facts = {}
    for issue in issues:
        number = issue["number"]
        ticket = issue["id"] if issue["id"] not in duplicates else None
        node = nodes.get(number, {})
        labels = node.get("labels", issue["labels"])
        history = sorted(node.get("history", []) + rows.get(ticket, []), key=timestamp)
        f = Facts(history=history, main=main, merged=merges.get(ticket, 0),
                  created=parse_iso_timestamp(node.get("createdAt")) or 0,
                  updated=parse_iso_timestamp(node.get("updatedAt")) or 0,
                  recorded=tuple(court["records"]), label=label_gate(labels, court["stations"]),
                  hold=court["hold_label"] in labels, owner="owner:decide" in labels)
        f.work = max((timestamp(r) for r in history if r["gate"] == 7), default=0)
        pr = pulls.get(f"#{number}") or pulls.get(ticket)
        if pr:
            f.pr, f.draft = pr["number"], pr["isDraft"]
            f.updated = max(f.updated, parse_iso_timestamp(pr["updatedAt"]))
            f.branch = parse_iso_timestamp(pr["commits"][-1]["committedDate"])
            for commit in pr["commits"]:
                title = commit["messageHeadline"]
                if (commit["parents"]["totalCount"] < 2 and WORK.match(title)
                        and ticket in TICKET.findall(title.upper())):
                    f.work = max(f.work, parse_iso_timestamp(commit["committedDate"]))
        activity(f, runs.get(ticket, []), runner if runner and runner["ticket"] == ticket else None,
                 changes.get(ticket, 0), home, court, labels)
        facts[number] = f
    return describe(facts, now)
