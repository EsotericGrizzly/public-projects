// Render check for trhy/index.html in headless Chromium.
//   node trhy/_update/check.js [output-dir-for-screenshots]
// Fails (exit 1) on console errors, missing charts, or NaN/undefined in the text.
const path = require('path');
const { chromium, devices } = require('playwright');

const page = 'file://' + path.resolve(__dirname, '..', 'index.html');
const out = process.argv[2] || path.join(require('os').tmpdir(), 'trhy-check');
require('fs').mkdirSync(out, { recursive: true });

(async () => {
  const browser = await chromium.launch();
  const problems = [];
  for (const [name, opts] of [
    ['desktop', { viewport: { width: 1280, height: 900 }, deviceScaleFactor: 1 }],
    ['phone', { ...devices['iPhone 13'] }],
  ]) {
    const ctx = await browser.newContext(opts);
    const p = await ctx.newPage();
    p.on('console', (m) => { if (m.type() === 'error') problems.push(`${name} console: ${m.text()}`); });
    p.on('pageerror', (e) => problems.push(`${name} page error: ${e.message}`));
    await p.goto(page);
    await p.waitForTimeout(400);
    const r = await p.evaluate(() => ({
      glanceRows: document.querySelectorAll('.glance-row .g-plot svg').length,
      assetCharts: document.querySelectorAll('.asset .chart svg').length,
      sparks: document.querySelectorAll('.theme .spark svg').length,
      ipos: document.querySelectorAll('.ipo').length,
      headline: document.getElementById('headline').textContent.length,
      text: document.body.innerText,
      overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    }));
    if (r.glanceRows !== 5) problems.push(`${name}: ${r.glanceRows} glance rows`);
    if (r.assetCharts !== 5) problems.push(`${name}: ${r.assetCharts} asset charts`);
    if (r.sparks < 4) problems.push(`${name}: ${r.sparks} theme sparklines`);
    if (r.ipos < 1) problems.push(`${name}: no IPO cards`);
    if (!r.headline) problems.push(`${name}: empty headline`);
    if (r.overflow > 1) problems.push(`${name}: page is ${r.overflow}px wider than the screen`);
    for (const bad of ['NaN', 'undefined', 'Infinity', 'null']) {
      if (r.text.includes(bad)) problems.push(`${name}: "${bad}" in page text`);
    }
    // hover the first asset chart to exercise the tooltip
    const chart = p.locator('.asset .chart svg').first();
    await chart.scrollIntoViewIfNeeded();
    await p.waitForTimeout(150);
    const box = await chart.boundingBox();
    await p.mouse.move(box.x + box.width * 0.75, box.y + box.height / 2);
    const tipOk = await p.evaluate(() => !document.getElementById('tip').hidden && document.getElementById('tip').textContent.length > 5);
    if (!tipOk) problems.push(`${name}: chart tooltip did not appear`);
    await p.mouse.move(0, 0);
    await p.screenshot({ path: path.join(out, `${name}.png`), fullPage: true });
    await ctx.close();
  }
  await browser.close();
  if (problems.length) {
    console.log('PROBLEMS:\n' + problems.join('\n'));
    process.exit(1);
  }
  console.log('Render check OK. Screenshots: ' + out);
})();
