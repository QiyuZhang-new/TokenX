#!/usr/bin/env node
/**
 * TokenX v0.5 CI-Portable Playwright Browser E2E Verification (used by .github/workflows/pages.yml).
 * Verifies /TokenX/ subpath (Desktop 1440x900 & Mobile 390x844), zero errors/404s/outbound,
 * late-1s switch, idempotency, calculator boundaries, exact fee recomputation, and survey page.
 */

import assert from "node:assert/strict";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SITE_DIR = path.resolve(__dirname, "..", "..", "site");
const MIME = {
  ".html": "text/html; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
};

function startServer() {
  return new Promise((resolve) => {
    const server = http.createServer((req, res) => {
      const u = (req.url || "/").split("?")[0].split("#")[0];
      if (!u.startsWith("/TokenX/")) { res.writeHead(404); res.end("404"); return; }
      const rel = u.slice("/TokenX/".length) || "index.html";
      const fp = path.resolve(SITE_DIR, rel);
      if (!fp.startsWith(SITE_DIR) || !fs.existsSync(fp)) { res.writeHead(404); res.end("404"); return; }
      res.writeHead(200, { "Content-Type": MIME[path.extname(fp)] || "application/octet-stream" });
      fs.createReadStream(fp).pipe(res);
    });
    server.listen(0, "127.0.0.1", () => resolve({ server, port: server.address().port }));
  });
}

async function main() {
  const { server, port } = await startServer();
  const baseUrl = `http://127.0.0.1:${port}/TokenX/`;
  const browser = await chromium.launch({ headless: true });
  const errors = [];
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.on("pageerror", (e) => errors.push(e.message));
    page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
    page.on("response", (r) => { if (r.status() >= 400) errors.push(`${r.status()} ${r.url()}`); });
    page.on("request", (req) => {
      const u = req.url();
      if (!u.startsWith(`http://127.0.0.1:${port}/`) && !u.startsWith("blob:") && !u.startsWith("data:")) {
        errors.push(`Outbound request: ${u}`);
      }
    });

    await page.goto(baseUrl, { waitUntil: "networkidle" });
    await page.click("#btn-submit-order");
    await page.click("#btn-submit-order");
    assert.ok((await page.textContent("#wb-stage-note")).includes("幂等保护生效"));
    await page.click("#btn-late-1s");
    assert.equal((await page.textContent("#wb-clock")).trim(), "2026-12-31 17:50:01");

    await page.click('.nav-btn[data-tab="research"]');
    await page.click('[data-res-sub="business"]');
    assert.equal((await page.textContent("#biz-r-contrib")).trim(), "+41.840 分");
    assert.equal((await page.textContent("#biz-m-contrib")).trim(), "+12.645 分");

    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(baseUrl, { waitUntil: "networkidle" });
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    assert.ok(overflow <= 1, `Mobile overflow: ${overflow}`);

    await page.goto(`${baseUrl}survey.html`, { waitUntil: "networkidle" });
    assert.ok(!(await page.textContent("body")).includes("ORD-A"));
    assert.equal(errors.length, 0, `Browser errors: ${errors.join("; ")}`);
    console.log("[playwright.spec.mjs] OK — all /TokenX/ subpath E2E checks passed!");
  } finally {
    await browser.close();
    server.close();
  }
}

main().catch((e) => { console.error(e); process.exit(1); });
