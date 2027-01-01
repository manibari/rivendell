"""Join issue numbers to local tickets and run records."""
import json
import re

from .gates import ACTIVE, Facts, describe, label_gate, passed_three, runner_stopped, stop_group, timestamp
from .git_facts import TICKET, WORK, iso
from .records import row, settings
from .sources import load_court as base_court, make_err, mask, optional_stat, parse_iso_timestamp
from .stations import classify_runs, find_team_by_labels
from scripts.ticket_runner_io import HOLD_LABEL

PURPOSES = {"writer": 7, "write": 7, "dev": 7, "code": 7, "test": 8, "tests": 8,
            "review": 9, "reviewer": 9, "cross review": 9, "accept": 10,
            "acceptance": 10, "qa": 10, "pre-merge": 12, "merge": 13,
            "system-qa": 14, "release": 15, "deploy": 16, "deployment": 16,
            "smoke": 17, "live-qa": 18, "close": 19}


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
        if data.get("read_only") and data["gate"] in (7, 8):
            return None
        return data["gate"] if type(data["gate"]) is int and data["gate"] in ACTIVE else None
    if folder and optional_stat(folder / "brief.md") is not None:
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
    events = []
    live = []
    for run in runs:
        folder = home / ".local/state/sk/code-runs" / run["folder"]
        path = folder / "run.json"
        data = json.loads(path.read_text())
        g = purpose(data, folder, 10 if run in qa else 7)
        if g is None:
            continue
        model = run.get("model") or data.get("model") or ""
        start = run["started_ts"] or 0
        if g == 9 and start:
            f.reviews[model] = max(start, f.reviews.get(model, 0))
        if run["live"]:
            live.append((start, g))
            continue
        summary = folder / "summary.json"
        if run["finished"]:
            data = json.loads(summary.read_text())
            path = summary
        end = (parse_iso_timestamp(data.get("ended_at") or data.get("finished_at"))
               or path.stat().st_mtime)
        if g in (7, 8):
            ended = max(ended, end)
        success = run["finished"] and data.get("exit") == 0 and not data.get("stopped")
        if g == 13 and (data.get("refused") or data.get("result") == "refused"):
            f.merge_stop = max(f.merge_stop, end)
            continue
        events.append((end, g, success, start or end, model))
    stops = []
    for end, g, success, start, model in sorted(events):
        if g not in (7, 8, 9, 10, 12, 13) or end < f.work:
            continue
        if g in (9, 10, 12, 13) and start < f.moved:
            continue
        group = stop_group(g)
        if success:
            stops = [stop for stop in stops if stop != group]
            continue
        if g in (12, 13):
            f.merge_stop = max(f.merge_stop, end)
        if any(timestamp(r) >= start and r["gate"] == g
               and (g != 9 or not model or model == r["model"]) for r in f.history):
            continue
        if g == 13 and any(r["gate"] == 12 and timestamp(r) >= end for r in f.history):
            continue
        stops.append(group)
    if runner and runner["live"]:
        data = json.loads((home / ".local/state/sk/runner/state.json").read_text())
        current = data.get("current") or {}
        if running := purpose(current, None, 7):
            start = parse_iso_timestamp(current.get("started_at") or runner.get("started_at"))
            live.append((start or 0, running))
    if live:
        f.active = max(live, key=lambda run: (run[0], run[1] == 8))[1]
    if not f.active and change > ended:
        f.active = 7
    f.stopped = tuple(stops)


def move_time(pr, history, node, ticket):
    created = parse_iso_timestamp(pr.get("createdAt"))
    if not created:
        return 0
    if any(r["gate"] == 13 and r.get("pr") and r["pr"] != pr["number"]
           and timestamp(r) < created for r in history):
        return created
    previous = list(pr.get("previous", []))
    for source in node.get("previous", []):
        title = source["title"] + " " + source["headRefName"]
        if ticket in TICKET.findall(title.upper()):
            previous.append(source)
    for old in previous:
        at = parse_iso_timestamp(old.get("createdAt"))
        if (at and at < created and old.get("number") != pr["number"]
                and old.get("headRefName") and pr.get("headRefName")
                and old["headRefName"] != pr["headRefName"]):
            return created
    return 0


