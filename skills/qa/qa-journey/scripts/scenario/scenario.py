"""Shared helpers for flow scenario scripts: call the API as a role, check a step, print one summary line.

Config (JSON, path in env QA_SCENARIO_CONFIG or next to the script as scenario.config.json):
  {"apiBase": "http://127.0.0.1:8114", "tokenDir": "/path/to/tokens", "auth": "bearer"}
Each role has a token file <tokenDir>/<role>.token. Tokens are never printed.
"""
import json, os, sys, urllib.request, urllib.error

_results = []


def _config():
    path = os.environ.get("QA_SCENARIO_CONFIG") or os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "scenario.config.json")
    with open(path) as handle:
        return json.load(handle)


_CFG = None


def call(role, method, path, body=None):
    """Return (status, parsed JSON or text). Errors come back as the status and the first 300 characters."""
    global _CFG
    _CFG = _CFG or _config()
    token = open(os.path.join(_CFG["tokenDir"], f"{role}.token")).read().strip()
    headers = {"Content-Type": "application/json"}
    if _CFG.get("auth", "bearer") == "bearer":
        headers["Authorization"] = "Bearer " + token
    else:
        headers["Cookie"] = f"{_CFG['auth']}={token}"
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(_CFG["apiBase"] + path, method=method, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request) as response:
            raw = response.read()
            return response.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()[:300]


def check(name, ok, detail="", ticket=""):
    """Print PASS or FAIL for one step; a failing step names the ticket that covers it."""
    _results.append((name, bool(ok), ticket))
    print(("PASS" if ok else "FAIL"), "|", name, "|", str(detail)[:160], ("| " + ticket) if ticket and not ok else "")
    return bool(ok)


def summary():
    """Print 'passed/total passed; known defects: ...' and exit 1 when a step failed."""
    passed = sum(1 for item in _results if item[1])
    tickets = sorted({item[2] for item in _results if not item[1] and item[2]})
    print(f"\n{passed}/{len(_results)} passed; known defects: " + ", ".join(tickets))
    sys.exit(0 if passed == len(_results) else 1)
