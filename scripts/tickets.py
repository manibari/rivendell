"""Manage tickets backed by GitHub issues."""

import argparse
from collections import Counter
from datetime import date, datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
LEDGER = ROOT / "docs/development/deliveries.md"
TITLE = re.compile(r"^(RIV-\d+) ([A-Z0-9-]+): (.+)$")
BODY = re.compile(r"zh: *([^\n]*)\nmodule: *([^\n]+)\nversion: *([^\n]+)(?:\n\n(.*))?", re.S)
BLOCK = re.compile(r"^```json[ \t]*\r?\n(.*?)^```[ \t]*\r?$", re.M | re.S)
MARK = {"open": " ", "in-progress": "~", "review": "r", "done": "x", "dropped": "-"}
ACTIVE = ("open", "in-progress", "review")
FIELDS = "number,title,body,state,stateReason,labels,closedAt,url"
ISSUES = "repos/{owner}/{repo}/issues"
FORMAT = ("Line format: `- [status] **RIV-NNN SLUG: title** — zh: <中文標題>; "
          "module: <blueprint module>; version: <x.y.z or ->; note`.")


class TicketsUnreadable(Exception):
    pass


def gh_json(args: list[str], *, input: str | None = None):
    try:
        result = subprocess.run([os.environ.get("SK_GH_BIN", "gh"), *args],
                                cwd=ROOT, input=input, text=True, capture_output=True)
    except (OSError, UnicodeError) as exc:
        raise TicketsUnreadable(str(exc)) from exc
    if result.returncode:
        raise TicketsUnreadable(f"{args[0]} exited {result.returncode}")
    # Label creation has no JSON mode and is silent outside a terminal.
    if args[:2] == ["label", "create"] and not result.stdout.strip():
        return None
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise TicketsUnreadable("invalid JSON") from exc


def write_issue(path="", **fields):
    method = "PATCH" if path and not path.endswith("/comments") else "POST"
    return gh_json(["api", "--method", method, ISSUES + path, "--input", "-"],
                   input=json.dumps(fields))


def title_fields(title):
    match = TITLE.fullmatch(title)
    if not match:
        raise ValueError("Expected RIV-NNN SLUG: title")
    return dict(zip(("id", "slug", "title"), match.groups()))


class DuplicateTickets(TicketsUnreadable):
    pass


class InvalidForm(ValueError):
    """The reader already printed the issue and reason."""


class TicketRows(list):
    def __init__(self):
        super().__init__()
        self.skipped = {}
        self.ids = Counter()


def parse_body(text):
    body = BODY.fullmatch((text or "").replace("\r\n", "\n").rstrip("\n"))
    if not body:
        raise ValueError("格式錯誤，zh、module、version 要依序放在最前面三行，正文前要空一行")
    return body.groups()


def read_tickets(*, reported=(), created=None):
    required = set(FIELDS.split(","))
    issues = gh_json(["issue", "list", "--state", "all", "--limit", "1000", "--json", FIELDS])
    if not isinstance(issues, list) or len(issues) >= 1000:
        raise TicketsUnreadable("票單格式錯誤或可能遭截斷")
    rows = TicketRows()
    for issue in issues:
        if not isinstance(issue, dict) or not isinstance(issue.get("title"), str):
            raise TicketsUnreadable("票單項目格式錯誤")
        if not TITLE.fullmatch(issue["title"]):
            continue
        if (not required <= issue.keys()
                or not isinstance(issue["labels"], list)
                or any(not isinstance(item, dict) or not isinstance(item.get("name"), str)
                       for item in issue["labels"])
                or issue["body"] is not None and not isinstance(issue["body"], str)):
            raise TicketsUnreadable("票單欄位格式錯誤")
        fields = title_fields(issue["title"])
        key = fields["id"]
        rows.ids[key] += 1
        try:
            zh, module, version, note = parse_body(issue["body"])
        except ValueError as exc:
            message = f"#{issue['number']} {key}：{exc}"
            rows.skipped[key] = message
            if message not in reported:
                print(message, file=sys.stderr)
            continue
        labels = [item["name"] for item in issue["labels"]]
        status = next((s for s in ("review", "in-progress") if "status:" + s in labels), "open")
        if issue["state"] == "CLOSED":
            status = "done" if issue["stateReason"] == "COMPLETED" else "dropped"
        rows.append(dict(fields, number=issue["number"], url=issue["url"],
                         closedAt=issue["closedAt"], labels=labels, status=status, zh=zh,
                         module=module, version=version, note=note or ""))
    duplicates = {key for key, count in rows.ids.items() if count > 1}
    if duplicates:
        if duplicates == {created}:
            raise ValueError(f"{created} 票號重複 / found {rows.ids[created]}")
        raise DuplicateTickets("票號重複 / two issues have the ID " + ", ".join(sorted(duplicates)))
    rows.sort(key=lambda row: int(row["id"][4:]))
    return rows


