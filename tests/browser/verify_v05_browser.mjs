#!/usr/bin/env node
/**
 * TokenX v0.5 Real Headless Chromium E2E Verification Suite (Zero npm deps, Node 22 native CDP).
 *
 * Verifies:
 *  - Desktop (1440x900) & Mobile (390x844) under /TokenX/ HTTP subpath AND direct file:// offline HTMLs
 *  - Zero console errors, zero page errors, zero 404s, zero unexpected outbound requests
 *  - Zero horizontal overflow, zero occluded primary action buttons
 *  - Full interactive flow: 17:50:00 -> lock -> idempotent double-click -> late 1s branch isolation ->
 *    D vs D+1s timeout refund -> shortage refund -> consume & expire -> unmatched resting & cancel ->
 *    buyer-first passive 17 CNY -> FIXED 6000 pts -> reset -> local calculator boundaries ->
 *    research personal/D3/business fee exact recomputation & refresh -> survey zero-anchoring & consent=0
 *  - Saves real browser screenshots to docs/assets/v05_browser_*.png
 */

import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "..", "..");
const SITE_DIR = path.join(REPO_ROOT, "site");
const OFFLINE_DIR = path.join(REPO_ROOT, "offline");
const ASSETS_OUT = path.join(REPO_ROOT, "docs", "assets");

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
};

function findChromeBinary() {
  const candidates = [
    process.env.CHROME_BIN,
    path.join(process.env.HOME || "", ".local/bin/chrome-headless-shell"),
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/bin/google-chrome",
  ].filter(Boolean);
  for (const c of candidates) {
    if (fs.existsSync(c)) return c;
  }
  throw new Error("No Chromium binary found (set CHROME_BIN)");
}

function startSubpathServer() {
  return new Promise((resolve) => {
    const server = http.createServer((req, res) => {
      const urlPath = (req.url || "/").split("?")[0].split("#")[0];
      if (urlPath === "/TokenX") {
        res.writeHead(302, { Location: "/TokenX/" });
        res.end();
        return;
      }
      if (!urlPath.startsWith("/TokenX/")) {
        res.writeHead(404);
        res.end("404 outside /TokenX/ subpath");
        return;
      }
      const rel = urlPath.slice("/TokenX/".length) || "index.html";
      const filePath = path.resolve(SITE_DIR, rel);
      if (!filePath.startsWith(SITE_DIR) || !fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) {
        res.writeHead(404);
        res.end("404 not found");
        return;
      }
      const ext = path.extname(filePath);
      res.writeHead(200, { "Content-Type": MIME[ext] || "application/octet-stream" });
      fs.createReadStream(filePath).pipe(res);
    });
    server.listen(0, "127.0.0.1", () => {
      const addr = server.address();
      resolve({ server, port: addr.port });
    });
  });
}

class CDPClient {
  constructor(wsUrl) {
    this.wsUrl = wsUrl;
    this.nextId = 1;
    this.pending = new Map();
    this.listeners = new Map();
  }

  async connect() {
    this.ws = new WebSocket(this.wsUrl);
    await new Promise((res, rej) => {
      this.ws.addEventListener("open", res, { once: true });
      this.ws.addEventListener("error", rej, { once: true });
    });
    this.ws.addEventListener("message", (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(`${msg.error.code}: ${msg.error.message}`));
        else resolve(msg.result);
      } else if (msg.method && this.listeners.has(msg.method)) {
        for (const fn of this.listeners.get(msg.method)) fn(msg.params);
      }
    });
  }

  on(method, fn) {
    if (!this.listeners.has(method)) this.listeners.set(method, []);
    this.listeners.get(method).push(fn);
  }

  send(method, params = {}) {
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  async evalJS(expression) {
    const res = await this.send("Runtime.evaluate", {
      expression,
      awaitPromise: true,
      returnByValue: true,
    });
    if (res.exceptionDetails) {
      throw new Error("JS exception: " + JSON.stringify(res.exceptionDetails));
    }
    return res.result ? res.result.value : undefined;
  }

  async waitFor(condExpr, timeoutMs = 8000) {
    const start = Date.now();
    while (Date.now() - start < timeoutMs) {
      if (await this.evalJS(`Boolean(${condExpr})`)) return;
      await new Promise((r) => setTimeout(r, 50));
    }
    throw new Error(`Timeout waiting for: ${condExpr}`);
  }

  close() {
    if (this.ws) this.ws.close();
  }
}

