import { expect, test, type Page } from "@playwright/test";
import type { Board, Card } from "../src/lib/console";

const base = "/dev/console/rivendell";
const at = "2026-12-25T02:04:00Z";

function ticket(number: number, gate: number): Card {
  return {
    number, id: "ABC-" + number, title: "整理流程 " + number, zh: "",
    gate, state19: gate === 5 ? "等你" : gate === 7 ? "處理中" : gate === 8 ? "暫緩" : "排隊",
    why: "等待檢查", person: "開發", team: null, model: "模型甲", round19: 2,
    created_at: at, time: { open_minutes: 51, here_minutes: 12, longest: { gate: 3, minutes: 22 } },
    branch: "topic/example", url: "https://github.com/example/demo/issues/" + number,
    pr: { number: 90, branch: "topic/example", url: "https://github.com/example/demo/pull/90" },
  };
}

function fixture(): Board {
  return {
    project: "測試專案", read_at: at, live_version: "v3", main_version: "0.25.0",
    closed: [], opened_7d: 9, done_7d: 4, closed_7d: 6,
    sources: { issues: { ok: true }, cards: { ok: true } },
    cards: Array.from({ length: 18 }, (_, i) => ticket(i + 2, i + 2)),
  };
}

async function route(page: Page, data = fixture()) {
  await page.route("**/api/console/**", async request => {
    const url = new URL(request.request().url());
    if (url.pathname.includes("/missing/")) return request.fulfill({ status: 404 });
    const number = Number(url.pathname.split("/").pop());
    const closed = data.closed?.find(c => c.number === number);
    const card = closed ? { ...closed, gate: 19, open_minutes: 135 } : data.cards.find(c => c.number === number);
    const history = [{ at, gate: 3, who: "審票員", model: "模型乙", result: "pass", note: "五題都過" }];
    if (closed) {
      history.push({ ...history[0], gate: 15, note: "v1.0" }, { ...history[0], gate: 15, note: "v1.1" });
    }
    await request.fulfill({ json: card ? { ...card, history, read_at: at } : data });
  });
}

