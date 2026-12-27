import { expect, test } from "@playwright/test";

function fixture() {
  const account = { name: "Codex 帳號 A", provider: "codex", reset: 1800000000 as number | null,
    urgent: false, reset_since_read: false, left: 65, rank: 1, pace: null, blocked: false, end: null as number | null };
  return {
    summary: "1 個帳號快用完", start: "2026-12-21", today: "2026-12-27", sources: {},
    accounts: [{ ...account, name: "Codex 帳號 B", left: 8, urgent: true, rank: 2, end: 1799990000 },
      account, { ...account, name: "Claude 帳號 1", provider: "claude", left: null }],
    projects: { rows: [{ name: "demo".repeat(20), total: 20, claude: 5, codex: 6, gemini: 7, other: 2 }],
      gemini_usd: 0 },
    tickets: { rows: Array.from({ length: 12 }, (_, i) => ({
      id: "ABC-" + i, href: "/dev/console/demo/card/" + (i + 1), title: "整理流程", gate: 7,
      runs: 2, tokens: i ? null : 36,
    })), missing: 1, broken: 0, unsplit: 0 },
  };
}

for (const width of [375, 768, 1024, 1440]) {
  test("用量與票卡 " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.route("**/api/console/usage", r => r.fulfill({ json: fixture() }));
    await page.goto("/dev/usage");
    await expect(page.getByText("Codex 帳號 B 只剩 8%")).toBeVisible();
    await expect(page.getByText("建議改用 Codex 帳號 A，還有 65%")).toBeVisible();
    await expect(page.getByText("讀不到", { exact: true })).toBeVisible();
    await expect(page.getByText("其他", { exact: true })).toBeVisible();
    await expect(page.getByText(
      "不含 Claude 自己的對話。另有 1 次派工沒有寫票號，沒算在上面。",
      { exact: true },
    )).toBeVisible();
    const links = page.getByRole("link", { name: /ABC-/ });
    await expect(links).toHaveCount(4);
    await expect(links.first()).toHaveAttribute("href", "/dev/console/demo/card/1");
    await page.getByRole("button", { name: "看更多" }).click();
    await expect(links).toHaveCount(12);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  });
}

for (const [usd, expected] of [[1849.6, "US$1,850"], [9.896, "US$9.90"]] as const) {
  test("Gemini 這週照價目表約 " + expected, async ({ page }) => {
    const data = fixture();
    data.projects.gemini_usd = usd;
    await page.route("**/api/console/usage", r => r.fulfill({ json: data }));
    await page.goto("/dev/usage");
    await expect(page.getByText(
      "只計輸入和輸出，不另加快取。Claude 和 Codex 是訂閱制，只看額度。Gemini 沒有上限，這週照價目表約 " + expected,
      { exact: true },
    )).toBeVisible();
  });
}

test("額度都夠", async ({ page }) => {
  const data = fixture();
  data.accounts = [data.accounts[1]];
  data.summary = "額度都夠";
  await page.route("**/api/console/usage", r => r.fulfill({ json: data }));
  await page.goto("/dev/usage");
  await expect(page.getByRole("heading", { level: 1, name: "額度都夠" })).toBeVisible();
  await expect(page.locator('section [class*="status-warn"]')).toHaveCount(0);
});

test("台北日期與非緊急的用完時間", async ({ page }) => {
  await page.clock.setFixedTime(new Date("2026-12-27T06:33:00+08:00"));
  const data = fixture();
  const account = data.accounts[1];
  const seconds = (date: string) => Date.parse(date + "+08:00") / 1000;
  data.summary = "目前沒有帳號快用完";
  data.accounts = [
    { ...account, left: 87, end: seconds("2027-01-01T06:33:00"), reset: seconds("2027-01-03T06:33:00") },
    { ...account, name: "Codex 帳號 B", reset: seconds("2026-12-27T22:00:00") },
    { ...account, name: "Codex 帳號 C", reset: seconds("2026-12-28T03:00:00") },
  ];
  await page.route("**/api/console/usage", r => r.fulfill({ json: data }));
  await page.goto("/dev/usage");
  await expect(page.getByRole("heading", { level: 1, name: data.summary })).toBeVisible();
  await expect(page.getByText("照現在的速度，1/1（週五）06:33 用完")).toBeVisible();
  for (const time of ["今天 22:00", "明天 03:00", "1/3（週日）06:33"]) {
    await expect(page.getByText(time + " 重置")).toBeVisible();
  }
  await expect(page.getByText("先處理這件")).toHaveCount(0);
  await expect(page.locator('section [class*="status-warn"]')).toHaveCount(0);
});

test("已重置的帳號與未計入的派工", async ({ page }) => {
  const data = fixture();
  data.accounts = [{ ...data.accounts[1], reset: null, reset_since_read: true, left: 100 }];
  data.summary = "額度都夠";
  data.tickets.unsplit = 2;
  await page.route("**/api/console/usage", r => r.fulfill({ json: data }));
  await page.goto("/dev/usage");
  await expect(page.getByText("已重置，還沒開始用")).toBeVisible();
  await expect(page.getByText("另有 1 次派工沒有寫票號，沒算在上面。")).toBeVisible();
  await expect(page.getByText("另有 2 次派工只有 token 總數，無法扣除快取，沒算在上面。")).toBeVisible();
});