async function launchChromium(chromeBin) {
  const userDataDir = fs.mkdtempSync("/tmp/tokenx_chrome_profile_");
  const proc = spawn(
    chromeBin,
    [
      "--headless",
      "--disable-gpu",
      "--no-sandbox",
      "--disable-dev-shm-usage",
      "--remote-debugging-port=0",
      `--user-data-dir=${userDataDir}`,
      "about:blank",
    ],
    { stdio: ["ignore", "pipe", "pipe"] }
  );

  let wsEndpoint = null;
  let stderrBuf = "";
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("Chrome failed to start:\n" + stderrBuf)), 12000);
    proc.stderr.on("data", (chunk) => {
      stderrBuf += chunk.toString();
      const m = stderrBuf.match(/DevTools listening on (ws:\/\/[^\s]+)/);
      if (m) {
        wsEndpoint = m[1];
        clearTimeout(timer);
        resolve();
      }
    });
    proc.on("exit", (code) => {
      if (!wsEndpoint) {
        clearTimeout(timer);
        reject(new Error(`Chrome exited early (${code}):\n${stderrBuf}`));
      }
    });
  });

  const debugBase = wsEndpoint.replace(/^ws:/, "http:").replace(/\/devtools\/browser\/.*$/, "");
  const targets = await (await fetch(`${debugBase}/json/list`)).json();
  const pageTarget = targets.find((t) => t.type === "page") || targets[0];
  const client = new CDPClient(pageTarget.webSocketDebuggerUrl);
  await client.connect();
  await client.send("Page.enable");
  await client.send("Runtime.enable");
  await client.send("Network.enable");
  await client.send("Log.enable");

  return {
    proc,
    client,
    cleanup() {
      client.close();
      proc.kill("SIGKILL");
      fs.rmSync(userDataDir, { recursive: true, force: true });
    },
  };
}

async function checkLayoutHealth(cdp, requiredButtonSelectors) {
  const layout = await cdp.evalJS(`(() => {
    const doc = document.documentElement;
    const overflow = doc.scrollWidth - doc.clientWidth;
    const occluded = [];
    for (const sel of ${JSON.stringify(requiredButtonSelectors)}) {
      const el = document.querySelector(sel);
      if (!el) { occluded.push({ sel, reason: "missing" }); continue; }
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) { occluded.push({ sel, reason: "zero-size" }); continue; }
      const cx = r.left + r.width / 2;
      const cy = r.top + r.height / 2;
      if (cy >= 0 && cy <= window.innerHeight && cx >= 0 && cx <= window.innerWidth) {
        const hit = document.elementFromPoint(cx, cy);
        if (hit && hit !== el && !el.contains(hit)) {
          occluded.push({ sel, reason: "occluded-by-" + hit.tagName + "#" + hit.id });
        }
      }
    }
    return { scrollWidth: doc.scrollWidth, clientWidth: doc.clientWidth, overflow, occluded };
  })()`);
  assert.ok(layout.overflow <= 1, `Horizontal overflow detected: ${JSON.stringify(layout)}`);
  assert.equal(layout.occluded.length, 0, `Occluded/missing buttons: ${JSON.stringify(layout.occluded)}`);
}

async function saveScreenshot(cdp, outPath) {
  const { data } = await cdp.send("Page.captureScreenshot", { format: "png" });
  fs.mkdirSync(path.dirname(outPath), { recursive: true });
  fs.writeFileSync(outPath, Buffer.from(data, "base64"));
}

