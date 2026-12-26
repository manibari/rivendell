"""Read the weekly counts and the production deployment in one request."""
import json
from datetime import datetime, timezone

from . import github
from .sources import OK, make_err, mask

QUERY = """
query($owner:String!, $name:String!, $opened:String!, $done:String!, $closed:String!) {
  opened: search(type:ISSUE_ADVANCED, query:$opened) { issueCount }
  done: search(type:ISSUE_ADVANCED, query:$done) { issueCount }
  closed: search(type:ISSUE_ADVANCED, query:$closed) { issueCount }
  repository(owner:$owner, name:$name) {
    deployments(first:10, environments:["production"], orderBy:{field:CREATED_AT,direction:DESC}) {
      nodes { state ref { name prefix } }
    }
  }
}
"""


def weekly(repo, now):
    stats = dict(opened_7d=None, done_7d=None, closed_7d=None, live_version=None)
    sources = {"weekly": make_err("讀不到 GitHub 本週統計"),
               "deployment": make_err("讀不到 GitHub 部署紀錄")}
    try:
        owner, name = repo.split("/", 1)
        since = datetime.fromtimestamp(now - 7 * 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        search = f"repo:{repo} is:issue "
        cutoff = since + " -has:sub-issue"
        proc, status = github._run_gh([
            "api", "graphql", "-f", "query=" + QUERY, "-f", "owner=" + owner, "-f", "name=" + name,
            "-f", "opened=" + search + "created:>=" + cutoff,
            "-f", "done=" + search + "is:closed reason:completed closed:>=" + cutoff,
            "-f", "closed=" + search + "is:closed closed:>=" + cutoff,
        ], "本週統計")
        if not status["ok"] or proc.returncode:
            return stats, sources
        payload = json.loads(proc.stdout)
        if payload.get("errors"):
            return stats, sources
        data = payload["data"]
        for key in ("opened", "done", "closed"):
            value = (data.get(key) or {}).get("issueCount")
            if type(value) is int and value >= 0:
                stats[key + "_7d"] = value
        if all(stats[key] is not None for key in ("opened_7d", "done_7d", "closed_7d")):
            sources["weekly"] = dict(OK)
        for deployment in data["repository"]["deployments"]["nodes"]:
            if deployment["state"] == "ACTIVE":
                ref = deployment["ref"]
                if ref and ref["prefix"] == "refs/tags/":
                    stats["live_version"] = mask(ref["name"])
                break
        sources["deployment"] = dict(OK)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        pass
    return stats, sources
