// Shared rendered-page probes for web applications.
// Measures the rendered page, not the source: overlay hit tests, in-place editing, drop support,
// phone overflow, page errors, leaked code text, blank pages. Writes JSON lines and element crops.
// Usage: node page-probes.cjs <role> <width> <routes-file> <out-dir> [--interact] --config <file>
const fs = require("fs");
const path = require("path");
function loadConfig(file) {
  if (!file) throw new Error("--config <file> is required");
  const config = JSON.parse(fs.readFileSync(file, "utf8"));
  if (!config.baseUrl) throw new Error("config.baseUrl is required");
  config.baseUrl = config.baseUrl.replace(/\/$/, "");
  config.configDir = path.dirname(path.resolve(file));
  return config;
}

function resolvePlaywright(config) {
  if (config.playwright) return require(require.resolve(path.resolve(config.configDir, config.playwright)));
  for (const name of ["@playwright/test", "playwright"]) {
    try { return require(require.resolve(name, { paths: [process.cwd()] })); } catch (error) {
      if (error.code !== "MODULE_NOT_FOUND") throw error;
    }
  }
  throw new Error("Playwright not found in current directory's node_modules; set config.playwright");
}

function viewport(config, width) {
  const preset = config.viewport?.[String(width)] || {};
  return { width, height: preset.height || (width < 500 ? 812 : 900), deviceScaleFactor: preset.deviceScaleFactor || 1,
    ...(width < 500 ? { hasTouch: true, isMobile: true } : {}), ...preset };
}

async function addAuth(context, config, role) {
  const auth = config.auth || {};
  if (auth.storageStateDir) return;
  if (!auth.cookie || !auth.tokenDir) throw new Error("config.auth requires storageStateDir or cookie and tokenDir");
  const token = fs.readFileSync(path.resolve(config.configDir, auth.tokenDir, `${role}.token`), "utf8").trim();
  await context.addCookies([{ ...auth.cookie, value: token }]);
}

function contextOptions(config, role, width) {
  const options = { viewport: viewport(config, width) };
  if (config.auth?.storageStateDir) options.storageState = path.resolve(config.configDir, config.auth.storageStateDir, `${role}.json`);
  return options;
}

