import fs from "node:fs";
import path from "node:path";
import { randomBytes } from "node:crypto";
import { execFileSync } from "node:child_process";
import { request } from "@playwright/test";
import { apiPython, currentRun, resetStore } from "./support/store";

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
  const context = await request.newContext({ baseURL: `http://127.0.0.1:${process.env.E2E_WEB_PORT ?? 3005}` });
  try {
    const response = await context.post("/api/auth/login", { data: { email: "owner@fixture.local", password } });
    if (!response.ok()) throw new Error("E2E fixture 無法登入。 ");
    await context.storageState({ path: path.join(run.root, "storageState.json") });
  } finally {
    await context.dispose();
  }
}