test("專案、總數、各關和連結", async ({ page }) => {
  const board = fixture();
  await route(page, board);
  await page.goto(base);
  await expect(page.getByRole("link", { name: "主控台" })).toHaveAttribute("href", base);
  const metrics = page.getByLabel("票數");
  await expect(metrics.locator("b")).toHaveText(["18", "1", "4"]);
  await expect(metrics).toContainText("這週多 3 張");
  await expect(metrics).toContainText("線上 v3");
  await expect(page.locator("main header")).toContainText("main 0.25.0");
  await expect(page.locator("main header")).toContainText("線上 v3");
  const gates = page.locator("[data-gate]");
  await expect(gates).toHaveCount(19);
  await expect(gates.first()).toContainText("還沒有紀錄");
  const counts = await gates.locator("a[href*='#g'] > strong").allTextContents();
  expect(counts).toHaveLength(18);
  expect(counts.reduce((n, t) => n + Number(t), 0)).toBe(18);
  await expect(page.locator('[data-gate="5"]')).toHaveClass(/border-status-warn/);
  await expect(page.locator('[data-gate="8"]')).not.toHaveClass(/status-warn/);
  await page.locator('[data-gate="10"] a').first().click();
  await expect(page).toHaveURL(/build#g10$/);
  await expect(page.locator("#g10")).toBeInViewport();
  board.project = "其他專案";
  await page.goto("/dev/console/another");
  await expect(page.getByRole("heading", { name: "其他專案" })).toBeVisible();
  await page.goto("/dev/console/missing");
  await expect(page.getByText("找不到這個專案")).toBeVisible();
});

test("沒有部署時顯示主分支版本", async ({ page }) => {
  const board = fixture();
  board.live_version = null;
  await route(page, board);
  await page.goto(base);
  await expect(page.locator("main header")).toContainText("main 0.25.0");
  await expect(page.getByLabel("票數")).toContainText("main 0.25.0");
  await expect(page.locator("main")).not.toContainText("線上版本沒有紀錄");
  board.main_version = null;
  await page.reload();
  await expect(page.getByLabel("票數")).toContainText("版本沒有紀錄");
});

test("依狀態排序，同狀態先看退回的票，其餘保留原順序", async ({ page }) => {
  const board = fixture();
  const states: Card["state19"][] = ["暫緩", "排隊", "排隊", "卡住", "處理中", "等你", "處理中"];
  board.cards = states.map((state19, i) => ({ ...ticket(10 - i, 6), state19 }));
  board.cards[6].why = "退回重做";
  await route(page, board);
  await page.goto(base);
  const preview = page.locator('[data-gate="6"]');
  await expect(preview.locator('a[href*="/card/"]')).toContainText(["ABC-5", "ABC-4"]);
  const more = preview.getByRole("link", { name: /還有 5 張/ });
  await expect(more).toHaveAccessibleName(/還有 5 張\s*點開看/);
  await more.click();
  const column = page.locator("#g6");
  await expect(column.locator(":scope > p > span")).toHaveText(["在做 2", "在等 2", "卡住 1", "等你 1", "暫緩 1"]);
  await column.getByRole("button", { name: "還有 1 張" }).click();
  const order = ["ABC-5", "ABC-4", "ABC-6", "ABC-7", "ABC-9", "ABC-8", "ABC-10"];
  await expect(column.locator("a")).toContainText(order);
  await page.getByRole("searchbox").fill("整理流程");
  await expect(page.locator('main header a[href*="/card/"]')).toContainText(order.slice(0, 6));
});

test("五個部分、關卡條件與狀態", async ({ page }) => {
  await route(page);
  for (const [slug, number] of [["need", 2], ["prepare", 6], ["build", 10], ["merge", 14], ["live", 16]] as const) {
    await page.goto(base + "/" + slug);
    const column = page.locator("#g" + number);
    for (const name of ["誰做", "過關", "不過", "在做 0", "在等 1"]) {
      await expect(column).toContainText(name);
    }
    await expect(column.locator(":scope > p > span")).toHaveText(["在做 0", "在等 1"]);
    if (number !== 2) await expect(column).toContainText("程式還沒做");
    if (number === 10) await expect(page.locator("#g8")).toContainText("暫緩 1");
    if (number === 2) await expect(page.locator("#g1")).toContainText("還沒有紀錄");
  }
});

test("搜尋、紀錄、連結與追蹤", async ({ page }) => {
  await route(page);
  await page.goto(base);
  const search = page.getByRole("searchbox");
  for (const query of ["ABC-14", "14", "流程 14"]) {
    await search.fill(query);
    await expect(page.locator("header").getByRole("link", { name: /ABC-14/ })).toBeVisible();
  }
  await page.locator("header").getByRole("link", { name: /ABC-14/ }).click();
  const article = page.locator("article");
  await expect(article.locator("ol").first().locator("li")).toHaveCount(19);
  await expect(article.locator("li").first()).toContainText("沒有紀錄");
  await expect(article.locator("li").nth(2)).toContainText(/過了\s*12\/\d+ \d\d:\d\d/);
  await expect(article.locator("li").nth(2)).toContainText("模型乙");
  for (const text of ["第 14 關", "第 2 輪", "等待檢查", "51 分鐘", "12 分鐘", "22 分鐘", "五題都過", "topic/example"]) {
    await expect(article).toContainText(text);
  }
  await expect(article.getByText("GitHub", { exact: true })).toHaveAttribute("href", /issues\/14$/);
  await expect(article.getByText("PR #90")).toHaveAttribute("href", /pull\/90$/);
  await page.getByRole("button", { name: "追蹤這張" }).click();
  await page.getByLabel("專案流程").getByText("總覽").click();
  await expect(page.getByLabel("你在追蹤")).toContainText("ABC-14");
  await page.reload();
  await expect(page.getByLabel("你在追蹤")).toContainText("ABC-14");
});

test("逐條驗收在窄螢幕完整顯示原因與下一步", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 900 });
  const board = fixture();
  const why = "12/24 驗過，3 條判不出來：要看正式站 2、測試站做不出來 1。下一步：有正式站權限的人、準備測試資料的人";
  const card = board.cards.find(c => c.gate === 10)!;
  card.state19 = "卡住";
  card.why = why;
  await route(page, board);
  for (const [path, selector] of [["/build#g10", "#g10"], ["/card/10", "article"]]) {
    await page.goto(base + path);
    const section = page.locator(selector);
    await expect(section).toContainText("卡住");
    const reason = section.getByText(why, { exact: true });
    await expect(reason).toBeVisible();
    expect(await reason.evaluate(el => el.scrollHeight <= el.clientHeight &&
      el.scrollWidth <= el.clientWidth && el.clientHeight > parseFloat(getComputedStyle(el).lineHeight)
    )).toBe(true);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  }
});

