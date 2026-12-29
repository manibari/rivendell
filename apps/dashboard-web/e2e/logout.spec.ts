import { expect, test } from "@playwright/test";

const endpoint = "**/api/auth/logout";
const unavailable = "暫時無法登出，請稍後再試";

for (const width of [375, 768, 1024, 1440]) {
  test.describe(`logout at ${width}px`, () => {
    test.use({ viewport: { width, height: 812 } });

    test.beforeEach(async ({ page }) => {
      await page.goto("/ops/tokens");
      if (width < 768) {
        await page.getByRole("button", { name: "開啟選單" }).click();
      }
    });

    test("waits for success before opening login", async ({ page }) => {
      let release!: () => void;
      const pending = new Promise<void>((resolve) => { release = resolve; });
      await page.route(endpoint, async (route) => {
        await pending;
        await route.fulfill({ json: { ok: true } });
      });
      const button = page.getByRole("button", { name: "登出" });
      try {
        const request = page.waitForRequest(endpoint);
        await button.click();
        expect((await request).method()).toBe("POST");
        await expect(button).toBeDisabled();
        await expect(page).toHaveURL("/ops/tokens");
      } finally {
        release();
      }
      await expect(page).toHaveURL("/login");
    });

    for (const [failure, message] of [
      ["403", "不允許此來源登出"],
      ["503", unavailable],
      ["network", "登出失敗，請再試一次"],
    ]) {
      test(`stays on the page after ${failure} failure`, async ({ page }) => {
        await page.route(endpoint, (route) =>
          failure === "network"
            ? route.abort("failed")
            : route.fulfill({ status: Number(failure), json: { detail: message } }),
        );
        const sidebar = page.locator("aside");
        const button = sidebar.getByRole("button", { name: "登出" });
        await button.click();
        await expect(sidebar.getByRole("alert")).toHaveText(message);
        await expect(page).toHaveURL("/ops/tokens");
        await expect(button).toBeEnabled();
        expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
      });
    }
  });
}