def build_facts(issues, snapshot, local, court, runs, runner, home, duplicates, now):
    nodes, pulls = snapshot or ({}, {})
    rows, merges, main, changes, *extra = local
    ignored = extra[0] if extra else set()
    latest = extra[1] if len(extra) > 1 else {}
    branches = extra[2] if len(extra) > 2 else {}
    links = {}
    facts = {}
    for issue in issues:
        number = issue["number"]
        ticket = issue["id"] if issue["id"] not in duplicates else None
        node = nodes.get(number, {})
        labels = node.get("labels", issue["labels"])
        history = sorted(node.get("history", []) + rows.get(ticket, []), key=timestamp)
        f = Facts(history=history, ticket=ticket, main=main, merged=merges.get(ticket, 0),
                  created=parse_iso_timestamp(node.get("createdAt")) or 0,
                  closed=parse_iso_timestamp(node.get("closedAt")) or 0,
                  updated=parse_iso_timestamp(node.get("updatedAt")) or 0,
                  recorded=tuple(court["records"]), label=label_gate(labels, court["stations"]),
                  hold=court["hold_label"] in labels, runner_hold=HOLD_LABEL in labels,
                  owner="owner:decide" in labels)
        f.work = max((timestamp(r) for r in history if r["gate"] == 7), default=0)
        matches = [pulls[k] for k in (f"#{number}", ticket) if k in pulls]
        pr = max(matches, key=lambda p: p.get("createdAt") or p["updatedAt"], default=None)
        # A merged request is a link only. It must not affect the open request rules.
        merged = next((r for r in reversed(history) if r["gate"] == 13 and r.get("pr")), {})
        linked = pr or merged
        linked_number = pr["number"] if pr else merged.get("pr")
        branch = linked.get("headRefName")
        if not pr and linked_number:
            branch = next((p.get("headRefName") for p in node.get("previous", [])
                           if p.get("number") == linked_number), None)
        elif not pr:
            branch = branches.get(ticket)
        links[number] = dict(branch=mask(branch) if branch else None, pr=None, created_at=node.get("createdAt"))
        if linked_number:
            links[number]["pr"] = dict(number=linked_number, branch=links[number]["branch"],
                                       url=mask(f"https://github.com/{court.get('repo', '')}/pull/{linked_number}"))
        if pr:
            previous = pr.get("previous", []) + [p for p in matches if p is not pr]
            f.moved = move_time(dict(pr, previous=previous), history, node, ticket)
            f.pr, f.draft = pr["number"], pr["isDraft"]
            f.updated = max(f.updated, parse_iso_timestamp(pr["updatedAt"]))
            f.branch = parse_iso_timestamp(pr["commits"][-1]["committedDate"])
            for commit in pr["commits"]:
                title = commit["messageHeadline"]
                if (commit.get("oid") not in ignored and commit["parents"]["totalCount"] < 2 and WORK.match(title)
                        and ticket in TICKET.findall(title.upper())):
                    f.work = max(f.work, parse_iso_timestamp(commit["committedDate"]))
        elif (at := latest.get(ticket, 0)) > f.merged and (f.merged or passed_three(history, f.label)):
            history.append(row(iso(at), 7, "開發", "", "pass", "分支已提交程式"))
            history.sort(key=timestamp)
            f.work = max(f.work, at)
        activity(f, runs.get(ticket, []), runner if runner and runner["ticket"] == ticket else None,
                 changes.get(ticket, 0), home, court, labels)
        facts[number] = f
    result = describe(facts, now)
    for number, card in result.items():
        card.update(links[number])
        if card["state19"] == "暫緩" or runner_stopped(facts[number]):
            card["waits_for_owner"] = False
        add_elapsed(card["history"], facts[number].created)
    return result


def add_elapsed(history, previous):
    for record in history:
        at = timestamp(record)
        record["elapsed_minutes"] = int((at - previous) // 60) if previous and at >= previous else None
        previous = at
