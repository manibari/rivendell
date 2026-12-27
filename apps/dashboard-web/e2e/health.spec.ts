import { expect, test, type Page } from "@playwright/test";
import type { HealthPayload } from "../src/components/console/HealthTypes";

const READ_AT = "2026-12-27T04:00:00Z";

function makeSeries(startValue: number, step: number) {
  const startTs = Math.floor(Date.parse("2026-12-26T04:00:00Z") / 1000);
  return Array.from({ length: 12 }, (_, idx) => ({
    ts: startTs + idx * 7200,
    value: Number((startValue + idx * step).toFixed(1)),
  }));
}

function baseFixture(): HealthPayload {
  return {
    read_at: READ_AT,
    over_limit_count: 0,
    first: {
      status: "normal",
      over_limit: false,
      metric: null,
      title: "都正常",
      summary: "磁碟、記憶體與溫度都在警戒值以內。",
      href: "/ops/health/sensors",
      action_label: "看系統監控",
    },
    metrics: {
      disk: {
        label: "磁碟",
        status: "normal",
        value: 62,
        unit: "%",
        detail: "剩 190.0 GiB，共 500.0 GiB",
        limit: 90,
        critical_limit: 95,
        limit_label: "警戒 90%，危險 95%",
        href: "/ops/health/disk",
        series: makeSeries(60, 0.2),
      },
      memory: {
        label: "記憶體",
        status: "normal",
        value: 42.0,
        unit: "%",
        detail: "可用 20.2 / 48.0 GiB",
        limit: null,
        critical_limit: null,
        limit_label: null,
        href: "/ops/health/sensors",
        series: makeSeries(45, -0.2),
      },
      temperature: {
        label: "溫度",
        status: "normal",
        value: 68.0,
        avg: 61.5,
        max: 68.0,
        group_label: "CPU 核心",
        unit: "°C",
        detail: "CPU 核心平均 61.5°C，最高 68.0°C",
        limit: 85,
        critical_limit: 95,
        limit_label: "警戒 85°C，危險 95°C",
        href: "/ops/health/sensors",
        series: makeSeries(58, 0.8),
      },
    },
    history: { hours: 24, status: "ok", collector_running: true },
    errors: [],
    sources: {
      sensors: { ok: true, reason: "" },
      history: { ok: true, reason: "" },
      errors: { ok: true, reason: "" },
      crashes: { ok: true, reason: "" },
    },
  };
}

async function mockHealth(page: Page, payload: HealthPayload) {
  await page.route("**/api/console/health", async (route) => {
    await route.fulfill({ json: payload });
  });
}

test("都正常時沒有橘色，三張卡和錯誤區都有對應連結，無各專案正式站", async ({ page }) => {
  await mockHealth(page, baseFixture());
  await page.goto("/dev/health");

  await expect(page.getByRole("link", { name: "健康" })).toHaveAttribute("href", "/dev/health");
  const focus = page.getByLabel("先處理哪一件");
  await expect(focus).toContainText("都正常");
  await expect(focus).toHaveAttribute("data-over-limit", "false");
  await expect(focus).not.toHaveClass(/border-status-warn/);

  await expect(page.locator('[data-metric="disk"]')).toHaveAttribute("href", "/ops/health/disk");
  await expect(page.locator('[data-metric="memory"]')).toHaveAttribute("href", "/ops/health/sensors");
  await expect(page.locator('[data-metric="temperature"]')).toHaveAttribute("href", "/ops/health/sensors");
  await expect(page.getByLabel("最近 7 天的當機與錯誤")).toContainText("沒有");
  await expect(page.locator("main")).not.toContainText("各專案正式站");
});

function warningFixture(): HealthPayload {
  const data = baseFixture();
  data.over_limit_count = 1;
  data.first = {
    status: "warn",
    over_limit: true,
    metric: "temperature",
    title: "溫度 88°C，偏高",
    summary: "CPU 核心最高溫 88.0°C，超過警戒值 85°C，請檢查高負載程式或散熱。",
    href: "/ops/health/sensors",
    action_label: "看系統監控",
  };
  data.metrics.temperature.status = "warn";
  data.metrics.temperature.value = 88.0;
  data.metrics.temperature.max = 88.0;
  data.metrics.temperature.detail = "CPU 核心平均 78.0°C，最高 88.0°C";
  return data;
}

