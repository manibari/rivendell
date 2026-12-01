import fs from "node:fs";
import path from "node:path";
import { randomBytes } from "node:crypto";
import { execFileSync } from "node:child_process";
import { request } from "@playwright/test";
import { apiPython, currentRun, resetStore } from "./support/store";

export function seedLiveHome(home: string): void {
  const claude = path.join(home, ".claude");
  const repo = path.join(home, "live-project");
  const runs = path.join(home, ".local", "state", "sk", "code-runs");
  const sessionIds = ["12345678-aaaa-4bbb-8ccc-123456789abc", "87654321-aaaa-4bbb-8ccc-123456789abc"];
  fs.mkdirSync(repo, { recursive: true });
  execFileSync("git", ["init", "-q", repo], { stdio: "pipe" });
  fs.writeFileSync(path.join(repo, "README.md"), "Live fixture\n");
  execFileSync("git", ["-C", repo, "add", "README.md"], { stdio: "pipe" });
  execFileSync("git", ["-C", repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@local",
    "commit", "-qm", "Fixture"], { stdio: "pipe" });
  fs.mkdirSync(path.join(claude, "sessions"), { recursive: true });
  const transcripts = path.join(claude, "projects", repo.replaceAll("/", "-").replaceAll(".", "-"));
  fs.mkdirSync(transcripts, { recursive: true });
  fs.writeFileSync(path.join(claude, "projects.json"), JSON.stringify({ "測試專案": { repo } }));
  sessionIds.forEach((sessionId, index) => {
    fs.writeFileSync(path.join(claude, "sessions", `${index + 1}.json`), JSON.stringify({
      pid: 1, sessionId, cwd: repo, name: index === 0 ? "開發工作" : "待命工作",
      status: index === 0 ? "busy" : "idle", kind: "local",
      updatedAt: Date.now(), statusUpdatedAt: Date.now(),
    }));
    fs.writeFileSync(path.join(transcripts, `${sessionId}.jsonl`), "");
  });
  fs.mkdirSync(runs, { recursive: true });
  const stamp = new Date().toISOString().replace(/[-:]/g, "").slice(0, 15).replace("T", "-");
  for (const [ticket, state] of [["running-task", "running"], ["done-task", "done"],
    ["failed-task", "failed"]] as const) {
    const folder = path.join(runs, `${stamp}-codex-${ticket}`);
    fs.mkdirSync(folder);
    fs.writeFileSync(path.join(folder, "run.json"), JSON.stringify({
      pid: state === "running" ? 1 : 0, executor: "codex", worktree: repo,
      started_at: new Date().toISOString(), session_id: sessionIds[0],
    }));
    fs.writeFileSync(path.join(folder, "events.jsonl"), '{"type":"task_started"}\n');
    if (state !== "running") fs.writeFileSync(path.join(folder, "summary.json"),
      JSON.stringify({ exit: state === "done" ? 0 : 1, error: state === "failed" ? "fixture error" : null }));
  }
}

export default async function globalSetup(): Promise<void> {
  const run = currentRun();
  if (!fs.existsSync(run.home) || !fs.existsSync(run.database)) {
    throw new Error("E2E fixture 尚未建立。");
  }
  const password = randomBytes(32).toString("base64url");
  execFileSync(apiPython, ["-c", "import bcrypt, os, pathlib, sys; pathlib.Path(sys.argv[1]).write_text(bcrypt.hashpw(os.environ['E2E_PASSWORD'].encode(), bcrypt.gensalt(rounds=12)).decode())", path.join(run.root, "auth-hash")], {
    env: { ...process.env, E2E_PASSWORD: password }, stdio: "pipe",
  });
  resetStore();
  seedLiveHome(run.home);
  const context = await request.newContext({ baseURL: `http://127.0.0.1:${process.env.E2E_WEB_PORT ?? 3005}` });
  try {
    const response = await context.post("/api/auth/login", { data: { email: "owner@fixture.local", password } });
    if (!response.ok()) throw new Error("E2E fixture 無法登入。 ");
    await context.storageState({ path: path.join(run.root, "storageState.json") });
  } finally {
    await context.dispose();
  }
}
