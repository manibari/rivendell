"""Manage tickets backed by GitHub issues."""

import argparse
from collections import Counter
from contextlib import contextmanager
from datetime import date, datetime
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time

if __package__:
    from . import ticket_form
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import ticket_form


ROOT = Path(__file__).resolve().parents[1]
LEDGER = ROOT / "docs/development/deliveries.md"
TITLE = ticket_form.RIVENDELL_TITLE_RE
TITLE_NUMBER = ticket_form.RIVENDELL_NUMBER_RE
BLOCK = re.compile(r"^```json[ \t]*\r?\n(.*?)^```[ \t]*\r?$", re.M | re.S)
HEADER_LINES_RE = re.compile(r"((?:[^\r\n]*(?:\r\n|\r|\n)){2})([^\r\n]*)(\r\n|\r|\n)?(.*)", re.S)
MARK = {"open": " ", "in-progress": "~", "review": "r", "done": "x", "dropped": "-"}
ACTIVE = ("open", "in-progress", "review")
FIELDS = "number,title,body,state,stateReason,labels,closedAt,url"
ISSUES = "repos/{owner}/{repo}/issues"
FORMAT = ("Line format: `- [status] **RIV-NNN SLUG: title** — zh: <中文標題>; "
          "module: <blueprint module>; version: <x.y.z or ->; note`.")


class TicketsUnreadable(Exception):
    pass


class GhTimeoutError(TicketsUnreadable):
    pass


_GH_STATE = threading.local()


@contextmanager
def gh_deadline(timeout: float | None):
    if timeout is None:
        yield
        return
    previous = getattr(_GH_STATE, "deadline", None)
    candidate = time.monotonic() + timeout
    _GH_STATE.deadline = candidate if previous is None else min(previous, candidate)
    try:
        yield
    finally:
        _GH_STATE.deadline = previous


def remaining_deadline():
    deadline = getattr(_GH_STATE, "deadline", None)
    if deadline is None:
        return None
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise GhTimeoutError("network operation timed out")
    return remaining


def gh_json(args: list[str], *, input: str | None = None, timeout: float | None = None):
    effective_timeout = timeout
    try:
        remaining = remaining_deadline()
    except GhTimeoutError:
        raise GhTimeoutError(f"{args[0]} timed out") from None
    if remaining is not None:
        effective_timeout = remaining if effective_timeout is None else min(effective_timeout, remaining)
    run_kwargs = {}
    if effective_timeout is not None:
        run_kwargs["timeout"] = effective_timeout
    try:
        result = subprocess.run([os.environ.get("SK_GH_BIN", "gh"), *args],
                                cwd=ROOT, input=input, text=True, capture_output=True,
                                **run_kwargs)
    except subprocess.TimeoutExpired as exc:
        raise GhTimeoutError(f"{args[0]} timed out") from exc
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
        raise ValueError(ticket_form.RIVENDELL_TITLE_ERROR)
    return dict(zip(("id", "slug", "title"), match.groups()))


class DuplicateTickets(TicketsUnreadable):
    pass


class InvalidForm(ValueError):
    """The reader already printed the issue and reason."""


class TicketRows(list):
    def __init__(self, total=0):
        super().__init__()
        self.total = total
        self.non_tickets = []
        self.skipped = {}
        self.ids = Counter()
        self.max_number = 0
        self.raw_bodies = {}


def next_ticket_number(rows):
    highest = max((int(key[4:]) for key in getattr(rows, "ids", ())), default=0)
    return max(highest, getattr(rows, "max_number", 0)) + 1


def parse_body(text, *, labels=(), default_zh=""):
    return ticket_form.parse_rivendell_body(text, labels=labels, default_zh=default_zh)


