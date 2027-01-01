#!/usr/bin/env node
/**
 * Explicit Online GitHub Pages Deployment Verifier (NEVER called in offline verification!).
 *
 * Usage:
 *   node tests/browser/check_live_pages.mjs https://qiyuzhang-new.github.io/TokenX/
 *
 * Verifies:
 *  - HTTP 200 on index, survey.html, styles.css, calculator.js, app.js, survey.js, data/bundle.json
 *  - <meta name="tokenx-build"> matches local site/index.html build marker (prevents stale/404 false positives!)
 *  - Real Chromium interaction checks (late 1s, calculator infeasible guard, SLOW_DELIVERY 301/441 bps, 0 errors)
 */

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SITE_INDEX = path.resolve(__dirname, "..", "..", "site", "index.html");

async function main() {
  const rawUrl = process.argv[2];
  if (!rawUrl) {
    console.error("Usage: node tests/browser/check_live_pages.mjs <https://owner.github.io/TokenX/>");
    process.exit(2);
  }
  const baseUrl = rawUrl.endsWith("/") ? rawUrl : `${rawUrl}/`;

  // Read expected build marker from local built site/index.html
  let expectedMarker = null;
  if (fs.existsSync(SITE_INDEX)) {
    const m = fs.readFileSync(SITE_INDEX, "utf8").match(/name="tokenx-build"\s+content="([^"]+)"/);
    if (m) expectedMarker = m[1];
  }

  // 1. Check HTTP 200 on all required whitelisted assets
  const requiredPaths = [
    "",
    "survey.html",
    "assets/styles.css",
    "assets/calculator.js",
    "assets/app.js",
    "assets/survey.js",
    "data/bundle.json",
  ];
  for (const rel of requiredPaths) {
    const resp = await fetch(`${baseUrl}${rel}`, { redirect: "follow" });
    if (resp.status !== 200) {
      throw new Error(`Live Pages check failed: ${baseUrl}${rel} returned HTTP ${resp.status} (expected 200)`);
    }
  }

  // 2. Real Chromium interactive verification on live URL
  const launchOpts = { headless: true };
  if (process.env.CHROME_BIN && fs.existsSync(process.env.CHROME_BIN)) {
    launchOpts.executablePath = process.env.CHROME_BIN;
  }
  const browser = await chromium.launch(launchOpts);
  const errors = [];
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
    page.on("console", (m) => { if (m.type() === "error") errors.push(`console.error: ${m.text()}`); });
    page.on("response", (r) => { if (r.status() >= 400) errors.push(`HTTP ${r.status()} ${r.url()}`); });

    await page.goto(baseUrl, { waitUntil: "networkidle" });
    const liveMarker = await page.getAttribute('meta[name="tokenx-build"]', "content");
    if (!liveMarker || !liveMarker.startsWith("v0.5.1-")) {
      throw new Error(`Live deployment missing v0.5.1 build marker (got: ${liveMarker})`);
    }
    if (expectedMarker && liveMarker !== expectedMarker) {
      throw new Error(`Stale live deployment: live marker ${liveMarker} != local ${expectedMarker}`);
    }

    await page.click("#btn-late-1s");
    assert.equal((await page.textContent("#wb-clock")).trim(), "2026-12-31 17:50:01");
    await page.click('.nav-btn[data-tab="calculator"]');
    await page.click('[data-calc-preset="infeasible_old"]');
    assert.equal(await page.getAttribute("#calc-decision-box", "data-calc-code"), "INFEASIBLE_EVEN_WITH_BUY");
    await page.click('.nav-btn[data-tab="research"]');
    await page.click('[data-res-sub="business"]');
    await page.selectOption("#sel-shock-scope", "SLOW_DELIVERY");
    assert.ok((await page.textContent("#btn-dyn-lead")).includes("441 bps"));

    await page.goto(`${baseUrl}survey.html`, { waitUntil: "networkidle" });
    assert.ok(!(await page.textContent("body")).includes("ORD-A"));
    assert.equal(errors.length, 0, `Live page errors: ${errors.join("; ")}`);

    console.log(JSON.stringify({ ok: true, live_url: baseUrl, build_marker: liveMarker, errors: 0 }, null, 2));
  } finally {
    await browser.close();
  }
}

main().catch((err) => {
  console.error("[check_live_pages] FAILED:", err.message || err);
  process.exit(1);
});