test("來源失敗不把缺值當零", async ({ page }) => {
  const board = fixture();
  board.sources.cards.ok = false;
  board.sources.weekly = { ok: false };
  board.done_7d = null;
  board.closed_7d = null;
  await route(page, board);
  await page.goto(base);
  await expect(page.getByText(/讀不到 GitHub 留言/)).toBeVisible();
  await expect(page.getByLabel("票數").locator("b").last()).toHaveText("—");
  await expect(page.getByLabel("票數")).toContainText("讀不到本週變化");
  board.sources.issues.ok = false;
  await page.reload();
  await expect(page.getByText(/讀不到 GitHub 的票/)).toBeVisible();
  await expect(page.getByLabel("票數")).toHaveCount(0);
  await expect(page.locator("[data-gate]")).toHaveCount(0);
});

test("更新失敗保留上次資料", async ({ page }) => {
  const board = fixture();
  await page.clock.install();
  await route(page, board);
  await page.goto(base);
  await expect(page.getByLabel("票數")).toBeVisible();
  board.sources.issues.ok = false;
  await page.clock.fastForward(61000);
  await expect(page.getByText(/更新失敗/)).toBeVisible();
  await expect(page.getByLabel("票數").locator("b").first()).toHaveText("18");
});

test("大量票可在三秒內操作並展開", async ({ page }) => {
  const board = fixture();
  board.cards = Array.from({ length: 900 }, (_, i) => ticket(i + 1, 6));
  await route(page, board);
  await page.goto(base);
  const preview = page.locator('[data-gate="6"]');
  await expect(preview).toContainText("還有 898 張");
  await expect(preview.locator('a[href*="/card/"]')).toHaveCount(2);
  const start = Date.now();
  await page.goto(base + "/prepare");
  const column = page.locator("#g6");
  await expect(column.getByRole("link")).toHaveCount(6);
  await column.getByRole("button", { name: "還有 894 張" }).click();
  expect(Date.now() - start).toBeLessThan(3000);
  await expect(column.locator("a")).toHaveCount(900);
  const lastCard = column.locator("a").last();
  const clickStart = Date.now();
  await lastCard.click();
  await expect(page).toHaveURL(/card\/900$/, { timeout: 1000 });
  await expect(page.locator("article")).toContainText("ABC-900", { timeout: 1000 });
  expect(Date.now() - clickStart).toBeLessThanOrEqual(1000);
});

test("展開的卡片可用鍵盤開啟", async ({ page }) => {
  const board = fixture();
  board.cards = Array.from({ length: 12 }, (_, index) => ticket(index + 1, 6));
  await route(page, board);
  await page.goto(base + "/prepare");
  const column = page.locator("#g6");
  await column.getByRole("button", { name: "還有 6 張" }).click();
  await expect(column.locator("a")).toHaveCount(12);
  await column.locator("a").nth(10).focus();
  await page.keyboard.press("Tab");
  await expect(column.locator("a").last()).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/card\/12$/, { timeout: 1000 });
  await expect(page.locator("article")).toContainText("ABC-12", { timeout: 1000 });
});

for (const width of [375, 768, 1024, 1440]) {
  test(`寬度 ${width} 不會左右捲動`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const board = fixture();
    board.cards[5].title = "長".repeat(120);
    await route(page, board);
    for (const suffix of ["", "/build", "/card/7"]) {
      await page.goto(base + suffix);
      await expect(page.getByLabel("專案流程")).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    }
  });
}

test("沒登入會導向登入頁", async ({ page, context }) => {
  await context.clearCookies();
  const response = await context.request.get("/api/console/rivendell/cards");
  expect(response.status()).toBe(401);
  await page.goto(base);
  await expect(page).toHaveURL(/\/login(?:\?|$)/);
  await expect(page.getByLabel("票數")).toHaveCount(0);
});

function finished(number: number, closed_at: string) {
  const { id, title, url } = ticket(number, 19);
  return { id, title, url, number, closed_at };
}