async function main() {
  const chromeBin = findChromeBinary();
  const { server, port } = await startSubpathServer();
  const baseUrl = `http://127.0.0.1:${port}/TokenX/`;
  const browser = await launchChromium(chromeBin);
  const cdp = browser.client;

  const consoleErrors = [];
  const pageErrors = [];
  const badResponses = [];
  const outboundRequests = [];

  cdp.on("Runtime.consoleAPICalled", (p) => {
    if (p.type === "error") consoleErrors.push(p.args.map((a) => a.value || a.description).join(" "));
  });
  cdp.on("Runtime.exceptionThrown", (p) => {
    pageErrors.push(p.exceptionDetails.text || JSON.stringify(p.exceptionDetails));
  });
  cdp.on("Network.requestWillBeSent", (p) => {
    const u = p.request.url;
    if (!u.startsWith(`http://127.0.0.1:${port}/`) && !u.startsWith("file://") && !u.startsWith("blob:") && !u.startsWith("data:") && u !== "about:blank") {
      outboundRequests.push(u);
    }
  });
  cdp.on("Network.responseReceived", (p) => {
    if (p.response.status >= 400) badResponses.push(`${p.response.status} ${p.response.url}`);
  });

  const checksPassed = [];

  try {
    // 1. Desktop 1440x900 under /TokenX/
    await cdp.send("Emulation.setDeviceMetricsOverride", {
      width: 1440,
      height: 900,
      deviceScaleFactor: 1,
      mobile: false,
    });
    await cdp.send("Page.navigate", { url: baseUrl });
    await cdp.waitFor(`document.querySelector("#btn-late-1s") && document.querySelector("#wb-clock")`);
    await checkLayoutHealth(cdp, ["#btn-late-1s", "#btn-submit-order", "#btn-reset-wb"]);

    // Verify 17:50:00 default -> guess -> submit -> double-click idempotency
    assert.equal(await cdp.evalJS(`document.querySelector("#wb-clock").textContent.trim()`), "2026-12-31 17:50:00");
    await cdp.evalJS(`document.querySelector('[data-guess="ORD-A"]').click()`);
    assert.ok((await cdp.evalJS(`document.querySelector("#guess-box").textContent`)).includes("猜对了"));

    await cdp.evalJS(`document.querySelector("#btn-submit-order").click()`);
    let walletTxt = await cdp.evalJS(`document.querySelector("#wb-wallet-strip").textContent`);
    assert.ok(walletTxt.includes("¥25.00") && walletTxt.includes("¥15.00"), `Unexpected submit wallets: ${walletTxt}`);

    // Double-click idempotency
    await cdp.evalJS(`document.querySelector("#btn-submit-order").click()`);
    let noteTxt = await cdp.evalJS(`document.querySelector("#wb-stage-note").textContent`);
    assert.ok(noteTxt.includes("幂等保护生效"), `Expected idempotency notice, got: ${noteTxt}`);
    assert.equal(await cdp.evalJS(`document.querySelector("#wb-wallet-strip").textContent`), walletTxt);
    checksPassed.push("desktop_hero_submit_and_idempotency");

    // Click "晚 1 秒" -> branch isolation + 14,399s + ORD-B @ ¥11.00 + Desktop Screenshot #1!
    await cdp.evalJS(`document.querySelector("#btn-late-1s").click()`);
    assert.equal(await cdp.evalJS(`document.querySelector("#wb-clock").textContent.trim()`), "2026-12-31 17:50:01");
    assert.ok((await cdp.evalJS(`document.querySelector("#wb-oor-alert").textContent`)).includes("已开启新分支"));
    assert.ok((await cdp.evalJS(`document.querySelector("#late-1s-diff").textContent`)).includes("14,399"));
    await checkLayoutHealth(cdp, ["#btn-late-1s", "#btn-submit-order"]);
    await saveScreenshot(cdp, path.join(ASSETS_OUT, "v05_browser_desktop_workbench.png"));
    checksPassed.push("desktop_late_1s_branch_isolation_and_screenshot");

    // Submit ORD-B @ 11 -> test D still pending -> D+1s timeout refund -> shortage -> consume & expire
    await cdp.evalJS(`document.querySelector("#btn-submit-order").click()`);
    assert.ok((await cdp.evalJS(`document.querySelector("#wb-wallet-strip").textContent`)).includes("¥29.00"));
    await cdp.evalJS(`document.querySelector('[data-stage="at_D"]').click()`);
    assert.ok((await cdp.evalJS(`document.querySelector("#wb-stage-badge").textContent`)).includes("仍处于待交割"));
    await cdp.evalJS(`document.querySelector('[data-stage="timeout"]').click()`);
    assert.ok((await cdp.evalJS(`document.querySelector("#wb-wallet-strip").textContent`)).includes("¥40.00"));
    await cdp.evalJS(`document.querySelector('[data-stage="shortage"]').click()`);
    assert.ok((await cdp.evalJS(`document.querySelector("#wb-stage-badge").textContent`)).includes("余额短缺"));
    await cdp.evalJS(`document.querySelector('[data-stage="consumed"]').click()`);
    assert.ok((await cdp.evalJS(`document.querySelector("#wb-stage-badge").textContent`)).includes("1,800"));
    checksPassed.push("desktop_lifecycle_D_timeout_shortage_expire");

    // Unmatched resting bid + cancel, buyer-first 17 CNY, FIXED 6000 pts, out-of-range alert, reset
    await cdp.evalJS(`document.querySelector('[data-preset="unmatched"]').click()`);
    await cdp.evalJS(`document.querySelector("#btn-submit-order").click()`);
    assert.ok((await cdp.evalJS(`document.querySelector("#wb-wallet-strip").textContent`)).includes("¥24.00"));
    await cdp.evalJS(`document.querySelector('[data-stage="canceled"]').click()`);
    assert.ok((await cdp.evalJS(`document.querySelector("#wb-wallet-strip").textContent`)).includes("¥40.00"));
    await cdp.evalJS(`document.querySelector("#btn-test-oor").click()`);
    assert.ok((await cdp.evalJS(`document.querySelector("#wb-oor-alert").textContent`)).includes("越界拦截提示"));

    await cdp.evalJS(`document.querySelector('[data-wb-mode="buyer_first_passive"]').click()`);
    await cdp.evalJS(`document.querySelector("#btn-submit-order").click()`);
    assert.ok((await cdp.evalJS(`document.querySelector("#wb-stage-badge").textContent`)).includes("¥17.00"));

    await cdp.evalJS(`document.querySelector('[data-wb-mode="fixed_taker"]').click()`);
    await cdp.evalJS(`document.querySelector("#btn-submit-order").click()`);
    assert.ok((await cdp.evalJS(`document.querySelector("#wb-stage-badge").textContent`)).includes("ORD-E"));

    await cdp.evalJS(`document.querySelector('[data-wb-mode="weekly_taker"]').click()`);
    await cdp.evalJS(`document.querySelector("#btn-reset-wb").click()`);
    assert.equal(await cdp.evalJS(`document.querySelector("#wb-clock").textContent.trim()`), "2026-12-31 17:50:00");
    checksPassed.push("desktop_unmatched_passive_fixed_oor_reset");

    // 2. Local Calculator boundaries
    await cdp.evalJS(`document.querySelector('.nav-btn[data-tab="calculator"]').click()`);
    await cdp.waitFor(`document.querySelector("#calc-decision-box")`);
    await cdp.evalJS(`document.querySelector('[data-calc-preset="no_need"]').click()`);
    assert.ok((await cdp.evalJS(`document.querySelector("#calc-decision-box").textContent`)).includes("无需购买"));
    await cdp.evalJS(`document.querySelector('[data-calc-preset="blank"]').click()`);
    assert.ok((await cdp.evalJS(`document.querySelector("#calc-decision-box").textContent`)).includes("待补充"));
    checksPassed.push("desktop_calculator_boundaries");

    // 3. Research & Business live fee stress test + refresh persistence + Screenshot #2!
    await cdp.evalJS(`document.querySelector('.nav-btn[data-tab="research"]').click()`);
    await cdp.waitFor(`document.querySelector('[data-res-sub="business"]')`);
    assert.ok((await cdp.evalJS(`document.querySelector("#research-root").textContent`)).includes("+394.88"));
    assert.ok((await cdp.evalJS(`document.querySelector("#research-root").textContent`)).includes("4079"));
    await cdp.evalJS(`document.querySelector('[data-res-sub="d3"]').click()`);
    assert.ok((await cdp.evalJS(`document.querySelector("#research-root").textContent`)).includes("5018"));
    await cdp.evalJS(`document.querySelector('[data-res-sub="business"]').click()`);
    assert.equal(await cdp.evalJS(`document.querySelector("#biz-r-contrib").textContent.trim()`), "+41.840 分");
    assert.equal(await cdp.evalJS(`document.querySelector("#biz-m-contrib").textContent.trim()`), "+12.645 分");
    assert.equal(await cdp.evalJS(`document.querySelector("#biz-mr-diff").textContent.trim()`), "-29.195 分");
    await saveScreenshot(cdp, path.join(ASSETS_OUT, "v05_browser_business_panel.png"));

    // Switch to SLOW_DELIVERY -> verify -69.600; click 301 bps -> verify M beats R!
    await cdp.evalJS(`(() => { const s = document.querySelector("#sel-shock-scope"); s.value = "SLOW_DELIVERY"; s.dispatchEvent(new Event("change")); })()`);
    assert.equal(await cdp.evalJS(`document.querySelector("#biz-m-contrib").textContent.trim()`), "-69.600 分");
    await cdp.evalJS(`(() => { const s = document.querySelector("#sel-shock-scope"); s.value = "FIVE_SHOCK_EQ"; s.dispatchEvent(new Event("change")); })()`);
    await cdp.evalJS(`document.querySelector('[data-bps="301"]').click()`);
    assert.ok((await cdp.evalJS(`document.querySelector("#biz-mr-diff").textContent.trim()`)).startsWith("+"));
    await cdp.evalJS(`document.querySelector("#btn-biz-reset").click()`);
    assert.equal(await cdp.evalJS(`document.querySelector("#biz-m-contrib").textContent.trim()`), "+12.645 分");

    // Refresh on #research preserves tab
    await cdp.send("Page.reload", {});
    await cdp.waitFor(`document.querySelector("#panel-research.active") && document.querySelector("#research-root").textContent.includes("+394.88")`);
    checksPassed.push("desktop_research_fee_exact_and_refresh");

    // 4. Independent Survey page under /TokenX/survey.html
    await cdp.send("Page.navigate", { url: `${baseUrl}survey.html` });
    await cdp.waitFor(`document.querySelector("#q-consent")`);
    const surveyText = await cdp.evalJS(`document.body.innerText`);
    assert.ok(!surveyText.includes("ORD-A") && !surveyText.includes("17:50:01"), "Demo anchoring leaked into survey!");
    await cdp.evalJS(`(() => { const s = document.querySelector("#q-consent"); s.value = "0"; s.dispatchEvent(new Event("change")); })()`);
    assert.equal(await cdp.evalJS(`getComputedStyle(document.querySelector("#sec-main")).display`), "none");
    await cdp.evalJS(`(() => { const s = document.querySelector("#q-consent"); s.value = "1"; s.dispatchEvent(new Event("change")); })()`);
    await cdp.evalJS(`document.querySelector("#btn-preview-row").click()`);
    const previewJson = JSON.parse(await cdp.evalJS(`document.querySelector("#preview-json-box").textContent`));
    assert.equal(previewJson.schema_version, "v0.5-survey-1");
    assert.equal(previewJson.consent, "1");
    checksPassed.push("desktop_survey_zero_anchoring_consent_and_export");

    // 5. Mobile 390x844 under /TokenX/ + Screenshot #3!
    await cdp.send("Emulation.setDeviceMetricsOverride", {
      width: 390,
      height: 844,
      deviceScaleFactor: 2,
      mobile: true,
    });
    await cdp.send("Page.navigate", { url: baseUrl });
    await cdp.waitFor(`document.querySelector("#btn-late-1s")`);
    await checkLayoutHealth(cdp, ["#btn-late-1s", "#btn-submit-order"]);
    await cdp.evalJS(`document.querySelector("#btn-late-1s").click()`);
    assert.equal(await cdp.evalJS(`document.querySelector("#wb-clock").textContent.trim()`), "2026-12-31 17:50:01");
    await checkLayoutHealth(cdp, ["#btn-late-1s", "#btn-submit-order"]);
    await saveScreenshot(cdp, path.join(ASSETS_OUT, "v05_browser_mobile_workbench.png"));
    checksPassed.push("mobile_390px_zero_overflow_late_1s_and_screenshot");

    // 6. Direct file:// offline double-click HTMLs (zero fetch!)
    await cdp.send("Emulation.setDeviceMetricsOverride", {
      width: 1440,
      height: 900,
      deviceScaleFactor: 1,
      mobile: false,
    });
    const offlineMainUrl = pathToFileURL(path.join(OFFLINE_DIR, "tokenx_v05_offline.html")).href;
    await cdp.send("Page.navigate", { url: offlineMainUrl });
    await cdp.waitFor(`document.querySelector("#btn-late-1s")`);
    await cdp.evalJS(`document.querySelector("#btn-late-1s").click()`);
    assert.equal(await cdp.evalJS(`document.querySelector("#wb-clock").textContent.trim()`), "2026-12-31 17:50:01");
    await cdp.evalJS(`document.querySelector('.nav-btn[data-tab="research"]').click()`);
    await cdp.evalJS(`document.querySelector('[data-res-sub="business"]').click()`);
    assert.equal(await cdp.evalJS(`document.querySelector("#biz-m-contrib").textContent.trim()`), "+12.645 分");
    checksPassed.push("offline_file_protocol_main_zero_fetch");

    const offlineSurveyUrl = pathToFileURL(path.join(OFFLINE_DIR, "tokenx_v05_survey.html")).href;
    await cdp.send("Page.navigate", { url: offlineSurveyUrl });
    await cdp.waitFor(`document.querySelector("#q-consent")`);
    await cdp.evalJS(`document.querySelector("#btn-preview-row").click()`);
    assert.ok((await cdp.evalJS(`document.querySelector("#preview-json-box").textContent`)).includes("v0.5-survey-1"));
    checksPassed.push("offline_file_protocol_survey_zero_fetch");

    assert.equal(consoleErrors.length, 0, `Console errors: ${JSON.stringify(consoleErrors)}`);
    assert.equal(pageErrors.length, 0, `Page errors: ${JSON.stringify(pageErrors)}`);
    assert.equal(badResponses.length, 0, `HTTP >=400 responses: ${JSON.stringify(badResponses)}`);
    assert.equal(outboundRequests.length, 0, `Unexpected outbound requests: ${JSON.stringify(outboundRequests)}`);

    console.log(
      JSON.stringify(
        {
          ok: true,
          chrome_bin: chromeBin,
          checks_passed: checksPassed,
          console_errors: 0,
          page_errors: 0,
          bad_responses: 0,
          outbound_requests: 0,
          screenshots: [
            "docs/assets/v05_browser_desktop_workbench.png",
            "docs/assets/v05_browser_business_panel.png",
            "docs/assets/v05_browser_mobile_workbench.png",
          ],
        },
        null,
        2
      )
    );
  } finally {
    browser.cleanup();
    server.close();
  }
}

main().catch((err) => {
  console.error("[verify_v05_browser] FAILED:", err);
  process.exit(1);
});
