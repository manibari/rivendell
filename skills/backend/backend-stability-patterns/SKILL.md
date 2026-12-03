---
name: backend-stability-patterns
loop: dev
pdca: plan
description: >
  Stability antipatterns and patterns from Release It! (Nygard, 2nd ed.), applied to this
  fleet: name the antipattern (blocked threads, slow responses, dogpile, self-denial, chain
  reaction, unbalanced capacities, unbounded result sets, force multiplier) and pick the
  pattern that stops it (timeout, circuit breaker, bulkhead, back pressure, shed load,
  governor, steady state, fail fast, let it crash).
  TRIGGER when: a service answers slowly, stops answering, or restarts again and again
  under load ("API 卡住", "畫面一下好一下壞", "執行緒耗盡", "請求塞住"); writing or reviewing
  code at an integration point (HTTP call, subprocess, database, Docker, external API), a
  poll, a retry, or a cache; starting many parallel lanes or containers on one machine;
  "timeout 要設多少", "要不要加重試", "斷路器", "隔離艙", "背壓", "限流".
  SKIP when: one slow request and sync vs job (backend-async-jobs); schedules, queues,
  locks and reruns (backend-job-coordination); a bug with no load or timing part
  (gstack-investigate).
tags: [backend, reliability, stability, timeout, bulkhead, load]
version: 1.0.0
source: Release It! 2nd ed. (2018) + rivendell incidents 2026-10 to 2026-12
---

# backend-stability-patterns

A system fails at its **integration points**: each call out of the process (HTTP, a
subprocess, SQLite, Docker, launchctl). A **slow response** does more damage than a refusal,
because it holds a thread for the full wait. Use the book's names below as the vocabulary of
a diagnosis or a review. The owner's learning series explains each one in Traditional
Chinese: `knowledge/content/books/2026-12-03-release-it-ddia-series/`.

Slow work on the request path is a separate decision (job or sync): see `backend-async-jobs`.

## Branch A: diagnose a service that stalls under load

1. **Measure two paths at the same minute.** Record `uptime` (load), `sysctl vm.swapusage`,
   `ps -o pid,stat,%cpu,rss -p <pid>`, and `curl -w '%{time_total}'` for the slow endpoint
   and for a trivial one (`/api/ping`).
   Done when: you have the time of both paths and the machine load at that minute.
2. **Find where the threads wait.** `sample <pid> 5` (py-spy is not installed). Count the
   threads by the frame they wait in: a lock, a subprocess, the GIL (`_PyEval` against
   `lock_PyThread_acquire_lock`), a socket read, SQLite.
   Done when: you can name what most threads wait for.
3. **Read the request mix.** Count the endpoints in the last few hundred access-log lines.
   Look for one caller that sends again while its previous call is still open.
   Done when: you know the top endpoints by count and whether a poll repeats.
4. **Separate the code from the environment (A/B).** Start the same code from a shell on a
   free port and compare it with the managed service at the same minute.
   Done when: the gap is in the code (both slow) or in the environment (only the managed one
   is slow: launchd priority, memory, another process).
5. **Name each cause.** Give each cause one antipattern name from the table and one pattern.
   Done when: each cause has a name, a fix, and a measurement before the fix.
6. **Soak.** Probe every 20 s for 10 min under the same load.
   Done when: every probe answers inside the target and the watchdog log shows no restart.

A watchdog restart is the "let it crash" half only. Count the restarts; a restart every few
minutes is an alarm that the cause still runs, not a fix.

## Antipattern to pattern

| Antipattern | How it shows in this fleet | Pattern |
|---|---|---|
| Blocked threads | Sync FastAPI routes run in the anyio pool (40 threads). Each waits on `git log`, launchctl or SQLite. The pool fills and `/api/ping` waits too. | Timeout on each wait; single-flight cache; a separate pool or process per dependency (bulkhead) |
| Slow responses | `/api/agents` took 0.4 s alone and 30 s under load; each call held a thread for 30 s. | Timeout shorter than the caller's; fail fast; shed load |
| Chain reaction / cascading failure | One slow route fills the shared pool, then every page that uses the API fails. | Bulkhead; circuit breaker |
| Dogpile / self-denial | A 5 s poll in every tab, sent again while the last call is open; jobs that all start at :00; caches that all expire at once. | In-flight guard; skip when `document.hidden`; jitter; single-flight |
| Unbounded result sets | `/api/tokens` read 31 GB of logs for each request. | Limit, page, time window; incremental ingest (`backend-async-jobs`) |
| Unbalanced capacities | 8 or more executor lanes run pytest on one 48 GB Mac (load 110); the dashboard gets no CPU. | Governor: cap the parallel lanes; back pressure: queue the rest |
| Force multiplier | Automation repeats one bad action fast: a restart loop that hides the cause, a script that stops every container. | Governor: rate limit, a threshold that asks a human, an action log |
| Steady-state failure | Logs, swap, containers, node processes grow with no limit (2,145 node processes in 5 min on 2026-11-02). | Steady state: purge, rotate, cap; `sk maintain` |

