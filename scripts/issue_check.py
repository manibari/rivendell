"""Read issue metadata and report gaps by repository."""

import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import re
import sys

if __package__:
    from . import ticket_form
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import ticket_form

PROFILES = Path(__file__).resolve().parents[1] / "data/issue-check.json"


def label_gaps(issue, profile):
    labels = defaultdict(set)
    for item in issue["labels"]:
        key, sep, value = item["name"].partition(profile["sep"])
        if sep and value.strip():
            labels[key].add(value)

    for rule in profile["label_keys"]:
        key = rule["key"]
        values = labels[key]
        if not values and (rule["required_when"] == "always" or issue["state"].lower() == "open"):
            yield "label-missing:" + key
        if len(values) > 1:
            yield "label-multi:" + key
        if rule["values"] is not None and values.difference(rule["values"]):
            yield "label-value:" + key

    # A value that a field holds must not have a label copy: two copies drift.
    for key in profile.get("label_forbidden", []):
        if labels[key]:
            yield "label-extra:" + key

    fields = (
        {
            item["issue_field_name"]: (
                item["single_select_option"]["name"]
                if item.get("single_select_option") is not None
                else None
            )
            for item in issue["issue_field_values"]
        }
        if profile["field_map"]
        else {}
    )
    for rule in profile["field_map"]:
        field = rule["field"]
        values = labels[rule["label_key"]]
        if not fields.get(field):
            yield "field-missing:" + field
        elif len(values) == 1:
            expected = rule["map"].get(next(iter(values)))
            if expected and expected != fields[field]:
                yield "field-differs:" + field


def title_matches(title, pattern):
    if pattern == "ticket_form.RIVENDELL_TITLE_RE":
        return ticket_form.RIVENDELL_TITLE_RE.fullmatch(title) is not None
    return re.match(pattern, title) is not None


def _first_bracket_group(title):
    start = title.find("[")
    while start != -1:
        end = title.find("]", start + 1)
        if end == -1:
            return None
        if end > start + 1:
            return title[start + 1 : end]
        start = title.find("[", end + 1)
    return None


def gaps(issue, profile):
    title = issue["title"]
    if not title_matches(title, profile["title_pattern"]):
        yield "title"
    order = profile["area_order"]
    area_text = _first_bracket_group(title)
    if order and area_text is not None:
        areas = area_text.split("+")
        if areas != [area for area in order if area in areas]:
            yield "area-order"
    if profile["types"] is not None:
        raw_type = issue["type"]
        if (raw_type["name"] if raw_type is not None else None) not in profile["types"]:
            yield "type"
    yield from label_gaps(issue, profile)

    body = issue["body"] or ""
    if profile.get("body_pattern") == "ticket_form.parse_rivendell_body":
        issue_labels = [item["name"] for item in issue["labels"]]
        try:
            ticket_form.parse_rivendell_body(issue["body"], labels=issue_labels)
        except ValueError:
            yield "body:format"
    for section in ticket_form.missing_section_headings(body, profile["body_sections"]):
        yield "body:" + section


def inspect_repo(repo, profile, tickets):
    path = f"repos/{repo}/issues?state=all&per_page=100"
    items = tickets.gh_json(["api", path, "--paginate"])
    if not isinstance(items, list):
        raise tickets.TicketsUnreadable("未判讀：GitHub 未回傳票單清單")
    required_fields = tuple(
        field
        for field, needed in (
            ("type", profile["types"] is not None),
            ("issue_field_values", bool(profile.get("field_map"))),
        )
        if needed
    )
    count = 0
    kinds = Counter()
    rows = []
    titles = {}
    for issue in items:
        try:
            checked = ticket_form.check_github_issue(
                issue, required_fields=required_fields, skip_pull_requests=True
            )
        except ticket_form.IssueShapeError as exc:
            raise tickets.TicketsUnreadable(f"未判讀：{exc}") from exc
        if checked is None:
            continue
        count += 1
        codes = list(gaps(checked, profile))
        if codes:
            kinds.update(codes)
            titles[checked["number"]] = checked["title"][:60]
            rows.append(dict(number=checked["number"], state=checked["state"], gaps=codes))
    return dict(issues=count, with_gap=len(rows), kinds=dict(kinds.most_common()), rows=rows), titles


def print_report(repo, report, titles, args):
    total, missing = report["issues"], report["with_gap"]
    print(f"{repo} 共 {total} 張，{missing} 張有缺漏 / {total} issues, {missing} with gaps")
    kinds = list(report["kinds"].items())
    if kinds and not args.summary:
        print("缺漏類別\t張數 / Gap kind\tCount")
    for code, count in kinds[:3] if args.summary else kinds:
        print(f"{code}\t{count}")
    if not args.summary:
        for row in report["rows"][:max(0, args.limit)]:
            number = row["number"]
            print(f"#{number} {' '.join(row['gaps'])} {titles[number]}")


def run(args, tickets):
    path = Path(os.environ.get("SK_ISSUE_PROFILES") or PROFILES)
    profiles = json.loads(path.read_text(encoding="utf-8"))
    if args.repo is not None:
        if args.repo not in profiles:
            raise ValueError(f"找不到設定 / Unknown profile: {args.repo}")
        profiles = {args.repo: profiles[args.repo]}

    reports = {}
    unreadable = False
    for repo, profile in profiles.items():
        try:
            report, titles = inspect_repo(repo, profile, tickets)
        except tickets.TicketsUnreadable as exc:
            if not args.summary:
                raise
            print(f"{repo} 無法讀取票 / Tickets not readable: {exc}", file=sys.stderr)
            unreadable = True
            continue
        reports[repo] = report
        if not args.json:
            print_report(repo, report, titles, args)
    if args.json:
        print(json.dumps(reports, ensure_ascii=False))
    if unreadable:
        return 2
    return int(any(report["with_gap"] for report in reports.values()))


def main(argv=None):
    if __package__:
        from . import tickets
    else:
        import tickets

    parser = argparse.ArgumentParser(description="檢查票單資料 / Check issue metadata")
    parser.add_argument("--repo")
    parser.add_argument("--limit", type=int, default=20)
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true")
    output.add_argument("--summary", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        return run(args, tickets)
    except tickets.TicketsUnreadable as exc:
        print(f"無法讀取票 / Tickets not readable: {exc}", file=sys.stderr)
        return 2
    except (ValueError, OSError) as exc:
        print(f"操作失敗 / Ticket operation failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
