import { expect, test, type Page } from "@playwright/test";
import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { randomBytes } from "node:crypto";
import { once } from "node:events";
import fs from "node:fs";
import path from "node:path";
import { createInterface } from "node:readline";
import { apiPython, repoRoot } from "./support/store";

const port = process.env.E2E_WEB_PORT ?? "3005";
const dash = "http://dash.sk.localhost:" + port;
const term = "http://term.sk.localhost:8008";
const project = "/dev/console/demo";
const password = randomBytes(24).toString("hex");
const email = "owner@example.test";
const cardButton = "跟需求助理談這張票";
let child: ChildProcessWithoutNullStreams;
let api: string;
let home: string;

test.use({ storageState: { cookies: [], origins: [] }, trace: "off" });

test.beforeAll(async () => {
  home = fs.mkdtempSync("/tmp/rv-term-");
  const db = path.join(home, "test.db");
  child = spawn(apiPython, ["-B", path.join(__dirname, "terminal-server.py"), home], {
    cwd: path.join(repoRoot, "apps/dashboard-api"),
    env: {
      ...process.env, HOME: home, LIVE_HOME: home, TEST_PASSWORD: password,
      RV_TERMINAL_PORT: "8008", RV_DASHBOARD_PORT: port, RV_TERMINAL_SCHEME: "http",
      RIVENDELL_JWT_SECRET: randomBytes(32).toString("hex"),
      RIVENDELL_LEGACY_DB_PATH: db, RIVENDELL_DB_PATH: db, RIVENDELL_DB_DIR: home,
    },
  });
  child.stderr.pipe(process.stderr);
  for await (const line of createInterface({ input: child.stdout })) {
    if (/^ready \d+$/.test(line)) {
      api = "http://127.0.0.1:" + line.split(" ")[1];
      return;
    }
  }
  throw new Error("終端機測試服務啟動失敗");
});

test.afterAll(async () => {
  if (child && child.exitCode === null && !child.signalCode) {
    const done = once(child, "exit");
    child.stdin.end();
    await done;
  }
  if (home) fs.rmSync(home, { recursive: true, force: true });
});

test.beforeEach(async ({ page, context }) => {
  const login = await context.request.post(api + "/api/auth/login", { data: { email, password } });
  expect(login.ok()).toBeTruthy();
  const cookie = (await context.cookies(api)).find(c => c.name === "rv_session")!;
  await context.addCookies([{ ...cookie, domain: new URL(dash).hostname }]);

  // Forward dashboard requests to the isolated API. Leave the terminal untouched.
  await page.route("**/api/**", async route => {
    const request = route.request();
    const url = new URL(request.url());
    const at = new Date(0).toISOString();
    const card = {
      number: 7, id: "TEST-7", title: "測試票", gate: 2, state19: "排隊", round19: 1,
      url: "https://github.com/example/demo/issues/7", history: [], read_at: at,
      time: { open_minutes: null, here_minutes: null, longest: null },
    };
    if (url.pathname === "/api/console/demo/cards") {
      return route.fulfill({ json: { project: "demo", cards: [card], closed: [], read_at: at,
        sources: { issues: { ok: true } }, live_version: null, main_version: null } });
    }
    if (url.pathname === "/api/console/demo/cards/7") return route.fulfill({ json: card });
    try {
      const response = await route.fetch({
        url: api + url.pathname + url.search,
        headers: { ...await request.allHeaders(), "x-forwarded-host": url.host },
      });
      await route.fulfill({ response });
    } catch {
      throw new Error("轉送儀表板請求失敗");
    }
  });
});

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

function watchSize(page: Page) {
  let sent = false;
  page.on("websocket", socket => {
    const url = new URL(socket.url());
    if (url.host !== new URL(term).host || !url.pathname.startsWith("/talk/")) return;
    socket.on("framesent", ({ payload }) => {
      if (typeof payload !== "string" || !payload.startsWith("{")) return;
      const data = JSON.parse(payload);
      if (data.t === "s" && data.c > 0 && data.r > 0) sent = true;
    });
  });
  return () => sent;
}

