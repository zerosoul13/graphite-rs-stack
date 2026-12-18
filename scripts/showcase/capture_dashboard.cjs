#!/usr/bin/env node
// Capture the provisioned Loadtest Showcase dashboard from Grafana.
//
// Usage:
//   GRAFANA_URL=http://127.0.0.1:3000 \
//   GRAFANA_ADMIN_USER=admin GRAFANA_ADMIN_PASSWORD=admin \
//   CHROME_BIN=/path/to/chrome-headless-shell \
//   npx --yes --package playwright node scripts/showcase/capture_dashboard.cjs \
//     "http://127.0.0.1:3000/d/loadtest-showcase/loadtest-showcase-rust-clickhouse-vs-whisper?orgId=1&from=<epoch_ms>&to=<epoch_ms>&kiosk" \
//     docs/showcase/captures/loadtest-showcase.png
//
// Requires Playwright + Chromium; `make showcase` measurement does not require
// Node or Playwright. This helper exists so dashboard captures are replayable.
const { chromium } = require("playwright");

(async () => {
  const url = process.argv[2];
  const out = process.argv[3];
  if (!url || !out) {
    console.error("usage: capture_dashboard.cjs <url> <out.png>");
    process.exit(2);
  }
  const base = (process.env.GRAFANA_URL || "http://127.0.0.1:3000").replace(/\/$/, "");
  const user = process.env.GRAFANA_ADMIN_USER || "admin";
  const password = process.env.GRAFANA_ADMIN_PASSWORD || "admin";
  const browser = await chromium.launch({
    headless: true,
    args: ["--no-sandbox"],
    executablePath: process.env.CHROME_BIN || undefined,
  });
  const page = await browser.newPage({ viewport: { width: 1600, height: 4200 } });
  await page.goto(base + "/login", { waitUntil: "domcontentloaded" });
  await page.fill('input[name="user"]', user);
  await page.fill('input[name="password"]', password);
  await page.click('button[type="submit"]');
  await page.waitForTimeout(5000);
  await page.goto(url, { waitUntil: "domcontentloaded" }).catch(() => {});
  await page.waitForTimeout(14000);
  await page.screenshot({ path: out, fullPage: true });
  await browser.close();
})();
