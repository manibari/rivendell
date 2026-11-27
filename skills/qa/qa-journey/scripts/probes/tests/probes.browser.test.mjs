// Browser calibration test. Run with node --test when Chromium is available.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import fs from 'node:fs';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { createProbes, resolvePlaywright } = require('../page-probes.cjs');
const fixtures = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../fixtures');
const cases = [
  ['element-off-screen', 'A-element-off-screen', 375, '/fixture'],
  ['list-behind-other-element', 'A-list-behind-other-element', 1440, '/fixture'],
  ['field-not-editable-in-place', 'B-field-not-editable-in-place', 1440, '/fixture'],
  ['upload-without-drop', 'C-upload-without-drop', 1440, '/fixture'],
  ['leaked-code-text', 'G-leaked-code-text', 1440, '/fixture'],
  ['page-error', 'K-page-error', 1440, '/fixture'],
  ['blank-page', 'K-blank-page', 1440, '/fixture'],
  ['blank-page-permission', 'K-blank-page', 1440, '/fixture'],
  ['tab-lands-elsewhere', 'E-tab-lands-elsewhere', 1440, '/fixture'],
  ['submit-no-reaction', 'K-submit-no-reaction', 1440, '/new'],
  ['error-out-of-view', 'K-error-out-of-view', 1440, '/new'],
];

test('each bad fixture yields its kind and each good fixture yields no findings', async (t) => {
  const server = createServer(async (req, res) => {
    const name = path.basename(new URL(req.url, 'http://localhost').pathname);
    if (!/^[a-z-]+-(bad|good)\.html$/.test(name)) { res.writeHead(404).end(); return; }
    try { res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' }).end(await readFile(path.join(fixtures, name))); }
    catch { res.writeHead(404).end(); }
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const address = server.address();
  const playwright = resolvePlaywright({
    configDir: process.cwd(),
    ...(process.env.PLAYWRIGHT_PACKAGE ? { playwright: process.env.PLAYWRIGHT_PACKAGE } : {}),
  });
  const browser = await playwright.chromium.launch();
  try {
    for (const [name, kind, width, route] of cases) {
      for (const state of ['bad', 'good']) await t.test(`${name} ${state}`, async (sub) => {
        if (!fs.existsSync(path.join(fixtures, `${name}-${state}.html`))) { sub.skip('no fixture'); return; }
        const context = await browser.newContext({ viewport: { width, height: 812 } });
        const page = await context.newPage();
        const findings = [];
        page.on('pageerror', error => findings.push({ kind: 'K-page-error', detail: String(error) }));
        page.on('console', message => { if (message.type() === 'error') findings.push({ kind: 'K-page-error', detail: message.text() }); });
        await page.goto(`http://127.0.0.1:${address.port}/${name}-${state}.html`, { waitUntil: 'load' });
        await page.waitForTimeout(100);
        const probes = createProbes({ width, height: 812, record: (_route, code, detail) => findings.push({ kind: code, detail }) });
        await probes.runPage(page, route, { interact: true });
        if (state === 'bad') assert.ok(findings.some(finding => finding.kind === kind), `${name}: ${JSON.stringify(findings)}`);
        else assert.deepEqual(findings, [], `${name}: good fixture produced findings`);
        await context.close();
      });
    }
  } finally {
    await browser.close();
    await new Promise(resolve => server.close(resolve));
  }
});
