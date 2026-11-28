// Role-day journeys: run steps like a person, keep going after a failure,
// count clicks and scrolls, and screenshot every step. A stuck step is a finding.
// Usage: node journey.cjs <journey.json> <out-dir> --config <file>
const fs = require("fs");
const path = require("path");
const { loadConfig, resolvePlaywright, contextOptions, addAuth } = require("./page-probes.cjs");

function target(page, step) {
  const t = step.target;
  if (step.by === "label") return page.getByLabel(t, { exact: !!step.exact }).first();
  if (step.by === "role") return page.getByRole(step.role, { name: new RegExp(t) }).first();
  if (step.by === "placeholder") return page.getByPlaceholder(t).first();
  if (step.by === "css") return page.locator(t).first();
  if (step.by === "option") return page.getByRole("option", { name: new RegExp(t) }).first();
  return page.getByText(t, { exact: !!step.exact }).first();
}

async function main(args = process.argv.slice(2)) {
  const configIndex = args.indexOf("--config");
  if (configIndex < 0 || !args[configIndex + 1]) throw new Error("usage: journey.cjs <journey.json> <out-dir> --config <file>");
  const config = loadConfig(args[configIndex + 1]);
  const [journeyFile, outDir] = args.filter((_, index) => index !== configIndex && index !== configIndex + 1);
  if (!journeyFile || !outDir) throw new Error("journey file and out-dir are required");
  const journey = JSON.parse(fs.readFileSync(journeyFile, "utf8"));
  const { chromium } = resolvePlaywright(config);
  fs.mkdirSync(outDir, { recursive: true });
  const log = fs.createWriteStream(path.join(outDir, `${journey.id}.jsonl`), { flags: "w" });
  const width = journey.width || 1440;
  const browser = await chromium.launch();
  const context = await browser.newContext(contextOptions(config, journey.role, width));
  await addAuth(context, config, journey.role);
  const page = await context.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push("pageerror " + String(e).slice(0, 160)));
  page.on("response", (r) => { if (r.url().includes("/api/") && r.status() >= 400 && r.status() !== 401) errors.push(`${r.status()} ${r.request().method()} ${r.url().replace(/^.*\/api/, "/api").slice(0, 100)}`); });
  let clicks = 0, scrolls = 0, task = "";
  page.on("framenavigated", () => {});
  for (const [index, step] of journey.steps.entries()) {
    if (step.task) { task = step.task; clicks = 0; scrolls = 0; }
    const started = Date.now();
    let ok = true, note = "";
    errors.length = 0;
    try {
      const noInteract = (config.noInteract || []).some((pattern) => new RegExp(pattern).test(new URL(page.url()).pathname));
      if (noInteract && !step.goto && !step.expect && !step.eval) throw new Error("route is configured as noInteract");  // eval reads the page; keep it free of clicks
      if (step.goto) { await page.goto(new URL(step.goto, config.baseUrl + "/").href, { waitUntil: "load", timeout: 60000 }); await page.waitForTimeout(step.wait ?? 2500); }
      else if (step.click) {
        const el = target(page, { ...step, target: step.click });
        const before = await page.evaluate(() => window.scrollY);
        await el.scrollIntoViewIfNeeded({ timeout: 8000 });
        if (Math.abs((await page.evaluate(() => window.scrollY)) - before) > 40) scrolls++;
        await el.click({ timeout: 8000 }); clicks++;
        await page.waitForTimeout(step.wait ?? 1200);
      } else if (step.fill !== undefined) {
        const el = target(page, step);
        await el.scrollIntoViewIfNeeded({ timeout: 8000 });
        await el.fill(String(step.fill), { timeout: 8000 });
        await page.waitForTimeout(step.wait ?? 600);
      } else if (step.type !== undefined) {
        const el = target(page, step);
        await el.click({ timeout: 8000 }); clicks++;
        await el.type(String(step.type), { delay: 30 });
        await page.waitForTimeout(step.wait ?? 800);
      } else if (step.press) { await page.keyboard.press(step.press); await page.waitForTimeout(step.wait ?? 500); }
      else if (step.expect) {
        const el = target(page, { ...step, target: step.expect });
        await el.waitFor({ timeout: step.timeout ?? 8000 });
      } else if (step.drop) {
        note = await page.evaluate(({ selector, name }) => {
          const zone = document.querySelector(selector);
          if (!zone) return "no zone";
          const dt = new DataTransfer(); dt.items.add(new File(["receipt"], name, { type: name.endsWith(".png") ? "image/png" : "text/plain" }));
          for (const type of ["dragenter", "dragover", "drop"]) zone.dispatchEvent(new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: dt }));
          return "dropped";
        }, { selector: step.drop, name: step.file || "receipt.png" });
        await page.waitForTimeout(step.wait ?? 2500);
      } else if (step.select !== undefined) {
        // Pick the first option whose text contains the value (options often carry a suffix such as 「· 目前 1 案」).
        const el = target(page, step);
        await el.scrollIntoViewIfNeeded({ timeout: 8000 });
        const labels = await el.locator("option").allInnerTexts();
        const label = labels.find((text) => text.trim() === String(step.select)) || labels.find((text) => text.includes(String(step.select)));
        if (!label) throw new Error(`no option contains 「${step.select}」; options: ${labels.slice(0, 8).join(" / ")}`);
        await el.selectOption({ label }, { timeout: 8000 });
        note = label.slice(0, 60);
        await page.waitForTimeout(step.wait ?? 800);
      } else if (step.eval) { note = String(await page.evaluate(step.eval)).slice(0, 200); }
      else if (!step.task && !step.say) throw new Error(`unknown step: ${JSON.stringify(step).slice(0, 80)}`);
      else if (!step.task) throw new Error(`step has no action: ${JSON.stringify(step).slice(0, 80)}`);
    } catch (error) { ok = false; note = String(error).split("\n")[0].slice(0, 200); }
    const shot = path.join(outDir, `${journey.id}-${String(index).padStart(2, "0")}.png`);
    await page.screenshot({ path: shot }).catch(() => {});
    log.write(JSON.stringify({ index, task, step: step.say || JSON.stringify(step).slice(0, 120), ok, note, ms: Date.now() - started,
      clicks, scrolls, url: page.url().replace(config.baseUrl, ""), errors: [...new Set(errors)].slice(0, 4), shot }) + "\n");
    if (!ok && step.stopOnFail) break;
  }
  await browser.close();
  log.end();
}

module.exports = { main };
if (require.main === module) main().catch((error) => { console.error(error); process.exitCode = 1; });
