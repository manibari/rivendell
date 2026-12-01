import { test, expect } from "@playwright/test";
import { seedLiveHome } from "./global-setup";
import { currentRun, resetStore } from "./support/store";

test.beforeEach(() => {
  resetStore();
  seedLiveHome(currentRun().home);
});

test("live development shows session agents and owner needs", async ({ page }) => {
  await page.goto("/ops/live");
  const navigation = page.getByRole("navigation");
  await expect(navigation.getByRole("link", { name: "即時開發" })).toHaveAttribute("aria-current", "page");
  await expect(page.getByRole("heading", { name: "需要處理" })).toBeVisible();
  await expect(page.getByText("執行失敗", { exact: true }).first()).toBeVisible();
  await expect(page.getByText("failed-task", { exact: true }).first()).toBeVisible();
  await expect(page.getByText(/派出 agent 3：/)).toBeVisible();
});

test("live development fits a 375 px viewport", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await page.goto("/ops/live");
  await expect(page.getByRole("heading", { name: "需要處理" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(375);
});
