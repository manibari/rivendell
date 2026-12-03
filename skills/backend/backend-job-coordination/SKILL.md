---
name: backend-job-coordination
loop: dev
pdca: plan
description: >
  Rules from Designing Data-Intensive Applications (Kleppmann) for work that runs as many
  jobs: split a schedule into stages joined by data, not by clock time; join the stages with
  a log or a queue; make each stage idempotent so a rerun is safe; guard shared data with a
  single writer, compare-and-set, or a fencing token, not a bare lock.
  TRIGGER when: designing or reviewing scheduled jobs, batch runs, workers, or a queue; two
  jobs, sessions, or lanes that can write the same data; "排程拆分", "排程解耦", "批次重跑",
  "訊息佇列", "分散式鎖", "重複執行", "冪等", "exactly-once", "job 撞在一起".
  SKIP when: one slow request and sync vs job (backend-async-jobs); a service that stalls
  under load (backend-stability-patterns); plist and launchctl mechanics (agent-launchd);
  schema migrations (db-migration).
tags: [backend, jobs, queue, batch, idempotency, locking, consistency]
version: 1.0.0
source: Designing Data-Intensive Applications, 1st ed. (2017), chapters 7 to 12 + rivendell incidents
---

# backend-job-coordination

A schedule is a set of **stages**. Each stage reads an **immutable input** and writes a new
**output**. A stage that runs twice must give the same result (**idempotent**). Data that two
stages can write needs a named guard. These are the leading words of this skill. The owner's
learning series explains them in Traditional Chinese:
`knowledge/content/books/2026-12-03-release-it-ddia-series/` (parts 7 to 10).

## Steps: design or review a set of jobs

1. **Draw the stage graph.** For each stage, write its inputs, its output, and the one writer
   of that output.
   Done when: each output has exactly one writer. Two writers of one output is a design
   finding; give the output to one stage, or split it.
2. **Join the stages by data.** A stage starts when its input exists and is complete (a
   marker file, a row with `status = done`, a new offset), not at a clock time that "is
   normally after" the stage before it.
   Done when: each clock-time start has a written reason, for example "an external source
   publishes at 18:00".
3. **Write the rerun story of each stage.** What happens when it runs twice, and when it stops
   halfway?
   Done when: each stage is idempotent, or the reason it cannot be is written next to it.
4. **Name the guard of each shared datum** (see "Guards").
   Done when: no shared write depends on "they never run at the same time".
5. **Bound each queue and backlog.** Write its maximum and the rule for "full": block the
   producer (back pressure) or drop and count (shed load).
   Done when: no queue grows with no limit.
6. **Record each run** where the dashboard reads it (`agent_runs`): run id, input id or
   offset, output, duration, status, error.
   Done when: a failed run can be found and run again from its record.

## Rules

### Idempotent stages (at-least-once is the normal case)

A worker can stop after the work and before the acknowledgement, so the message comes again.
Exactly-once = at-least-once delivery + idempotent processing.

- Write a temp file, then `os.replace` it to the final name. A reader never sees half a file.
- Upsert by a natural key (`INSERT ... ON CONFLICT DO UPDATE`), not a blind `INSERT`.
- Store the consumed offset in the same transaction as the output.
- For side effects outside the database (mail, a paid API, a deploy), store a request id
  first and skip a request id that is already done.
- Keep the input. Write a new output per run (or per date partition), so a bad run is
  repaired by a rerun, not by hand.

### Pick the queue shape

| Shape | Behavior | Use it for |
|---|---|---|
| Task queue (Celery, RQ, arq, a `jobs` table) | One worker gets each message; acknowledgement and redelivery; order is not kept | Independent tasks |
| Log (Kafka; locally an append-only table or JSONL plus consumer offsets) | Order is kept; each reader has its own offset; a reader can replay from an old offset | Events that several readers derive data from |

On one machine, a SQLite table is a sufficient task queue. Claim a row with one statement, so
two workers cannot claim the same row:

```sql
UPDATE jobs SET status = 'running', locked_until = :now + 300, attempts = attempts + 1
WHERE id = (SELECT id FROM jobs
            WHERE status = 'queued' OR (status = 'running' AND locked_until < :now)
            ORDER BY id LIMIT 1)
RETURNING id, payload;
```

The `locked_until` lease returns a job when its worker stopped. Therefore the job can run
twice, and it must be idempotent.

Precedent of a log consumer: the usage ingester reads each append-only JSONL file from a
stored byte offset, takes complete lines only, and reads again from 0 when the inode changes
(`platform/monitoring/usage/usage_ingest.py`, details in `backend-async-jobs`).

### Guards for shared data (in order of preference)

1. **One writer.** Give the data to one stage or one service; the others send it requests.
   (Aggregate root: `system-design`.)
2. **Atomic statement.** `UPDATE t SET n = n + 1`, a unique index, `INSERT ... ON CONFLICT`.
3. **Compare-and-set.** `UPDATE ... SET ..., version = version + 1 WHERE id = ? AND
   version = ?`; zero rows changed means another writer was first: read again and retry.
   Precedent: `sk dispatch` stores the payload hash at approve, and execute refuses a payload
   that changed.
4. **OS lock on one machine.** `fcntl.flock` on a lock file. The kernel releases it when the
   process stops. A file that only exists (`touch` as a lock) stays after a crash.
5. **Lease with a fencing token** when the lock has an expiry or crosses machines. A holder
   can pause after its lease expires (sleep, swap, GC; this Mac slept 71 min during a run on
   2026-10-14) and then write. Each grant gets a larger number, and the storage refuses a write
   with a number lower than the last one it accepted. A lease with no fencing check does not
   protect the data.

### Transactions

- Read-modify-write in application code loses updates. Use an atomic statement, compare-and-
  set, or `SELECT ... FOR UPDATE` (PostgreSQL).
- Write skew: two transactions check one condition, then each writes a different row (two
  on-call doctors both go off call). Snapshot isolation does not stop it. Use SERIALIZABLE, or
  make the condition a row that both transactions write.
- SQLite has one writer at a time. Set WAL and `busy_timeout`; keep write transactions short;
  use `BEGIN IMMEDIATE` for read-then-write, so the second writer waits at the start and not at
  the commit.

### Time

- Do not order events from different processes by their wall clocks. Use one sequence (an
  autoincrement id, a log offset).
- Use `time.monotonic()` for durations and timeouts; the wall clock can jump.
- A clock-time schedule adds jitter and decides what happens to a missed run. launchd runs a
  missed `StartCalendarInterval` job one time after wake.

## Evidence (owner incidents)

- **2026-11-28, ChimesERP ERP-913, 914, 916.** Three lanes changed the expense pages at the
  same time; 914 took 3 rounds. The guard is "one writer per area": tickets of one area run
  one after another (`agent-code-dispatch`).
- **2026-10-14, a run during sleep.** The Mac slept from 11:53 to 13:04; the watchdog saw a
  2,239 s stall. Any lease or timeout must expect a pause this long.
- **2026-11-30, `/api/tokens`.** A report read every log file again on each request. The fix
  made the logs a consumed log with offsets (`backend-async-jobs`).