## Branch B: review code at an integration point

Check each outbound call in the diff. Done when each one is listed with its timeout, its retry
rule, and what the caller does when it fails.

- **Timeout on every wait**: HTTP connect and read, `subprocess.run(..., timeout=)`, SQLite
  `busy_timeout`, Docker and launchctl calls. The inner timeout is shorter than the outer one.
- **Retry**: a fixed maximum, exponential backoff with jitter, idempotent calls only. One
  layer retries; a retry inside a retry multiplies the load.
- **Circuit breaker** for a dependency that fails in bursts: after N failures, answer at once
  with an error for T seconds, then let one trial call through.
- **Single-flight** when many callers ask for the same data: one build at a time, the others
  wait and share it. House shape (`routes/agents/api.py`, `routes/monitoring/live.py`):

  ```python
  _cache: dict[str, Any] = {}
  _lock = threading.Lock()

  def api_agents() -> dict[str, Any]:
      with _lock:
          if time.monotonic() >= _cache.get("until", 0):
              _cache["value"] = _build_agents()
              _cache["until"] = time.monotonic() + 5
          return _cache["value"]
  ```

  Clear the cache in each handler that changes the state, so the next read shows the change.
- **`async def` does no blocking work** (subprocess, file scan, sync DB, `time.sleep`). It
  stops the event loop for every request. Use `def`, or `run_in_threadpool`. Open case:
  `routes/deployment.py` `api_ports` calls `evaluate()` inside `async def`.
- **A poll** has an in-flight guard, skips while `document.hidden`, polls no faster than the
  server cache TTL, and waits longer after an error:

  ```ts
  const polling = useRef(false);
  if (document.hidden || polling.current) return;
  polling.current = true;
  apiFetch(url).then(apply).finally(() => { polling.current = false; });
  ```
- **Bulkhead**: periodic heavy work runs in a child process at nice 10, not in the API's
  thread pool (precedent: the usage, quota and account loops). A container gets `--cpus` and
  `--memory` limits (trip-atlas-otp ran at 925% CPU and 10.9 GB with none).
- **launchd priority**: a service that a person waits on (dashboard api, web) has
  `ProcessType Interactive`. With no `ProcessType`, launchd applies light resource limits and
  the service starves under load. Batch agents keep the default on purpose. (RIV-042)
- **Bounded buffers**: each queue, list and cache has a maximum and a rule for "full": block
  the producer (back pressure) or drop and count (shed load).
- **Capacity before fan-out**: before you start N lanes, containers or model runs on one
  machine, read load and swap and cap N (governor). One large MPS model at a time, with the
  watermark variables set (global CLAUDE.md).
- **Health probe**: it tests the path users need, it is cheap, and each watchdog restart is
  logged with its reason.

## Evidence (owner incidents)

- **2026-12-02, RIV-041 and RIV-042: dashboard did not load.**
  - Cause 1 (dogpile + blocked threads): the sidebar and the `/ops/agents` page polled
    `/api/agents` every 5 s with no in-flight guard. 269 of 400 requests were that call, and
    the pool filled. Fix 0.6.3: single-flight cache plus the poll guard.
  - Cause 2 (unbalanced capacities): the launchd API had no `ProcessType`. The A/B test gave
    5 s from a shell and more than 60 s from launchd at the same minute. Fix:
    `ProcessType Interactive`. Result: `/api/live` about 2 s at load 66 to 112, and a soak of
    30 out of 30.
- **2026-11-30: a refresher thread held the GIL in the API.** The case is in
  `backend-async-jobs`.
- **2026-11-02: a Next.js dev server made 2,145 node processes (about 80 GB).** The machine
  stopped. Steady state and a governor apply; stop a dev server that is not ready.
- **2026-10-12: Wan 2.2 used 68 GB on a 48 GB machine.** The machine stopped. A governor
  (the MPS watermark) turns that into an error.
