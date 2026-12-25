---
name: dev-test-speed
loop: dev
pdca: act
description: >
  Make a slow test suite fast before you drop tests or add machines: measure setup time
  against call time, fix the usual setup costs, run one full suite at a time on a shared
  Mac, and keep SQL behavior tests on the real database engine.
  TRIGGER when: "測試很慢", "卡在測試", "全套要跑很久", "test suite is slow", a full suite
  or an area run takes minutes in a dispatch review, or several sessions run suites at
  the same time.
  DO NOT TRIGGER when: writing new tests (qa-testing); a failing or flaky test
  (gstack-investigate); finding low-value tests to delete (gstack-test-audit).
tags: [testing, performance, night-shift]
version: 1.0.0
---

# dev-test-speed

Part of the night-shift collection (`dev-night-shift`).

## Why

Owner 2026-11-30: 「現在的開發速度很快，但似乎都一直卡在測試端」. ChimesERP, 2026-11-28
and 11-29: the backend suite (4,420 tests, 18 cores) took 5 to 6.5 min and ran 17 times in
24 h. Area runs with `-k` took 3 to 7 min, almost as long. 90% of the test time was setup.

## Steps

### 1. Measure one file

Pick a file with typical tests. Run it alone, with no other suite on the Mac.

```bash
pytest -q -p no:cacheprovider tests/test_x.py --durations=0 > durations.txt
python3 - durations.txt <<'EOF'
import re, sys
tot = {"setup": [0, 0.0], "call": [0, 0.0], "teardown": [0, 0.0]}
for line in open(sys.argv[1]):
    m = re.match(r"([\d.]+)s (setup|call|teardown) ", line)
    if m:
        tot[m.group(2)][0] += 1
        tot[m.group(2)][1] += float(m.group(1))
for k, (n, s) in tot.items():
    print(f"{k}: {n} items, {s:.1f} s, {s / max(n, 1):.3f} s each")
EOF
```

Vitest prints the same split in its summary line (`setup`, `collect`, `tests`).

Completion: setup, call and teardown totals and the time of each test. When setup is less
than call, the time is in the tests themselves; this skill does not apply.

### 2. Find the setup cost

Check in this order. The first items are the cheapest to fix.

1. Password hashing at the production cost in a fixture. bcrypt cost 12 takes about 0.22 s
   for each hash. Fix: in the test session only, use cost 4, or hash once and reuse the
   hash. Production code stays the same. (ChimesERP: five hashes for each test, 1.1 s of
   the 1.24 s setup. `tests/test_rbac.py`: 106 s, and 32 s with cost 4.)
2. A schema for each test (`create_all` and `drop_all`, or migrations). Fix: make the schema
   once per worker. Isolate each test with a rollback (outer transaction and SAVEPOINT) or
   by deleting the rows in reverse FK order. (ChimesERP: 116 tables for each test, about
   0.4 s.)
3. App startup or a large seed for each test. Fix: a session-scoped fixture, and a seed that
   the tests read and do not change.
4. Real waits: `sleep`, retry backoff, network timeouts. Fix: a fake clock, or short timeouts
   in the test settings.

Try a fix with a temporary plugin before you write a ticket. The repo does not change:

```bash
mkdir -p "$SCRATCH/plug" && cat > "$SCRATCH/plug/fastbcrypt.py" <<'EOF'
import bcrypt
_orig = bcrypt.gensalt
bcrypt.gensalt = lambda rounds=4, prefix=b"2b": _orig(4, prefix)
EOF
PYTHONPATH="$SCRATCH/plug" pytest -q -p no:cacheprovider -p fastbcrypt tests/test_x.py
```

Completion: the time of the same file before and after each fix that you tried.

### 3. Run one full suite at a time

- A full suite with `-n auto` uses every core. Two suites at the same time make both slow.
  (ChimesERP 11-29: 12 tests took 222 s while two other suites ran.)
- Use the repo's full-check script with its lock (`dev-deploy-gate`). The second run waits.
- `-k` collects every test file before it selects. When setup is fast, the full suite often
  costs little more than an area run. Use one full run for a batch of merged tickets.
- Do not start an executor round in a worktree while a suite reads it
  (`agent-code-dispatch`, step 3).

### 4. Write the ticket

Give the fix to an executor with `agent-code-dispatch`. Review item 2 rejects a change to
conftest or fixtures, so the brief says that the ticket changes them on purpose.
Acceptance: the full suite passes, and the report gives the time before and after.

## A fast database that is not the real one

A suite that runs on SQLite while production is PostgreSQL does not test SQL behavior:
JSON and array operators, LIKE on a JSON column, case rules, locks, constraints, schemas,
and time zones.

Rule: a test of SQL behavior runs on the real database engine.

1. Mark SQL-behavior tests with a marker or a file suffix such as `_pg`. Run them in CI
   and in the full check, and keep the rest on the fast database.
2. Run each migration up, down, and up on the real engine.
3. When a defect comes from an engine difference, add a test on the real engine for it,
   and search for the same pattern in other queries.

Chimes-ERP, 2026-12-24 study: the backend tests use `sqlite+aiosqlite:///:memory:` by
default (`backend/tests/conftest.py`), and 3 test files run on PostgreSQL in the backend CI
(`test_audit_append_only_pg.py`, `test_approval_append_only_pg.py`,
`test_reference_data_pg.py`), after the Alembic up, check, down, up steps. ERP-2041: a
LIKE on a JSON column passed on SQLite and gave a 500 on the real site.