test.describe("結案的票", () => {
  test.use({ timezoneId: "America/Los_Angeles", viewport: { width: 375, height: 850 } });

  test("台北跨日與一天一百二十張", async ({ page }) => {
    const board = fixture();
    board.closed = Array.from({ length: 120 }, (_, i) =>
      finished(220 - i, new Date(Date.parse("2026-12-24T16:00:00Z") + (119 - i) * 60000).toISOString()));
    board.closed[0].title = "長".repeat(120);
    board.closed.push(finished(100, "2026-12-24T15:59:00Z"));
    await route(page, board);
    await page.goto(base);
    await expect(page.getByLabel("票數").locator("b").first()).toHaveText("18");
    const preview = page.locator('[data-gate="19"]');
    await expect(preview).toContainText("今天結案 120 張");
    await expect(preview.locator('a[href*="/card/"]')).toHaveCount(2);
    await expect(preview.locator("time")).toHaveText(["12/25 01:59 結案", "12/25 01:58 結案"]);
    await preview.getByText("今天還有 118 張").click();
    const column = page.locator("#g19");
    await expect(column.locator("a").first()).toContainText("ABC-19");
    const days = column.locator("section");
    await expect(days.locator("h3")).toHaveText([/今天\s*120 張/, /12\/24\s*1 張/]);
    await expect(days.first().locator("a")).toHaveCount(6);
    await days.first().getByText("還有 114 張").click();
    await expect(days.first().locator("a")).toHaveCount(120);
    await expect(days.first().locator("time").last()).toHaveText("12/25 00:00 結案");
    await expect(days.last().locator("time")).toHaveText("12/24 23:59 結案");
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  });

  test("追蹤和搜尋保留結案的票與紀錄", async ({ page }) => {
    const board = fixture();
    await route(page, board);
    await page.goto(base + "/card/14");
    await page.getByRole("button", { name: "追蹤這張" }).click();
    board.cards = board.cards.filter(c => c.number !== 14);
    board.closed = [finished(14, "2026-12-24T15:59:00Z")];
    await page.goto(base);
    await expect(page.getByLabel("你在追蹤")).toContainText("結案");
    await expect(page.getByText("今天還沒有結案的票")).toBeVisible();
    await expect(page.getByText("看這週結案的")).toBeVisible();
    await page.getByRole("searchbox").fill("ABC-14");
    await page.locator("header").getByRole("link", { name: /ABC-14.*結案/ }).click();
    const article = page.locator("article");
    await expect(article).toContainText("結案了");
    await expect(article.locator("dl dt")).toHaveText(["從開票到結案", "版本"]);
    await expect(article.locator("dl dd")).toHaveText(["2 小時", "v1.1"]);
    await expect(article.getByRole("link", { name: "到 GitHub 看這張票" })).toHaveAttribute("href", board.closed[0].url);
    await expect(article).toContainText("12/24 23:59");
    await expect(article).toContainText("五題都過");
    await expect(article.locator("ol").first().locator("li")).toHaveCount(19);
    await expect(article).not.toContainText(/還在等|在這一關|等待檢查/);
  });

  test("結案讀取失敗只影響第十九關", async ({ page }) => {
    const board = fixture();
    board.cards.pop();
    board.closed = null;
    board.sources.closed = { ok: false };
    await route(page, board);
    await page.goto(base);
    const preview = page.locator('[data-gate="19"]');
    await expect(preview).toContainText("讀不到結案的票");
    await expect(preview).not.toContainText("0");
    await expect(page.locator('[data-gate="7"]')).toContainText("ABC-7");
    await preview.getByRole("link").click();
    await expect(page.locator("#g19")).toContainText("讀不到結案的票");
  });
});

test("從用量頁點選沒有議題編號的票", async ({ page }) => {
  const board = fixture();
  const card = board.cards[0];
  card.id = "ABC-064";
  await route(page, board);
  await page.route("**/api/console/usage", request => request.fulfill({ json: {
    summary: "帳號額度", start: "2026-12-21", today: "2026-12-25", sources: {},
    accounts: [], projects: { rows: [], gemini_usd: 0 },
    tickets: { missing: 0, broken: 0, rows: [
      { id: card.id, href: base + "/card/" + card.id, title: null, gate: null, runs: 1, tokens: 36 },
    ] },
  } }));
  await page.goto("/dev/usage");
  await page.getByRole("link", { name: /ABC-064/ }).click();
  await expect(page.getByRole("heading", { name: /ABC-064/ })).toBeVisible();
  await expect(page.getByRole("link", { name: "到 GitHub 看這張票" })).toHaveAttribute("href", card.url);
});

test("用票號開啟結案的票", async ({ page }) => {
  const board = fixture();
  const card = { ...finished(42, at), id: "ABC-064" };
  board.closed = [card];
  await route(page, board);
  await page.goto(base + "/card/" + card.id);
  await expect(page.getByRole("heading", { name: /ABC-064/ })).toBeVisible();
  await expect(page.getByRole("heading", { name: "結案了" })).toBeVisible();
  await expect(page.getByRole("link", { name: "到 GitHub 看這張票" })).toHaveAttribute("href", card.url);
});

for (const id of ["ABC-999", "ABC-2", "invalid"]) {
  test("未知、重複或格式錯誤的票號不開啟卡片 " + id, async ({ page }) => {
    const board = fixture();
    board.closed = [{ ...finished(42, at), id: "ABC-2" }, { ...finished(43, at), id: "invalid" }];
    await route(page, board);
    await page.goto(base + "/card/" + id);
    await expect(page.getByText("找不到這張票")).toBeVisible();
    await expect(page.locator("article")).toHaveCount(0);
  });
}