test("一項超標時寬螢幕右側兩卡與面板對齊，平板改排下方，四種寬度都不左右捲動", async ({ page }) => {
  await mockHealth(page, warningFixture());
  await page.goto("/dev/health");
  const focus = page.getByLabel("先處理哪一件");
  const cards = page.getByLabel("硬體狀態").getByRole("link");
  await expect(focus).toBeVisible();
  await expect(cards).toHaveCount(2);
  await page.evaluate(async () => {
    await document.fonts.ready;
  });

  for (const width of [375, 768, 1024, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    const overflow = await page.evaluate(() =>
      [document.documentElement, document.querySelector("main")!].map(
        (element) => element.scrollWidth - element.clientWidth,
      ),
    );
    expect(overflow, `width ${width}`).toEqual([0, 0]);

    const [panel, first, second] = await Promise.all(
      [focus, cards.first(), cards.last()].map((item) =>
        item.evaluate((element) => element.getBoundingClientRect().toJSON()),
      ),
    );
    if (width === 1024) {
      for (const container of [focus, cards.first(), cards.last()]) {
        const chart = await container.getByRole("img").evaluate((svg) => svg.getBoundingClientRect().top);
        const textBottom = await container.locator("h2, p").evaluateAll((nodes) =>
          Math.max(...nodes.map((node) => node.getBoundingClientRect().bottom)),
        );
        expect(chart).toBeGreaterThanOrEqual(textBottom);
        expect(await container.evaluate((node) => node.scrollWidth <= node.clientWidth)).toBe(true);
      }
    }
    if (width >= 1024) {
      expect(first.left).toBeGreaterThanOrEqual(panel.right);
      expect(second.left).toBeGreaterThanOrEqual(panel.right);
      expect(second.top).toBeGreaterThanOrEqual(first.bottom);
      expect(Math.abs(first.top - panel.top)).toBeLessThanOrEqual(2);
      expect(Math.abs(second.bottom - panel.bottom)).toBeLessThanOrEqual(2);
    } else {
      expect(first.top).toBeGreaterThanOrEqual(panel.bottom);
      expect(second.top).toBeGreaterThanOrEqual(panel.bottom);
      if (width === 768) expect(second.left).toBeGreaterThanOrEqual(first.right);
      else expect(second.top).toBeGreaterThanOrEqual(first.bottom);
    }
  }
});

test("超過警戒值時深色框無橘邊，面板項目的卡片不重複顯示，並顯示當機與看更多", async ({ page }) => {
  const data = warningFixture();
  data.errors = [
    {
      kind: "jetsam",
      name: "當時最佔記憶體的是 虛擬機（Docker）",
      at: "2026-12-27T03:00:00Z",
      reason: "記憶體不足，系統關掉了 3 個程式",
      href: "/ops/health/sensors",
    },
    {
      kind: "panic",
      name: "",
      at: "2026-12-27T02:30:00Z",
      reason: "電腦當機重開",
      href: "/ops/health/sensors",
    },
    {
      kind: "error",
      name: "metrics-error.log",
      at: "2026-12-27T02:15:00Z",
      reason: "database is locked",
      href: "/ops/health/errors",
    },
    {
      kind: "error",
      name: "sync-error.log",
      at: "2026-12-26T10:00:00Z",
      reason: "timeout waiting for lock",
      href: "/ops/health/errors",
    },
    {
      kind: "error",
      name: "runner-error.log",
      at: "2026-12-25T10:00:00Z",
      reason: "worker exited unexpectedly",
      href: "/ops/health/errors",
    },
    {
      kind: "error",
      name: "older-error.log",
      at: "2026-12-24T10:00:00Z",
      reason: "sixth event hidden until expanded",
      href: "/ops/health/errors",
    },
  ];
  await mockHealth(page, data);
  await page.goto("/dev/health");

  await expect(page.getByRole("heading", { name: "1 件要處理" })).toBeVisible();
  const focus = page.getByLabel("先處理哪一件");
  await expect(focus).toHaveAttribute("data-over-limit", "true");
  await expect(focus).not.toHaveClass(/border-status-warn/);
  await expect(focus).toContainText("先處理這件");
  await expect(focus).toContainText("溫度 88°C，偏高");
  await expect(focus).toContainText("CPU 核心平均 78.0°C，最高 88.0°C");
  await expect(focus).toContainText("虛線是警戒 85°C，危險 95°C");
  await expect(focus.locator("svg")).toHaveCount(1);
  await expect(focus.getByRole("link", { name: "看系統監控" })).toHaveAttribute("href", "/ops/health/sensors");

  await expect(page.locator('[data-metric="temperature"]')).toHaveCount(0);
  await expect(page.locator("[data-metric]")).toHaveCount(2);
  await expect(page.locator('[data-metric="disk"] svg')).toHaveCount(1);
  await expect(page.locator('[data-metric="disk"]')).toContainText("虛線是警戒 90%，危險 95%");
  await expect(page.locator('[data-metric="memory"] svg')).toHaveCount(1);

  const errorsSection = page.getByLabel("最近 7 天的當機與錯誤");
  const rows = errorsSection.locator("ul li a");
  await expect(rows).toHaveCount(5);
  await expect(rows.first()).toContainText("記憶體不足，系統關掉了 3 個程式");
  await expect(rows.first()).toContainText("當時最佔記憶體的是 虛擬機（Docker）");
  await expect(rows.first()).toHaveAttribute("href", "/ops/health/sensors");
  await expect(rows.nth(1)).toContainText("電腦當機重開");

  const moreButton = errorsSection.getByRole("button", { name: "看更多" });
  await expect(moreButton).toBeVisible();
  await moreButton.click();
  await expect(rows).toHaveCount(6);
  await expect(rows.last()).toContainText("sixth event hidden until expanded");
});

test("讀不到當機紀錄時不寫沒有，讀不到感測器不寫 0 或正常", async ({ page }) => {
  const data = baseFixture();
  data.first = {
    status: "unavailable",
    over_limit: false,
    metric: null,
    title: "讀不到感測器",
    summary: "目前無法讀取磁碟、記憶體與溫度，請到管理中心確認系統監控。",
    href: "/ops/health/sensors",
    action_label: "看系統監控",
  };
  data.sources.sensors = { ok: false, reason: "讀不到系統感測器" };
  data.sources.crashes = { ok: false, reason: "讀不到當機紀錄" };
  data.history = { hours: 24, status: "empty", collector_running: false };
  for (const key of ["disk", "memory", "temperature"] as const) {
    data.metrics[key].status = "unavailable";
    data.metrics[key].value = null;
    data.metrics[key].detail = "讀不到感測器資料";
    data.metrics[key].series = [];
  }
  await mockHealth(page, data);
  await page.goto("/dev/health");

  const focus = page.getByLabel("先處理哪一件");
  await expect(focus).toContainText("讀不到感測器");
  await expect(focus).not.toContainText("都正常");
  await expect(focus).not.toHaveClass(/border-status-warn/);
  await expect(page.locator('[data-metric="disk"]')).toContainText("讀不到");
  await expect(page.locator('[data-metric="disk"]')).toContainText("過去 24 小時沒有紀錄");
  await expect(page.locator('[data-metric="disk"]')).not.toContainText("0%");

  const errorsSection = page.getByLabel("最近 7 天的當機與錯誤");
  await expect(errorsSection).toContainText("讀不到當機紀錄");
  await expect(errorsSection).not.toContainText("沒有");
});

test("四個寬度都沒有左右捲動", async ({ page }) => {
  await mockHealth(page, baseFixture());
  for (const width of [375, 768, 1024, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/dev/health");
    await expect(page.getByLabel("先處理哪一件")).toBeVisible();
    const scrollWidth = await page.evaluate(() => document.documentElement.scrollWidth);
    expect(scrollWidth).toBeLessThanOrEqual(width);
  }
});

test("讀不到錯誤紀錄資料夾或部分錯誤紀錄讀不到時都不顯示沒有", async ({ page }) => {
  const missingDir = baseFixture();
  missingDir.errors = null;
  missingDir.sources.errors = { ok: false, reason: "讀不到最近 7 天的錯誤紀錄" };
  await mockHealth(page, missingDir);
  await page.goto("/dev/health");

  const errorsSection = page.getByLabel("最近 7 天的當機與錯誤");
  await expect(errorsSection).toContainText("讀不到最近 7 天的錯誤紀錄");
  await expect(errorsSection).not.toContainText("沒有");

  const partialUnreadable = baseFixture();
  partialUnreadable.errors = [];
  partialUnreadable.sources.errors = { ok: false, reason: "2 份錯誤紀錄讀不到" };
  await page.unroute("**/api/console/health");
  await mockHealth(page, partialUnreadable);
  await page.goto("/dev/health");

  await expect(errorsSection).toContainText("2 份錯誤紀錄讀不到");
  await expect(errorsSection).not.toContainText("沒有");
});

test("溫度超過危險值時顯示危險值文案與雙限值圖說", async ({ page }) => {
  const data = baseFixture();
  data.over_limit_count = 1;
  data.first = {
    status: "critical",
    over_limit: true,
    metric: "temperature",
    title: "溫度 97°C，過熱",
    summary: "CPU 核心最高溫 96.6°C，超過危險值 95°C，請檢查高負載程式或散熱。",
    href: "/ops/health/sensors",
    action_label: "看系統監控",
  };
  data.metrics.temperature.status = "critical";
  data.metrics.temperature.value = 96.6;
  data.metrics.temperature.max = 96.6;
  data.metrics.temperature.detail = "CPU 核心平均 88.0°C，最高 96.6°C";
  await mockHealth(page, data);
  await page.goto("/dev/health");

  const focus = page.getByLabel("先處理哪一件");
  await expect(focus).toContainText("CPU 核心最高溫 96.6°C，超過危險值 95°C，請檢查高負載程式或散熱。");
  await expect(focus).toContainText("虛線是警戒 85°C，危險 95°C");
});
