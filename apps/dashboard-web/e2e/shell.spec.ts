import { test, expect } from "@playwright/test";

const redirects = [
  ["/", "/ops"],
  ["/tokens", "/ops/tokens"],
  ["/agents", "/ops/agents"],
  ["/agents/sample", "/ops/agents/sample"],
  ["/health/agents", "/ops/health/agents"],
  ["/health/disk", "/ops/health/disk"],
  ["/health/errors", "/ops/health/errors"],
  ["/health/git", "/ops/health/git"],
  ["/health/sensors", "/ops/health/sensors"],
  ["/health/ssot", "/ops/health/ssot"],
  ["/ports", "/ops/ports"],
  ["/projects", "/ops/projects"],
  ["/projects/sample", "/ops/projects/sample"],
  ["/projects/rivendell/workflow", "/dev/workflow"],
  ["/projects/rivendell/workflow/ui", "/dev/workflow/ui"],
  ["/skills", "/dev/skills"],
  ["/skills/sample", "/dev/skills/sample"],
  ["/skills/roles", "/dev/skills/roles"],
  ["/harvest", "/dev/harvest"],
  ["/docs/skills-by-role", "/dev/docs/skills-by-role"],
  ["/workflow", "/dev/workflow"],
  ["/dev", "/dev/skills"],
] as const;

for (const [oldPath, newPath] of redirects) {
  test(`${oldPath} redirects to ${newPath}`, async ({ request }) => {
    const response = await request.get(oldPath, { maxRedirects: 0 });
    expect(response.status()).toBe(307);
    expect(new URL(response.headers().location, response.url()).pathname).toBe(newPath);
  });
}

test("management area shows token navigation", async ({ page }) => {
  await page.goto("/ops/tokens");
  await expect(page.getByRole("link", { name: "管理中心" })).toHaveAttribute("aria-current", "page");
  await expect(page.getByRole("navigation").getByRole("link", { name: "Token 用量" })).toBeVisible();
});

test("development area hides token navigation", async ({ page }) => {
  await page.goto("/dev/skills");
  await expect(page.getByRole("link", { name: "開發中心" })).toHaveAttribute("aria-current", "page");
  await expect(page.getByRole("navigation").getByRole("link", { name: "Token 用量" })).toHaveCount(0);
});

test("phone header fits the viewport", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await page.goto("/ops/tokens");
  const header = page.locator("header");
  await expect(header.getByRole("link", { name: "管理中心" })).toBeVisible();
  await expect(header.getByRole("link", { name: "開發中心" })).toBeVisible();
  await expect(header.getByRole("button", { name: "開啟選單" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(375);
});
