---
name: dev-deploy-gate
loop: dev
pdca: check
description: >
  The gate between a merge and production when nobody watches: checks run on GitHub when
  GitHub starts them, else the same checks run on this Mac; one pass record per commit;
  no push to main and no deploy without it; checks after the deploy; a rollback only when
  it is safe; a scheduled deploy that fails always leaves a log line.
  TRIGGER when: "部署前要測試", "全綠才推", "CI 沒跑", "GitHub Actions 沒跑", "部署後檢查",
  "自動退回", setting up a scheduled deploy, or a deploy script that has no test gate.
  DO NOT TRIGGER when: choosing a platform or writing deploy config (deploy); writing a
  new CI workflow (ci-pipeline); watching a live site by hand after a deploy
  (gstack-canary); the version and changelog gate (spine-versioning).
tags: [deploy, ci, gate, night-shift]
version: 1.1.0
---

# dev-deploy-gate

Part of the night-shift collection (`dev-night-shift`).

## Why

Owner 2026-11-30: 「調整，能在上面跑就跑，沒辦法就在本機」. ChimesERP, found 2026-11-29/30:

- GitHub Actions started no job from 2026-11-05 (billing). Each run failed in 1 to 3 s.
  Nobody saw it for 25 days, and the Playwright suite did not run at all.
- Four batches went to main with 1 to 6 failed tests, while the summary said 「全綠才推」.
- The 00:00 job deployed main with no test result. The deploy checked only `/api/health`
  and the migration head.
- 2026-11-30 00:00: the job failed at `git fetch` in the LaunchAgent command, before the
  script. No log line and no notice.

## Rules

1. **GitHub first.** Ask GitHub for the check runs of the commit:
   `gh api repos/<owner>/<repo>/commits/<sha>/check-runs`. When each required workflow
   passed, write the pass record with `where: github`. When GitHub did not start the jobs
   (a billing or spending-limit annotation, no runner, no run after 15 min), run the same
   steps on this Mac. A test that failed on GitHub is a failure; a local run does not
   replace it.
2. **One pass record per tree.** For example `~/.local/state/<project>/checks/<tree>.json`
   with sha, tree, start, end, and each step with its result and time. Key it by the tree
   hash, so a rebase with the same content keeps it. A release commit that changes only the
   files of the release script uses the record of its parent.
3. **No record, no push to main and no deploy.** The pre-push hook and each deploy
   (scheduled or by hand) read the record. The refusal names the commit and the command
   that makes the record.
4. **One full check at a time on this Mac.** A lock; the second run waits and says so
   (`dev-test-speed`).
5. **Logged-in flows run before the deploy**, as e2e tests of the same commit on test data.
   After the deploy, check production without login: the health answer, the commit that
   production reports equals the deployed commit, the login page and its files load, and
   public routes give no 5xx. Do not add a test account to production for this check.
6. **A rollback only when it is safe.** No migration between the two releases: roll back
   automatically, check again, log, notify. A migration in between: no automatic rollback.
   Old code on a new schema is not tested. Notify with the name of the backup made before
   the switch, and let the owner decide. (ChimesERP `deploy-cloud.sh`: the switch checks
   that the database is at the release's migration head, so a rollback across a migration
   fails there.)
7. **Each step of a scheduled job is in the script that logs.** A step in the LaunchAgent
   command (`git fetch && bash <(...)`) fails with no log line. The job reads its scripts
   from `origin/main`, because the working checkout can be old (ChimesERP ERP-1053 round 1
   failed on that). Retry the network steps, then try a second path (SSH, then HTTPS).
   Write one summary line for each run, also "GitHub did not run the checks", so the
   billing state shows. Keep the plist in the repo with its install command
   (`agent-launchd`).
8. **The morning check reads the logs.** A macOS notice reaches only a person at the Mac,
   and this Mac has no phone channel for scripts yet (Telegram is not configured).
   `dev-night-review` reads the deploy log and the pass records each morning.

9. **Freeze main from the full check to the deploy.** No merge from the start of the full check
   until the deploy ends. The commit that passes is the commit that goes out. Later merges go
   to the next batch. A deploy script that accepts only the tip of `origin/main` makes this
   necessary: one merge after the check makes the pass record useless.
   - The check fails: merge only the fix of that failure, then start again with a new freeze.
   - The deploy is blocked from outside (firewall, login, network): keep the freeze, fix the
     block, and deploy the same commit. Do not start a new check on a newer commit.
   - A freeze that lasts more than 2 hours: tell the owner what blocks it.
   (2026-12-25, ChimesERP: v0.781.105 passed at 14:49, the firewall stopped it at 14:53, and
   merges went on. The new tip v0.781.107 then failed its check. Seven finished tickets waited
   into the evening.)
10. **Test the way to production before the full check starts**: SSH to the host from the
   current IP, the cloud login, and the dry run of the deploy script. A block costs a minute
   here and a full check later.
11. **Small batches.** Start a deploy when a same-day ticket of the owner is merged, or when
   about five pull requests wait. (On 2026-12-25, 17 releases waited for one deploy, so one
   failed test stopped all of them. The number five is Claude's estimate.)
12. **The first failed run names its tests.** The full check prints each failed test ID and its
   first error line, so nobody runs the suite again only to find the name.

Completion of a setup: a push to main without a record is refused; a deploy without a
record is refused and logged; a failed check after a deploy without a migration rolls
back; a failed fetch in the scheduled job writes a log line. Try each case once.

## Reference: ChimesERP

Tickets ERP-1049 to ERP-1053 (opened 2026-11-30), brief
`~/.local/state/chimeserp-qa/1128-main/brief-test-deploy-1130.md`.

- ERP-1053 (v0.292.2): the LaunchAgent runs `bash <(git show origin/main:scripts/ops/nightly-launch.sh)`.
  The launcher fetches (two SSH tries, then HTTPS), logs a failure to `nightly-deploy.log`,
  and notifies. Cause of the 2026-11-30 00:00 failure: the Mac was asleep (lid closed on battery,
  23:29 to 00:31, `pmset -g log`). The job ran in a short dark wake with no network.
- ERP-1049 (v0.292.1): tests hash passwords at cost 4. Full backend suite: 395 s and 350 s.
- When ERP-1050 to 1052 merge, add the full-check script, the pass record path, and the
  post-deploy check here.