def require_complete(rows):
    if getattr(rows, "skipped", None):
        raise InvalidForm("票單不完整：" + "、".join(rows.skipped.values()))


def lookup(rows, ticket):
    if ticket in getattr(rows, "skipped", {}):
        raise InvalidForm(rows.skipped[ticket])
    matches = [row for row in rows if row["id"] == ticket]
    if len(matches) != 1:
        raise ValueError(f"{ticket}: expected one issue, found {len(matches)}")
    return matches[0]


def heading(row):
    return "{id} {slug}: {title}".format(**row)


def body(row):
    return "zh: {zh}\nmodule: {module}\nversion: {version}\n\n{note}".format(**row)


def ensure_labels(labels):
    existing = gh_json(["label", "list", "--limit", "1000", "--json", "name"])
    missing = set(labels) - {label["name"] for label in existing}
    for label in sorted(missing):
        gh_json(["label", "create", label, "--color", "1D76DB"])


def labels_for(row):
    labels = ["module:" + row["module"]]
    if row["status"] in ("in-progress", "review"):
        labels.append("status:" + row["status"])
    return labels


def create(row):
    return write_issue(title=heading(row), body=body(row), labels=labels_for(row))


def set_status(row, status, **fields):
    """Change the status label. Other fields go in the same write."""
    if row["status"] not in ACTIVE:
        raise ValueError(f"{row['id']} is closed")
    labels = [label for label in row["labels"] if label not in ("status:in-progress", "status:review")]
    if status != "open":
        label = "status:" + status
        ensure_labels([label])
        labels.append(label)
    write_issue(f"/{row['number']}", labels=labels, **fields)


def releasable(row):
    """True for a first release, or for a ticket that acceptance returned to work."""
    return row["version"] == "-" or row["status"] == "in-progress"


def older(version, than):
    """True when version is a lower MAJOR.MINOR.PATCH number."""
    return [int(part) for part in version.split(".")] < [int(part) for part in than.split(".")]


def check_released(row, version, ledger_text=""):
    """Check whether a ticket can be marked released against ledger_text.

    Writes nothing. Returns False when the ticket is already in review at version.
    """
    if row["status"] not in ACTIVE:
        raise ValueError(f"{row['id']} is closed")
    superseded = False
    if row["version"] != "-" and row["version"] != version and not releasable(row) and ledger_text:
        records = []
        for match in BLOCK.finditer(ledger_text):
            try:
                record = json.loads(match[1])
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict):
                records.append(record)
        old_marked = any(
            record.get("version") == row["version"]
            and isinstance(record.get("work_ids"), list)
            and row["id"] in record["work_ids"]
            and record.get("not_shipped") is True
            for record in records
        )
        new_supersedes = any(
            record.get("version") == version
            and isinstance(record.get("work_ids"), list)
            and row["id"] in record["work_ids"]
            and not record.get("not_shipped")
            and isinstance(record.get("release"), dict)
            and record["release"].get("supersedes") == row["version"]
            for record in records
        )
        superseded = old_marked and new_supersedes
    if row["version"] != version and not releasable(row) and not superseded:
        raise ValueError(f"{row['id']} already has version {row['version']}")
    if row["version"] == version and row["status"] == "review":
        return False  # a second run after a partial failure: nothing to add
    if row["version"] != "-" and not older(row["version"], version):
        raise ValueError(f"{row['id']} already has version {row['version']}: a returned ticket needs a newer one")
    return True


def released(row, version, commit):
    """Record a release on the issue. Checks come before the first write."""
    ledger = ROOT / "docs/development/deliveries.md"
    ledger_text = ledger.read_text(encoding="utf-8") if ledger.exists() else ""
    if not check_released(row, version, ledger_text):
        return
    path = f"/{row['number']}"
    # The comment comes first. The version and the label go in one write, so a ticket
    # that is in-progress with this version is always one that acceptance returned.
    # A run that failed after the comment posts a second comment on the next run;
    # that duplicate is accepted.
    write_issue(path + "/comments", body=f"released in {version} ({commit})")
    set_status(row, "review", body=body(dict(row, version=version)))


def snapshot_line(row):
    note = "; ".join(row["note"].splitlines())
    return (f"- [{MARK[row['status']]}] **{heading(row)}** — zh: {row['zh']}; "
            f"module: {row['module']}; version: {row['version']}; {note}").rstrip()