function createProbes({ role = "fixture", width, height = width < 500 ? 812 : 900, outDir, record }) {

async function crop(page, box, name) {
  if (!outDir || !box || box.width < 2 || box.height < 2) return null;
  const file = path.join(outDir, "crops", name.replace(/[^A-Za-z0-9._-]+/g, "_").slice(0, 120) + ".png");
  const pad = 24;
  const clip = { x: Math.max(0, box.x - pad), y: Math.max(0, box.y - pad), width: Math.min(width, box.width + pad * 2), height: Math.min(height, box.height + pad * 2) };
  try { await page.screenshot({ path: file, clip }); return file; } catch { return null; }
}

async function passive(page, route) {
  // Leaked code text and empty pages.
  const text = await page.evaluate(() => {
    const main = document.querySelector("main") || document.body;
    const walker = document.createTreeWalker(main, NodeFilter.SHOW_TEXT);
    const leaks = [];
    const keyLike = /^(?:[a-z]+_)*[a-z]+(?:\.[a-z0-9_]+){1,3}$/; // i18n keys such as calendar.drop_attachment
    const bad = /\b(undefined|null|NaN|Invalid Date|\[object Object\])\b/;
    while (walker.nextNode()) {
      const value = walker.currentNode.nodeValue.trim();
      const parent = walker.currentNode.parentElement;
      if (!value || !parent || parent.closest("code, pre, script, style, [data-qa-ignore]")) continue;
      const style = getComputedStyle(parent);
      if (style.display === "none" || style.visibility === "hidden") continue;
      if (keyLike.test(value) || bad.test(value)) leaks.push(value.slice(0, 80));
    }
    const length = (main.innerText || "").replace(/\s+/g, "").length;
    // A short page that explains missing access is an answer, not a blank page.
    const explainsAccess = /權限|無權|permission|forbidden|not allowed/i.test(main.innerText || "");
    return { leaks: [...new Set(leaks)].slice(0, 8), length, hasHeading: !!main.querySelector("h1, h2"), explainsAccess };
  });
  for (const leak of text.leaks) record(route, "G-leaked-code-text", leak);
  if (text.length < 15 && !text.hasHeading && !text.explainsAccess) record(route, "K-blank-page", `main text ${text.length} chars`);
  if (width < 500) {
    const overflow = await page.evaluate(() => {
      const docWide = document.documentElement.scrollWidth - window.innerWidth;
      const out = [];
      for (const el of document.querySelectorAll("button, a, input, select, textarea, [role=button], h1, h2, h3")) {
        const r = el.getBoundingClientRect();
        const inScroller = (() => { for (let n = el.parentElement; n && n !== document.body; n = n.parentElement) { const ox = getComputedStyle(n).overflowX; if ((ox === "auto" || ox === "scroll") && n.scrollWidth > n.clientWidth) return true; if ((ox === "hidden" || ox === "clip") && n.getBoundingClientRect().right <= innerWidth + 1) return true; } return false; })();
        if (r.width && r.right > window.innerWidth + 1 && !inScroller && !el.closest("table")) {
          out.push({ tag: el.tagName, text: (el.innerText || el.value || el.getAttribute("aria-label") || "").trim().slice(0, 40), right: Math.round(r.right), x: r.x, y: r.y, w: r.width, h: r.height });
        }
      }
      return { docWide, out: out.slice(0, 5) };
    });
    if (overflow.docWide > 1) record(route, "A-page-wider-than-phone", `scrollWidth exceeds viewport by ${overflow.docWide}px`);
    for (const item of overflow.out) record(route, "A-element-off-screen", `${item.tag} 「${item.text}」 right=${item.right}`,
      await crop(page, { x: Math.max(0, item.x), y: item.y, width: Math.min(item.w, width), height: item.h }, `${role}-${width}-${route}-offscreen-${item.text}`));
  }
}

async function overlayProbe(page, route) {
  // A: open each listbox-type control and check that the option centers hit the list.
  const controls = page.locator('[role=combobox], [aria-haspopup=listbox], [aria-haspopup=menu], [aria-haspopup=true]');
  const count = Math.min(await controls.count(), 8);
  for (let i = 0; i < count; i++) {
    const control = controls.nth(i);
    if (!(await control.isVisible().catch(() => false)) || (await control.isDisabled().catch(() => true))) continue;
    const label = ((await control.getAttribute("aria-label")) || (await control.getAttribute("placeholder")) || (await control.innerText().catch(() => "")) || "").trim().slice(0, 30);
    try {
      await control.scrollIntoViewIfNeeded({ timeout: 2000 });
      await control.click({ timeout: 2000 });
      await page.waitForTimeout(350);
      const result = await page.evaluate(() => {
        const lists = [...document.querySelectorAll('[role=listbox], [role=menu]')].filter((l) => {
          const r = l.getBoundingClientRect(); return r.width > 0 && r.height > 0;
        });
        if (!lists.length) return null;
        const list = lists[lists.length - 1];
        const options = [...list.querySelectorAll('[role=option], [role=menuitem], li, button')].filter((o) => o.getBoundingClientRect().height > 0).slice(0, 4);
        const hidden = [];
        for (const option of options) {
          const r = option.getBoundingClientRect();
          const x = r.left + Math.min(r.width / 2, 40), y = r.top + r.height / 2;
          if (y < 0 || y > window.innerHeight) continue;
          const top = document.elementFromPoint(x, y);
          if (top && !list.contains(top)) hidden.push({ option: option.innerText.trim().slice(0, 30), coveredBy: (top.innerText || top.getAttribute("aria-label") || top.tagName).trim().slice(0, 40) });
        }
        const r = list.getBoundingClientRect();
        const clipped = r.bottom > window.innerHeight + 2 || r.right > window.innerWidth + 2;
        return { hidden, clipped, box: { x: r.x, y: r.y, width: r.width, height: r.height } };
      });
      if (result && result.hidden.length) {
        record(route, "A-list-behind-other-element", `「${label}」 options ${result.hidden.map((h) => `${h.option} covered by ${h.coveredBy}`).join("; ")}`,
          await crop(page, result.box, `${role}-${width}-${route}-covered-${label}`));
      }
      if (result && result.clipped) record(route, "A-list-cut-by-viewport", `「${label}」 list runs past the screen edge`, await crop(page, result.box, `${role}-${width}-${route}-clipped-${label}`));
    } catch { /* control not openable */ }
    await page.keyboard.press("Escape").catch(() => {});
    await page.mouse.click(2, 2).catch(() => {});
    await page.waitForTimeout(150);
  }
}

async function editProbe(page, route) {
  // B: type in the middle of a text field and check the caret stayed where the person put it.
  const inputs = page.locator('input:not([type]), input[type=text], input[type=search], input[type=email], input[type=tel], input[type=url], textarea');
  const count = Math.min(await inputs.count(), 6);
  for (let i = 0; i < count; i++) {
    const input = inputs.nth(i);
    try {
      if (!(await input.isVisible()) || !(await input.isEditable())) continue;
      if ((await input.getAttribute("role")) === "combobox") continue;
      const label = ((await input.getAttribute("aria-label")) || (await input.getAttribute("placeholder")) || (await input.getAttribute("name")) || "").slice(0, 30);
      const original = await input.inputValue();
      await input.scrollIntoViewIfNeeded({ timeout: 2000 });
      await input.click({ timeout: 2000 });
      // End does not move the caret on macOS; place it at the end explicitly.
      await input.evaluate((el) => { const n = el.value.length; el.setSelectionRange?.(n, n); });
      // Type at a person's pace; numeric fields get digits (letters are rejected on purpose).
      const numeric = /decimal|numeric/.test((await input.getAttribute("inputmode")) || "");
      // Two characters in the middle: a caret that jumps to the end after one key shows on the second.
      const [first, middle] = numeric ? ["12", "34"] : ["ab", "ZY"];
      await input.type(first, { delay: 110 });
      await input.press("ArrowLeft");
      await input.type(middle, { delay: 110 });
      await page.waitForTimeout(400);
      const value = await input.inputValue();
      const expected = original + first[0] + middle + first[1];
      if (value !== expected) {
        record(route, "B-field-not-editable-in-place", `「${label}」 typed into the middle; expected …${expected.slice(-6)} got …${value.slice(-12)}`,
          await crop(page, await input.boundingBox(), `${role}-${width}-${route}-edit-${label}`));
      }
      await input.fill(original).catch(() => {});
      await page.keyboard.press("Escape").catch(() => {});
    } catch { /* field changed or left the page */ }
  }
}

async function dropProbe(page, route) {
  // C: a file control whose area does not accept a dragged file.
  const results = await page.evaluate(() => {
    const out = [];
    for (const input of document.querySelectorAll('input[type=file]')) {
      const dt = new DataTransfer();
      dt.items.add(new File(["probe"], "probe.txt", { type: "text/plain" }));
      let accepted = false;
      let node = input.parentElement;
      for (let depth = 0; node && depth < 12 && !accepted; depth++, node = node.parentElement) {
        const event = new DragEvent("dragover", { bubbles: true, cancelable: true, dataTransfer: dt });
        node.dispatchEvent(event);
        if (event.defaultPrevented) accepted = true;
      }
      const area = input.closest("section, form, [role=dialog], div") || input.parentElement;
      const r = area.getBoundingClientRect();
      const label = (area.querySelector("h2, h3, label, .ui-field-label")?.innerText || input.getAttribute("aria-label") || "").trim().slice(0, 30);
      out.push({ accepted, label, box: { x: r.x, y: r.y, width: r.width, height: Math.min(r.height, 300) } });
    }
    return out;
  });
  for (const item of results) {
    if (!item.accepted) record(route, "C-upload-without-drop", `「${item.label}」 file control area does not accept a dropped file`, await crop(page, item.box, `${role}-${width}-${route}-drop-${item.label}`));
  }
}

async function submitProbe(page, route) {
  // K: press the main submit of an empty new-record form; the reaction must be in view.
  if (!/\/new$|\/new\//.test(route)) return;
  const button = page.locator('main button[type=submit], main input[type=submit]').last();
  if (!(await button.count()) || !(await button.isVisible().catch(() => false)) || (await button.isDisabled().catch(() => true))) return;
  const before = page.url();
  const posts = [];
  const onRequest = (r) => { if (["POST", "PUT", "PATCH"].includes(r.method()) && r.url().includes("/api/")) posts.push(r.url()); };
  page.on("request", onRequest);
  try {
    await button.scrollIntoViewIfNeeded({ timeout: 2000 });
    await button.click({ timeout: 2000 });
    await page.waitForTimeout(1500);
  } catch { page.off("request", onRequest); return; }
  page.off("request", onRequest);
  if (page.url() !== before || posts.length) return; // it went somewhere or saved: not this probe's case
  // Native required checks scroll to the field and show the browser bubble, which screenshots do not capture.
  if (await page.evaluate(() => !!document.querySelector('main :invalid'))) return;
  const result = await page.evaluate(() => {
    const items = [...document.querySelectorAll('main [role=alert], main [aria-invalid=true], main .ui-field-error')]
      .filter((e) => (e.innerText || e.getAttribute("aria-invalid")) && e.getBoundingClientRect().height > 0);
    const inView = items.filter((e) => { const r = e.getBoundingClientRect(); return r.bottom > 0 && r.top < innerHeight; });
    const first = items[0];
    return { total: items.length, inView: inView.length, firstText: first ? (first.innerText || first.getAttribute("name") || "").trim().slice(0, 50) : "", firstTop: first ? Math.round(first.getBoundingClientRect().top) : null };
  });
  if (result.total === 0) record(route, "K-submit-no-reaction", "pressing the submit of an empty form shows nothing and sends nothing");
  else if (result.inView === 0) record(route, "K-error-out-of-view", `${result.total} messages, none in view; first 「${result.firstText}」 at y=${result.firstTop}`);
}

async function tabProbe(page, route) {
  // E: each tab of a tab bar lands on a page where that same tab is marked current.
  const tabs = await page.evaluate(() => {
    const bars = [...document.querySelectorAll('main [role=tablist], main nav, header nav, .module-switch')]
      .filter((bar) => bar.querySelectorAll('a[href], [role=tab]').length >= 2)
      // A tab bar marks the current tab; a row of shortcuts does not.
      .filter((bar) => bar.querySelector('[aria-current=page], [aria-selected=true], .active, [data-active=true]'));
    const seen = new Set(); const out = [];
    for (const bar of bars) for (const el of bar.querySelectorAll('a[href], [role=tab]')) {
      const label = (el.innerText || "").trim().replace(/\s+/g, " ");
      const href = el.getAttribute("href");
      if (!label || label.length > 16 || seen.has(label)) continue;
      if (href && (/^https?:/.test(href) || href.startsWith("#"))) continue;
      seen.add(label); out.push({ label, href });
    }
    return out.slice(0, 8);
  });
  if (tabs.length < 2) return;
  const start = page.url();
  for (const tab of tabs) {
    try {
      const target = page.locator('main [role=tablist] a[href], main [role=tablist] [role=tab], main nav a[href], header nav a[href], .module-switch a[href], main [role=tab]')
        .filter({ hasText: new RegExp("^\\s*" + tab.label.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "\\s*$") }).first();
      if (!(await target.isVisible().catch(() => false))) continue;
      await target.click({ timeout: 2000 });
      await page.waitForTimeout(1500);
      const state = await page.evaluate((label) => {
        const marked = [...document.querySelectorAll('[aria-current=page], [aria-selected=true], .active, [data-active=true]')]
          .map((el) => (el.innerText || "").trim().replace(/\s+/g, " ")).filter(Boolean);
        const anyTabs = document.querySelectorAll('main [role=tablist], main nav, header nav, .module-switch').length > 0;
        return { marked, anyTabs, h1: (document.querySelector("main h1")?.innerText || "").trim() };
      }, tab.label);
      const ok = state.marked.some((text) => text === tab.label || text.startsWith(tab.label + " ") || text.startsWith(tab.label + "\n"));
      if (!ok) record(route, "E-tab-lands-elsewhere", `「${tab.label}」 -> ${page.url().replace(/^https?:\/\/[^/]+/, "")} h1 「${state.h1}」, current tab ${JSON.stringify(state.marked.slice(0, 3))}`);
    } catch { /* the tab moved or the page changed */ }
    if (page.url() !== start) { await page.goto(start, { waitUntil: "load" }).catch(() => {}); await page.waitForTimeout(1200); }
  }
}

async function runPage(page, route, { interact = false, noInteract = [] } = {}) {
  await passive(page, route);
  if (noInteract.some((pattern) => new RegExp(pattern).test(route))) return;
  if (interact) {
    await overlayProbe(page, route);
    await editProbe(page, route);
    await submitProbe(page, route);
    await tabProbe(page, route);
  }
  await dropProbe(page, route);
}

return { passive, overlayProbe, editProbe, dropProbe, submitProbe, tabProbe, runPage };
}

async function main(args = process.argv.slice(2)) {
  const configIndex = args.indexOf("--config");
  if (configIndex < 0 || !args[configIndex + 1]) throw new Error("usage: page-probes.cjs <role> <width> <routes-file> <out-dir> [--interact] --config <file>");
  const config = loadConfig(args[configIndex + 1]);
  const [role, widthArg, routesFile, outDir] = args.filter((arg, index) => index !== configIndex && index !== configIndex + 1 && arg !== "--interact");
  const width = Number(widthArg);
  if (!role || !Number.isFinite(width) || !routesFile || !outDir) throw new Error("role, numeric width, routes-file and out-dir are required");
  const interact = args.includes("--interact");
  const { chromium } = resolvePlaywright(config);
  const view = viewport(config, width);
  fs.mkdirSync(path.join(outDir, "crops"), { recursive: true });
  const out = fs.createWriteStream(path.join(outDir, `findings-${role}-${width}.jsonl`), { flags: "a" });
  const done = fs.createWriteStream(path.join(outDir, `visited-${role}-${width}.txt`), { flags: "a" });
  const record = (route, kind, detail, crop) => out.write(JSON.stringify({ at: new Date().toISOString(), role, width, route, kind, detail, crop: crop || null }) + "\n");
  const probes = createProbes({ role, width, height: view.height, outDir, record });
  const routes = fs.readFileSync(routesFile, "utf8").split("\n").map((r) => r.trim()).filter(Boolean);
  const visited = new Set(fs.existsSync(path.join(outDir, `visited-${role}-${width}.txt`)) ? fs.readFileSync(path.join(outDir, `visited-${role}-${width}.txt`), "utf8").split("\n") : []);
  const browser = await chromium.launch();
  const context = await browser.newContext(contextOptions(config, role, width));
  await addAuth(context, config, role);
  for (const raw of routes) {
    const route = "/" + raw.replace(/^\//, "");
    if (visited.has(route)) continue;
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", (e) => errors.push("pageerror " + String(e).slice(0, 160)));
    page.on("console", (m) => { if (m.type() === "error") errors.push("console " + m.text().slice(0, 160)); });
    page.on("response", (r) => {
      const url = r.url();
      if (url.includes("/api/") && r.status() >= 400 && r.status() !== 401) errors.push(`${r.status()} ${r.request().method()} ${url.replace(/^.*\/api/, "/api").slice(0, 120)}`);
    });
    try {
      await page.goto(new URL(route, config.baseUrl + "/").href, { waitUntil: "load", timeout: 60000 });
      await page.waitForTimeout(2500);
      if (page.url().includes("/login")) { record(route, "I-session-expired", "redirected to /login"); await page.close(); break; }
      await probes.runPage(page, route, { interact, noInteract: config.noInteract || [] });
    } catch (error) {
      record(route, "K-page-failed", String(error).slice(0, 200));
    }
    for (const e of [...new Set(errors)].slice(0, 6)) record(route, "K-page-error", e);
    done.write(route + "\n");
    await page.close();
  }
  await browser.close();
  out.end(); done.end();
}

module.exports = { createProbes, loadConfig, resolvePlaywright, viewport, addAuth, contextOptions, main };
if (require.main === module) main().catch((error) => { console.error(error); process.exitCode = 1; });
