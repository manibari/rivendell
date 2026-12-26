"""Read the two independent GitHub connections."""
from concurrent.futures import ThreadPoolExecutor
import json
import re

from . import github
from .records import parse_comment
from .sources import OK, make_err, parse_iso_timestamp

FIELDS = {
    "issues": "createdAt closedAt updatedAt labels(first:100){nodes{name} pageInfo{hasNextPage}} "
              "timelineItems(last:10,itemTypes:[CROSS_REFERENCED_EVENT]){nodes{"
              "... on CrossReferencedEvent{source{... on PullRequest{number createdAt headRefName title repository{nameWithOwner}}}}}} "
              "comments(last:30){nodes{createdAt body}}",
    "pullRequests": "title body headRefName isDraft createdAt updatedAt commits(last:30){nodes{commit{"
                    "oid committedDate messageHeadline parents(first:2){totalCount}}}}",
}


def pages(repo, kind):
    owner, name = repo.split("/", 1)
    query = ("query($owner:String!,$name:String!,$after:String){repository(owner:$owner,name:$name){"
             + kind + "(states:OPEN,first:100,after:$after){totalCount pageInfo{hasNextPage endCursor}"
             "nodes{number " + FIELDS[kind] + "}}}}")
    args = ["api", "graphql", "-f", "query=" + query, "-f", "owner=" + owner, "-f", "name=" + name]
    cursors, numbers = set(), set()
    cursor = None
    total = None
    while True:
        proc, status = github._run_gh(args + (["-f", "after=" + cursor] if cursor else []), "關卡紀錄")
        if not status["ok"] or proc.returncode:
            raise ValueError
        data = json.loads(proc.stdout)
        if data.get("errors"):
            raise ValueError
        page = data["data"]["repository"][kind]
        if total is None:
            total = page["totalCount"]
        if total != page["totalCount"] or not isinstance(page["nodes"], list):
            raise ValueError
        for node in page["nodes"]:
            if node["number"] in numbers or parse_iso_timestamp(node["updatedAt"]) is None:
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


def issues(repo, forms):
    result = {}
    for issue in pages(repo, "issues"):
        if issue["labels"]["pageInfo"]["hasNextPage"] or not parse_iso_timestamp(issue["createdAt"]):
            raise ValueError
        if not isinstance(issue["comments"]["nodes"], list):
            raise ValueError
        issue["labels"] = [label["name"] for label in issue["labels"]["nodes"]]
        if not all(isinstance(label, str) for label in issue["labels"]):
            raise ValueError
        history = []
        for comment in issue.pop("comments")["nodes"]:
            if parse_iso_timestamp(comment["createdAt"]) is None:
                raise ValueError
            record = parse_comment(comment, forms)
            if record:
                history.append(record)
        # A mention in another PR does not establish that this card moved.
        issue["previous"] = []
        for event in issue.pop("timelineItems", {}).get("nodes", []):
            source = (event or {}).get("source") or {}
            if source.get("repository", {}).get("nameWithOwner", "").lower() == repo.lower():
                issue["previous"].append(source)
        issue["history"] = history
        result[issue["number"]] = issue
    return result


def pulls(repo):
    result = {}
    candidates = {}
    for pr in pages(repo, "pullRequests"):
        commits = [node["commit"] for node in pr.pop("commits")["nodes"]]
        if not commits or type(pr["isDraft"]) is not bool:
            raise ValueError
        for commit in commits:
            if (parse_iso_timestamp(commit["committedDate"]) is None
                    or not isinstance(commit["messageHeadline"], str)
                    or type(commit["parents"]["totalCount"]) is not int):
                raise ValueError
        pr["commits"] = commits
        ids = re.findall(r"\b[A-Z][A-Z0-9]*-\d+\b", (pr["title"] + " " + pr["headRefName"]).upper())
        ids += re.findall(r"\brefs\s+(#\d+)", pr.pop("body"), re.I)
        for key in set(ids):
            candidates.setdefault(key, []).append(pr)
    for key, items in candidates.items():
        newest = max(items, key=lambda p: p.get("createdAt") or p["updatedAt"])
        result[key] = dict(newest, previous=[p for p in items if p is not newest])
    return result


def read_cards(repo, forms):
    try:
        with ThreadPoolExecutor(2) as pool:
            requests = pool.submit(pulls, repo)
            return (issues(repo, forms), requests.result()), dict(OK)
    except (KeyError, IndexError, TypeError, ValueError, AttributeError, OverflowError):
        return None, make_err("無法完整讀取 GitHub 的票與合併請求")