def export(rows=None):
    if rows is None:
        rows = read_tickets()
    require_complete(rows)
    stamp = datetime.now().astimezone().isoformat()
    lines = [f"# 快照；以 GitHub issues 為準 {stamp}", FORMAT, ""]
    lines.extend(map(snapshot_line, rows))
    target = ROOT / "TODOS.md"
    # The first line holds the export time. With the same tickets, keep the file,
    # so the nightly run does not change the working tree each day.
    if target.exists() and target.read_text(encoding="utf-8").splitlines()[1:] == lines[1:]:
        return
    with tempfile.NamedTemporaryFile(dir=ROOT, delete=False) as stream:
        temp = Path(stream.name)
    try:
        temp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        temp.chmod(0o644)
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)


def sync_accepted(rows):
    require_complete(rows)
    if len({row["id"] for row in rows}) != len(rows):
        raise ValueError("Duplicate ticket ID")
    # A ticket that acceptance returned has several deliveries. Its acceptance is for the
    # version on the ticket, not for the version that failed.
    completed = {r["id"]: r["closedAt"] for r in rows if r["status"] == "done"}
    versions = {r["id"]: r["version"] for r in rows if r["version"] != "-"}
    count = 0

    def verify(match):
        nonlocal count
        delivery = json.loads(match[1])
        ids = delivery.get("work_ids")
        if (delivery.get("verified_on", False) is not None or not ids
                or not all(completed.get(key) for key in ids)
                or any(versions.get(key, delivery["version"]) != delivery["version"]
                       for key in ids if delivery.get("version"))):
            return match[0]
        latest = max(datetime.fromisoformat(completed[key].replace("Z", "+00:00")) for key in ids)
        count += 1
        return re.sub(r'("verified_on"\s*:\s*)null',
                      lambda m: m[1] + json.dumps(latest.astimezone().date().isoformat()),
                      match[0], count=1)

    updated = BLOCK.sub(verify, LEDGER.read_bytes().decode())
    if count:
        LEDGER.write_bytes(updated.encode())
    export(rows)
    print(f"已更新 {count} 筆交付 / Updated {count} deliveries")


def review_ages(rows):
    dates = {}
    if LEDGER.exists():
        for match in BLOCK.finditer(LEDGER.read_text(encoding="utf-8")):
            delivery = json.loads(match[1])
            if delivery.get("delivered_on"):
                for key in delivery.get("work_ids", []):
                    dates[key] = max(dates.get(key, ""), delivery["delivered_on"])
    for row in rows:
        start = dates.get(row["id"])
        row["age_days"] = (date.today() - date.fromisoformat(start)).days if start else None


def criteria_count(note):
    level = count = 0
    for line in note.splitlines():
        heading = re.match(r"^\s*(#{1,6})\s+(.+)", line)
        if heading:
            depth = len(heading[1])
            if not level or depth <= level:
                level = depth if heading[2].startswith("驗收") else 0
        elif level and re.match(r"^\s*-\s+\[[ xX]\]", line):
            count += 1
    return count


def delivery_writers(row, writer_names):
    names = set()
    if LEDGER.exists():
        for match in BLOCK.finditer(LEDGER.read_text()):
            delivery = json.loads(match[1])
            if row["id"] not in delivery.get("work_ids", []) or delivery.get("version", row["version"]) != row["version"]:
                continue
            for source in (delivery, delivery.get("release", {})):
                for field in ("writer", "writers", "written_by", "changed_in_review_by"):
                    values = source.get(field, [])
                    for value in values if isinstance(values, list) else [values]:
                        if isinstance(value, dict):
                            value = value.get("executor")
                        if not isinstance(value, str):
                            raise ValueError("請指定 PR / Supply --pr")
                        try:
                            names.update(writer_names(value))
                        except ValueError:
                            raise ValueError("交付作者不明，請指定 PR / Unknown delivery writer, supply --pr") from None
    if not names:
        raise ValueError("交付紀錄缺少作者，請指定 PR / Missing delivery writers, supply --pr")
    return names


def accept(row, args):
    if __package__:
        from . import pr_flow
    else:
        import pr_flow

    if row["status"] != "review" or row["version"].strip() in ("", "-"):
        raise ValueError("票須開啟、待驗收且有版本 / Expected open review ticket with version")
    text = args.file.read_text()
    executor, passed, count = pr_flow.parse_form(text, acceptance=True)
    label = pr_flow.form_ticket(text)
    if label and label != row["id"]:
        raise ValueError(f"{label} 驗收票號不符 / Expected Ticket: {row['id']}")
    if count < criteria_count(row["note"]):
        raise ValueError("驗收項目不足 / Too few acceptance items")
    if args.pr is None:
        names = delivery_writers(row, pr_flow.writer_names)
    else:
        try:
            pr = pr_flow.pull(args.pr, row["id"])
            names, _ = pr_flow.writers(args.pr, pr)
        except pr_flow.tickets.TicketsUnreadable as exc:
            raise TicketsUnreadable("PR") from exc
    if executor in names:
        raise ValueError("作者不可驗收 / Writer cannot accept")
    path = f"/{row['number']}"
    write_issue(path + "/comments", body=text)
    if passed is None:
        pending = sum(line.strip().startswith("- [open: ") for line in text.splitlines())
        print(f"已記錄驗收，{pending} 條未判讀", row["id"])
        return
    if not passed:
        set_status(row, "in-progress")
        raise ValueError("驗收未通過，已轉回進行中 / Acceptance failed, moved to in-progress")
    write_issue(path, state="closed", state_reason="completed")
    print("驗收通過，已關票 / Accepted and closed", row["id"])


