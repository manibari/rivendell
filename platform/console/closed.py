"""Read all issues closed during the last seven Taipei calendar days."""
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
from zoneinfo import ZoneInfo

from . import github
from .card_facts import add_elapsed
from .gates import timestamp
from .records import parse_comment
from .sources import OK, make_err, parse_iso_timestamp

QUERY = """
query($owner:String!, $name:String!, $since:DateTime!, $after:String) {
  repository(owner:$owner, name:$name) {
    issues(first:100, after:$after, states:[CLOSED], filterBy:{since:$since}) {
      totalCount pageInfo { hasNextPage endCursor }
      nodes {
        number title body url stateReason createdAt closedAt
        subIssues(first:1) { totalCount }
        comments(last:30) { nodes { createdAt body } }
      }
    }
  }
}
"""


def pages(repo, start):
    owner, name = repo.split("/", 1)
    since = start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    args = ["api", "graphql", "-f", "query=" + QUERY, "-f", "owner=" + owner,
            "-f", "name=" + name, "-f", "since=" + since]
    cursors, numbers = set(), set()
    total = cursor = None
    while True:
        proc, status = github._run_gh(args + (["-f", "after=" + cursor] if cursor else []), "結案的票")
        if not status["ok"] or proc.returncode:
            raise ValueError
        data = json.loads(proc.stdout)
        if data.get("errors"):
            raise ValueError
        page = data["data"]["repository"]["issues"]
        if total is None:
            total = page["totalCount"]
        if total != page["totalCount"] or not isinstance(page["nodes"], list):
            raise ValueError
        for node in page["nodes"]:
            if node["number"] in numbers:
                raise ValueError
            numbers.add(node["number"])
            yield node
        info = page["pageInfo"]
        if info["hasNextPage"] is False:
            if len(numbers) != total:
                raise ValueError
            return
        cursor = info["endCursor"]
        if not cursor or cursor in cursors:
            raise ValueError
        cursors.add(cursor)


def read_closed(repo, now, forms):
    today = datetime.fromtimestamp(now, ZoneInfo("Asia/Taipei")).replace(
        hour=0, minute=0, second=0, microsecond=0)
    start = today - timedelta(days=6)
    cards = []
    try:
        for node in pages(repo, start):
            at = parse_iso_timestamp(node["closedAt"])
            if not start.timestamp() <= at <= now:
                continue
            if node["stateReason"] in ("NOT_PLANNED", "DUPLICATE") or node["subIssues"]["totalCount"]:
                continue
            issue = github.issue_fields(node)
            if issue["is_daily_focus"]:
                continue
            history = []
            for comment in node["comments"]["nodes"]:
                if parse_iso_timestamp(comment["createdAt"]) is None:
                    raise ValueError
                record = parse_comment(comment, forms)
                if record:
                    history.append(record)
            cards.append(dict(number=issue["number"], id=issue["id"], url=issue["url"],
                              title=issue["zh"] or issue["title"], closed_at=node["closedAt"],
                              created_at=node["createdAt"], gate=19, history=history))
        cards.sort(key=lambda c: parse_iso_timestamp(c["closed_at"]), reverse=True)
        return cards, dict(OK)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError, OSError):
        return None, make_err("讀不到結案的票")


def join_history(cards, rows, open_ids):
    counts = Counter(c["id"] for c in cards)
    for card in cards:
        ticket = card["id"]
        history = card["history"]
        if counts[ticket] == 1 and ticket not in open_ids:
            history.extend(dict(r) for r in rows.get(ticket, []))
        history.sort(key=timestamp)
        add_elapsed(history, parse_iso_timestamp(card["created_at"]))