def read_tickets(*, reported=(), created=None):
    issues = gh_json(["issue", "list", "--state", "all", "--limit", "1000", "--json", FIELDS])
    if not isinstance(issues, list) or len(issues) >= 1000:
        raise TicketsUnreadable("未判讀：票單格式錯誤或可能遭截斷")
    rows = TicketRows(len(issues))
    for issue in issues:
        try:
            checked = ticket_form.check_github_issue(
                issue, required_fields=("stateReason", "closedAt", "url")
            )
        except ticket_form.IssueShapeError as exc:
            raise TicketsUnreadable(f"未判讀：{exc}") from exc
        assert checked is not None
        title = checked["title"]
        if not ticket_form.is_rivendell_candidate(title):
            rows.non_tickets.append(checked["number"])
            continue
        issue_ref = f"#{checked['number']}"
        prefix = TITLE_NUMBER.match(title.lstrip().upper())
        key = prefix.group(0) if prefix else issue_ref
        if prefix:
            rows.max_number = max(rows.max_number, int(prefix.group(1)))
            rows.ids[key] += 1
        labels = [item["name"] for item in checked["labels"]]
        try:
            fields = title_fields(title)
            zh, module, version, note = parse_body(checked["body"], labels=labels, default_zh=fields["title"])
        except ValueError as exc:
            ref = f"{issue_ref} {key}" if prefix else issue_ref
            message = f"{ref}：{exc}"
            rows.skipped[key] = message
            if message not in reported:
                print(message, file=sys.stderr)
            continue
        status = next((s for s in ("review", "in-progress") if "status:" + s in labels), "open")
        if checked["state"].lower() == "closed":
            status = "done" if (checked["stateReason"] or "").upper() == "COMPLETED" else "dropped"
        rows.raw_bodies[checked["number"]] = checked["body"]
        rows.append(dict(fields, number=checked["number"], url=checked["url"],
                         closedAt=checked["closedAt"], labels=labels, status=status, zh=zh,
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
    if row["slug"].startswith("[") and row["slug"].endswith("]"):
        return "{id} {slug} {title}".format(**row)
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


def validate_new(row):
    title, text, labels = heading(row), body(row), labels_for(row)
    try:
        fields = title_fields(title)
        zh, module, version, note = parse_body(text, labels=labels, default_zh=fields["title"])
        fields.update(zh=zh, module=module, version=version, note=note)
        if any(row[name] != value for name, value in fields.items()):
            raise ValueError("讀回的票單內容與輸入不符")
    except ValueError as exc:
        print(f"未建立票單：{exc}", file=sys.stderr)
        raise ticket_form.FormRejected() from exc
    findings = ticket_form.check_ticket(title, text, labels=labels)
    if ticket_form.has_errors(findings):
        print(ticket_form.format_findings(findings), file=sys.stderr)
        raise ticket_form.FormRejected()


def create(row):
    return write_issue(title=heading(row), body=body(row), labels=labels_for(row))


def read_current_ticket(row):
    rows = read_tickets()
    fresh = lookup(rows, row["id"])
    if "number" in row and fresh["number"] != row["number"]:
        raise ValueError(
            f"{row['id']} 票號對應的 issue 編號已變更（#{row['number']} -> #{fresh['number']}） / "
            f"{row['id']} issue number changed (#{row['number']} -> #{fresh['number']})"
        )
    raw_body = getattr(rows, "raw_bodies", {}).get(fresh["number"])
    return fresh, raw_body


def _tokenize_header_line(line):
    if "<!--" not in line:
        return [("visible", line)]
    last = {len(match[0]): match.start() for match in re.finditer(r"`+", line)}
    tokens = []
    start = 0
    inline = 0
    for token in re.finditer(r"`+|<!--", line):
        if token.start() < start:
            continue
        marker = token[0]
        if marker.startswith("`"):
            size = len(marker)
            if inline == size:
                inline = 0
            elif not inline and last[size] > token.start():
                inline = size
        elif not inline and marker == "<!--":
            if token.start() > start:
                tokens.append(("visible", line[start:token.start()]))
            end = line.find("-->", token.end())
            if end < 0:
                tokens.append(("unclosed_comment", line[token.start():]))
                return tokens
            tokens.append(("comment", line[token.start():end + 3]))
            start = end + 3
    if start < len(line):
        tokens.append(("visible", line[start:]))
    return tokens


def _replace_visible_version(content, version):
    tokens = _tokenize_header_line(content)
    if not tokens or tokens[0][0] != "visible" or not tokens[0][1].startswith("version:"):
        raise ValueError("版本標頭行格式錯誤 / Invalid version header line")
    after_colon = []
    remainder = tokens[0][1][8:]
    if remainder:
        after_colon.append(("visible", remainder))
    after_colon.extend(tokens[1:])

    parts = ["version:"]
    placed = False
    for kind, chunk in after_colon:
        if kind == "unclosed_comment":
            if not placed:
                parts.append(version)
                placed = True
            parts.append(chunk)
        elif kind == "comment":
            parts.append(chunk)
        elif not placed:
            trimmed = chunk.lstrip(" ")
            leading = chunk[:len(chunk) - len(trimmed)]
            parts.append(leading)
            if trimmed:
                parts.append(version)
                placed = True
    if not placed:
        parts.append(version)
    return "".join(parts)


def _read_ticket_body(text, row, *, context):
    try:
        return parse_body(
            text,
            labels=row.get("labels", ()),
            default_zh=row.get("title", ""),
        )
    except ValueError as exc:
        raise ValueError(
            f"{row.get('id', '票單')} {context}：{exc} / "
            f"Ticket body could not be parsed ({context}): {exc}"
        ) from exc


def replace_version_line(raw_body, row, version):
    headerless = False
    if raw_body is None:
        updated = body(dict(row, version=version))
        orig_zh, orig_module, orig_note = row["zh"], row["module"], row.get("note") or ""
    elif not ticket_form.looks_like_rivendell_header(raw_body):
        headerless = True
        orig_zh, orig_module, _, orig_note = _read_ticket_body(
            raw_body, row, context="更新版本前無法解析內文",
        )
        line_ending = "\r\n" if "\r\n" in raw_body else "\n"
        prefix = (
            f"zh: {row['zh']}{line_ending}"
            f"module: {row['module']}{line_ending}"
            f"version: {version}{line_ending}{line_ending}"
        )
        updated = prefix + raw_body
    else:
        orig_zh, orig_module, _, orig_note = _read_ticket_body(
            raw_body, row, context="更新版本前無法解析內文",
        )
        match = HEADER_LINES_RE.fullmatch(raw_body)
        if not match:
            raise ValueError("標頭行數不足，無法更新版本 / Header has fewer than 3 lines")
        before, content, ending, after = match.groups()
        updated = f"{before}{_replace_visible_version(content, version)}{ending or ''}{after}"
    parsed_zh, parsed_module, parsed_version, parsed_note = _read_ticket_body(
        updated, row, context="更新版本後無法解析內文",
    )
    if headerless:
        _, _, _, parsed_note = _read_ticket_body(
            parsed_note, row, context="更新版本後無法解析內文",
        )
    expected_note = orig_note or ""
    actual_note = parsed_note or ""
    if (
        parsed_zh != orig_zh
        or parsed_module != orig_module
        or parsed_zh != row["zh"]
        or parsed_module != row["module"]
        or parsed_version != version
        or actual_note != expected_note
        or actual_note != (row.get("note") or "")
    ):
        raise ValueError(
            f"{row.get('id', '票單')} 更新版本後讀回的欄位與預期不符 / "
            f"Updated ticket body read back unexpected fields "
            f"(zh={parsed_zh!r}, module={parsed_module!r}, version={parsed_version!r})"
        )
    return updated


def _load_release_guard():
    if __package__:
        from . import release_guard
    else:
        import release_guard
    return release_guard


def _read_supersede_ledger(row, version, commit):
    if not needs_supersede_evidence(row, version):
        return ""
    return _load_release_guard().read_supersede_ledger(ROOT, row["id"], row["version"], version, commit)


def _status_labels(row, status):
    labels = [label for label in row.get("labels", ()) if label not in ("status:in-progress", "status:review")]
    if status != "open":
        labels.append("status:" + status)
    return labels


def write_ticket_state(row, status, *, release_version=None, release_commit=None, from_acceptance=False):
    """Read the live issue, check it, build labels and body from this read only, then write."""
    fresh, raw_body = read_current_ticket(row)
    fields = {}
    if release_version is not None:
        ledger_text = _read_supersede_ledger(fresh, release_version, release_commit)
        if not check_released(fresh, release_version, ledger_text):
            return False
        fields["body"] = replace_version_line(raw_body, fresh, release_version)
    elif from_acceptance:
        if fresh["status"] != "review" or fresh["version"].strip() in ("", "-"):
            raise ValueError("票須開啟、待驗收且有版本 / Expected open review ticket with version")
    else:
        if fresh["status"] not in ACTIVE:
            raise ValueError(f"{fresh['id']} is closed")
        if fresh["version"].strip() not in ("", "-") and status != fresh["status"]:
            raise ValueError(
                "有版本的票，狀態只由驗收和出版本改變 / "
                f"{fresh['id']} has version {fresh['version']}: only acceptance and a release change its status"
            )
    if status != "open":
        ensure_labels(["status:" + status])
    labels = _status_labels(fresh, status)
    # GitHub has no conditional write for issues, so a very small gap stays between read and write.
    write_issue(f"/{fresh['number']}", labels=labels, **fields)
    return True


def set_status(row, status, *, from_acceptance=False):
    """Change only the status labels on the current issue."""
    write_ticket_state(row, status, from_acceptance=from_acceptance)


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
        superseded = _load_release_guard().ledger_records_supersede(ledger_text, row["id"], row["version"], version)
    if row["version"] != version and not releasable(row) and not superseded:
        raise ValueError(f"{row['id']} already has version {row['version']}")
    if row["version"] == version and row["status"] == "review":
        return False  # a second run after a partial failure: nothing to add
    if row["version"] != "-" and not older(row["version"], version):
        raise ValueError(f"{row['id']} already has version {row['version']}: a returned ticket needs a newer one")
    return True


def needs_supersede_evidence(row, version):
    return row["status"] in ACTIVE and row["version"] not in ("-", version) and not releasable(row)


def released(row, version, commit):
    """Record a release on the issue. Checks before the comment and re-reads before the last write."""
    fresh, raw_body = read_current_ticket(row)
    ledger_text = _read_supersede_ledger(fresh, version, commit)
    if not check_released(fresh, version, ledger_text):
        return
    replace_version_line(raw_body, fresh, version)
    # The comment comes first, followed by a full re-read and check in write_ticket_state.
    # The version and the label go in one write, so a ticket that is in-progress with this
    # version is always one that acceptance returned. A run that failed after the comment
    # posts a second comment on the next run and repairs the ticket.
    write_issue(f"/{fresh['number']}/comments", body=f"released in {version} ({commit})")
    write_ticket_state(fresh, "review", release_version=version, release_commit=commit)


def mark_released(row, version, commit):
    """Complete a release on a ticket, creating the missing annotated tag first if needed."""
    guard = _load_release_guard()
    fresh, raw_body = read_current_ticket(row)
    old_version = fresh["version"] if needs_supersede_evidence(fresh, version) else None
    if not version or not guard.SEMVER.fullmatch(version):
        raise ValueError(f"{fresh['id']} 版本號無效：{version!r} / {fresh['id']} invalid version {version!r}")
    if old_version is None:
        check_released(fresh, version, "")
    elif not older(old_version, version):
        raise ValueError(f"{fresh['id']} already has version {old_version}")
    replace_version_line(raw_body, fresh, version)

    def validate_before_tag(commit_deliveries):
        if old_version is not None:
            guard.check_old_version_not_in_origin_main(ROOT, fresh["id"], old_version, replacement_version=version)
        check_released(fresh, version, commit_deliveries if old_version is not None else "")

    guard.ensure_release_tag(ROOT, fresh["id"], version, commit, old_version=old_version, before_tag_check=validate_before_tag)
    released(fresh, version, commit)


def snapshot_line(row):
    note = "; ".join(line for line in row["note"].splitlines() if line.strip())
    return (f"- [{MARK[row['status']]}] **{heading(row)}** — zh: {row['zh']}; "
            f"module: {row['module']}; version: {row['version']}; {note}").rstrip()


def export(rows=None):
    if rows is None:
        rows = read_tickets()
    if rows.non_tickets:
        refs = "、".join(f"#{number}" for number in rows.non_tickets)
        print(f"略過非票單共 {len(rows.non_tickets)} 筆：{refs}", file=sys.stderr)
    counted = len(rows) + len(rows.skipped) + len(rows.non_tickets)
    if counted != rows.total:
        raise TicketsUnreadable(f"匯出筆數不符：共收到 {rows.total} 筆，已分類 {counted} 筆")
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
    return ticket_form.count_criteria(note, heading_prefix="驗收")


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
        set_status(row, "in-progress", from_acceptance=True)
        raise ValueError("驗收未通過，已轉回進行中 / Acceptance failed, moved to in-progress")
    write_issue(path, state="closed", state_reason="completed")
    print("驗收通過，已關票 / Accepted and closed", row["id"])


def run(args):
    if args.command == "form":
        print(ticket_form.empty_form(), end="")
        return
    if args.command == "new":
        if __package__:
            from . import tickets_check
        else:
            import tickets_check
        content = tickets_check.prepare_new_body(args)
        rows = read_tickets()
        number = next_ticket_number(rows)
        key = f"RIV-{number:03}"
        row = dict(id=key, slug=args.slug, title=args.title, zh=args.zh,
                   module=args.module, version="-", note=content, status="open")
        validate_new(row)
        ensure_labels(labels_for(row))
        create(row)
        print(key, lookup(read_tickets(reported=rows.skipped.values(), created=key), key)["url"])
        return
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
    elif args.command == "accept":
        accept(lookup(rows, args.ticket), args)
    elif args.command == "set-status":
        set_status(lookup(rows, args.ticket), args.status)
    elif args.command == "mark-released":
        require_complete(rows)
        mark_released(lookup(rows, args.ticket), args.version, args.commit)
        export()
    elif args.command == "export":
        export(rows)
    elif args.command == "sync-accepted":
        sync_accepted(rows)


def _silence_broken_pipe():
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull, sys.stdout.fileno())
        finally:
            os.close(devnull)
    except (AttributeError, io.UnsupportedOperation, OSError):
        pass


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
    commands.add_parser("form", help="印出空白票單格式 / Print empty ticket form")
    new = commands.add_parser("new")
    for field in ("slug", "title", "zh", "module"):
        new.add_argument("--" + field, required=True)
    new.add_argument("--body-file", type=Path)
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
    check = commands.add_parser("check", help="檢查開啟中票單格式 / Check open issue forms")
    check.add_argument("--repo")
    check_output = check.add_mutually_exclusive_group()
    check_output.add_argument("--json", action="store_true")
    check_output.add_argument("--summary", action="store_true", help="只顯示摘要統計表 / Show summary table only")
    try:
        args = parser.parse_args()
        if args.command == "check":
            if __package__:
                from . import tickets_check
            else:
                import tickets_check
            return tickets_check.run(args, sys.modules[__name__])
        run(args)
        sys.stdout.flush()
    except BrokenPipeError:
        _silence_broken_pipe()
        return 0
    except ticket_form.FormRejected:
        return 2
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
