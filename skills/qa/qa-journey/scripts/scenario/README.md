# Flow scenarios

A scenario walks one business flow across roles through the API, one `check()` per step. A failing step names the
ticket that covers the defect, so a rerun after each fix shows which tickets still fail.

Use it for flows that cross roles through approvals (request, approve, convert, pay). Keep the screens covered by the
role-day journeys and the page probes.

```python
import sys; sys.path.insert(0, "/path/to/qa-journey/scripts/scenario")
from scenario import call, check, summary
s, r = call("engineer", "POST", "/api/requests", {...})
check("engineer sends the request", s == 201, s)
summary()
```

Config: `scenario.config.json` next to the script (or `QA_SCENARIO_CONFIG`): `apiBase`, `tokenDir`, `auth`
(`bearer`, or the cookie name). Source case: ChimesERP 2026-11-28 (procure to pay, leave, monthly expense report,
knowledge, offboarding).