const frame = (page: Page) => page.frameLocator("iframe");
const screen = (page: Page) => frame(page).locator(".xterm-rows");
const bar = (page: Page) => page.locator("section:has(> iframe) [role=status]");
const button = (page: Page, name: string) => page.getByRole("button", { name, exact: true });

async function login(page: Page) {
  await frame(page).getByLabel("電子郵件").fill(email);
  await frame(page).getByLabel("密碼").fill(password);
  await frame(page).getByRole("button", { name: "登入" }).click();
}

async function openCard(page: Page) {
  await page.goto(dash + project + "/card/7");
  await button(page, cardButton).click();
  await login(page);
  await expect(screen(page)).toContainText("fixture-ready", { timeout: 10000 });
}

async function typeLine(page: Page, text: string) {
  const input = frame(page).locator(".xterm-helper-textarea");
  await input.focus();
  await page.keyboard.type(text);
  await page.keyboard.press("Enter");
}

test("票上輸入、收起、接續同一個程式，兩個來源互相隔離", async ({ page, context }) => {
  await openCard(page);
  await typeLine(page, "hello");
  await expect(screen(page)).toContainText("echo-hello");
  expect(await page.locator("iframe").evaluate(el => (el as HTMLIFrameElement).contentDocument === null)).toBe(true);
  expect((await context.cookies(dash)).some(c => c.name === "rv_terminal")).toBe(false);
  expect((await context.cookies(term)).some(c => c.name === "rv_terminal")).toBe(true);
  await page.evaluate(origin => {
    const source = document.querySelector("iframe")!.contentWindow;
    window.dispatchEvent(new MessageEvent("message", { source, origin: location.origin,
      data: { type: "state", state: "ended" } }));
    window.dispatchEvent(new MessageEvent("message", { source: window, origin,
      data: { type: "state", state: "lost" } }));
  }, term);
  await expect(bar(page)).toHaveText("已連線");
  await expect(frame(page).locator("#notice")).toBeHidden();
  await expect(frame(page).locator("#logout")).toBeHidden();
  await expect(frame(page).locator("#copy")).toBeVisible();
  await button(page, "收起").click();
  await expect(page.locator("iframe")).toHaveCount(0);
  await expect(button(page, cardButton)).toBeFocused();
  const sentSize = watchSize(page);
  await button(page, cardButton).click();
  await expect(bar(page)).toBeInViewport();
  await expect.poll(sentSize).toBe(true);
  await expect(screen(page)).toContainText("echo-hello");
  for (const width of [375, 768, 1024, 1440]) {
    await page.setViewportSize({ width, height: 800 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  }
});

test("雙擊只建一筆，兩筆需求各有自己的程式，結束前先確認", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await page.goto(dash + project + "/need");
  const create = button(page, "說新的事");
  const resume = button(page, "接著談");
  await create.dblclick();
  await login(page);
  await expect(screen(page)).toContainText("fixture-ready", { timeout: 10000 });
  await expect(resume).toHaveCount(1);
  await typeLine(page, "first");
  await expect(screen(page)).toContainText("echo-first");
  await create.click();
  await expect(resume).toHaveCount(2);
  await expect(screen(page)).toContainText("fixture-ready", { timeout: 10000 });
  await typeLine(page, "second");
  await expect(screen(page)).toContainText("echo-second");
  await expect(screen(page)).not.toContainText("echo-first");
  await resume.last().click();
  await expect(screen(page)).toContainText("echo-first");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await button(page, "結束").last().click();
  await button(page, "取消").click();
  await expect(resume).toHaveCount(2);
  await button(page, "結束").last().click();
  await button(page, "確認結束").click();
  await expect(page.locator("iframe")).toHaveCount(0);
  await expect(resume).toHaveCount(1);
});

test("儀表板登出後五秒內終止檢視", async ({ page }) => {
  await openCard(page);
  expect(await page.evaluate(async () => (await fetch("/api/auth/logout", { method: "POST" })).ok)).toBe(true);
  await expect(frame(page).locator("#notice")).toContainText("登入已結束", { timeout: 5000 });
  await expect(button(page, "重新開啟對話")).toBeVisible();
});

test("錯誤主機提供同一頁的網址", async ({ page }) => {
  await page.goto(project + "/card/7");
  await button(page, cardButton).click();
  await expect(page.getByText("對話只能在這台電腦上，用 dash.sk.localhost 開啟")).toBeVisible();
  await expect(page.getByText(/第一次要重新登入/)).toBeVisible();
  await expect(page.getByRole("link", { name: /開啟這一頁/ })).toHaveAttribute("href", dash + project + "/card/7");
});

test("重新開啟和新分頁各取一次連結", async ({ page, context }) => {
  let requests = 0;
  page.on("request", request => {
    if (request.url() === dash + "/api/console/terminal/link") requests++;
  });
  await page.goto(dash + project + "/card/7");
  await button(page, cardButton).click();
  await expect(frame(page).getByLabel("電子郵件")).toBeVisible();
  expect(requests).toBe(1);
  const previous = page.frames().find(item => item.parentFrame() === page.mainFrame());
  await button(page, "重新開啟對話").click();
  await expect.poll(() => previous?.isDetached()).toBe(true);
  await login(page);
  await expect(screen(page)).toContainText("fixture-ready", { timeout: 10000 });
  expect(requests).toBe(2);
  const opened = context.waitForEvent("page");
  await button(page, "在新分頁開啟").click();
  const tab = await opened;
  await expect(tab.locator(".xterm-rows")).toContainText("fixture-ready");
  await expect(tab).toHaveTitle("需求助理");
  await expect(tab.locator("#logout")).toBeVisible();
  expect(await tab.evaluate(() => window.opener === null)).toBe(true);
  expect(requests).toBe(3);
  await tab.close();
});

test("程式停止", async ({ page }) => {
  await openCard(page);
  await typeLine(page, "finish");
  await expect(bar(page)).toHaveText("Claude Code 已經停了");
});

test("斷線與伺服器無回應分開顯示", async ({ page }) => {
  await page.routeWebSocket("**/talk/*", ws => {
    const server = ws.connectToServer();
    server.onMessage(data => {
      ws.send(data);
      void ws.close({ code: 4000 });
    });
  });
  await page.goto(dash + project + "/card/7");
  await button(page, cardButton).click();
  await login(page);
  await expect(bar(page)).toHaveText("連線斷了，正在確認 Claude Code 還在不在", { timeout: 10000 });
  await page.route(term + "/review", route => route.abort());
  await expect(bar(page)).toHaveText("連不到這台 Mac，不知道還在不在跑");
});

test("框內不能核准專案", async ({ page }) => {
  const agent = path.join(home, "demo/.claude/agents/drafter.md");
  fs.writeFileSync(agent, "Changed");
  try {
    await page.goto(dash + project + "/card/7");
    await button(page, cardButton).click();
    await login(page);
    await expect(frame(page).getByText("確認專案啟動設定")).toBeVisible();
    await expect(bar(page)).toHaveText("請在新分頁確認專案啟動設定");
    await expect(button(page, "在新分頁確認")).toBeVisible();
    await expect(frame(page).getByRole("link", { name: "在新分頁確認" })).toBeVisible();
    await expect(frame(page).getByRole("heading", { name: "先確認這個專案會自動執行的程式" })).toBeVisible();
    await expect(frame(page).locator("#approve")).toBeHidden();
  } finally {
    fs.writeFileSync(agent, "Fixture");
  }
});

test("畫面外的終端機捲入畫面後顯示文字並送出尺寸", async ({ page }) => {
  await openCard(page);
  await button(page, "收起").click();
  const terminal = page.locator("iframe");
  await expect(terminal).toHaveCount(0);
  // Keep the frame below the fold even when the section scrolls to the top.
  await page.addStyleTag({ content: "section > iframe { margin-top: 150vh }" });
  const sentSize = watchSize(page);
  await button(page, cardButton).click();
  await expect(bar(page)).toHaveText("已連線", { timeout: 10000 });
  await expect(terminal).not.toBeInViewport();
  await terminal.scrollIntoViewIfNeeded();
  await expect(screen(page)).toContainText("fixture-ready", { timeout: 10000 });
  await expect.poll(sentSize).toBe(true);
});