def run(args):
    rows = read_tickets()
    if args.command == "list":
        if args.require_complete:
            require_complete(rows)
        if args.status:
            rows = [row for row in rows if row["status"] == args.status]
        if args.json:
            if args.status == "review":
                review_ages(rows)
            print(json.dumps(rows, ensure_ascii=False))
        else:
            for row in rows:
                print(snapshot_line(row))
    elif args.command == "show":
        row = lookup(rows, args.ticket)
        if args.json:
            print(json.dumps(row, ensure_ascii=False))
        else:
            print(heading(row), row["status"], row["url"], body(row), sep="\n")
    elif args.command == "new":
        number = max((int(key[4:]) for key in rows.ids), default=0) + 1
        key = f"RIV-{number:03}"
        row = dict(title_fields(f"{key} {args.slug}: {args.title}"), zh=args.zh,
                   module=args.module, version="-", note=args.note, status="open")
        if (not re.fullmatch("[A-Z0-9-]+", args.slug)
                or not re.fullmatch(r"[^\r\n;,]+", args.module)
                or re.search(r"[\r\n]", args.zh + args.title)):
            raise ValueError("Invalid slug, module or zh")
        ensure_labels(labels_for(row))
        create(row)
        print(key, lookup(read_tickets(reported=rows.skipped.values(), created=key), key)["url"])
    elif args.command == "accept":
        accept(lookup(rows, args.ticket), args)
    elif args.command == "set-status":
        row = lookup(rows, args.ticket)
        if row["version"] != "-" and args.status != row["status"]:
            raise ValueError("有版本的票，狀態只由驗收和出版本改變 / "
                             f"{row['id']} has version {row['version']}: only acceptance and a release change its status")
        set_status(row, args.status)
    elif args.command == "mark-released":
        require_complete(rows)
        released(lookup(rows, args.ticket), args.version, args.commit)
        export()
    elif args.command == "export":
        export(rows)
    elif args.command == "sync-accepted":
        sync_accepted(rows)


def main():
    parser = argparse.ArgumentParser(description="管理票 / Manage tickets")
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list")
    listing.add_argument("--require-complete", action="store_true", help="票單不完整時停止")
    listing.add_argument("--status", choices=MARK)
    show = commands.add_parser("show")
    for command in (listing, show):
        command.add_argument("--json", action="store_true")
    show.add_argument("ticket")
    new = commands.add_parser("new")
    for field in ("slug", "title", "zh", "module"):
        new.add_argument("--" + field, required=True)
    new.add_argument("--note", default="")
    acceptance = commands.add_parser("accept")
    acceptance.add_argument("ticket")
    acceptance.add_argument("--file", type=Path, required=True)
    acceptance.add_argument("--pr", type=int)
    status = commands.add_parser("set-status")
    status.add_argument("ticket")
    status.add_argument("status", choices=ACTIVE)
    mark = commands.add_parser("mark-released")
    for field in ("ticket", "version", "commit"):
        mark.add_argument(field)
    commands.add_parser("export")
    commands.add_parser("sync-accepted")
    check = commands.add_parser("check", help="檢查票單資料 / Check issue metadata")
    check.add_argument("--repo")
    check.add_argument("--limit", type=int, default=20)
    output = check.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true")
    output.add_argument("--summary", action="store_true", help=argparse.SUPPRESS)
    try:
        args = parser.parse_args()
        if args.command == "check":
            import issue_check
            return issue_check.run(args, sys.modules[__name__])
        run(args)
    except InvalidForm:
        print("操作停止，請先修正上述票的格式", file=sys.stderr)
        return 1
    except DuplicateTickets as exc:
        print(exc, file=sys.stderr)
        return 2
    except TicketsUnreadable as exc:
        print(f"無法讀取票 / Tickets not readable: {exc}", file=sys.stderr)
        return 2
    except (ValueError, OSError) as exc:
        print(f"操作失敗 / Ticket operation failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
