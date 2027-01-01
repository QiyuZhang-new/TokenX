#!/usr/bin/env node
/**
 * TokenX v0.5.1 Real Headless Chromium E2E Verification Suite (Node 22 native CDP + dynamic Playwright Chromium fallback).
 *
 * Verifies Desktop (1440x900) & Mobile (390x844), /TokenX/ HTTP subpath + direct file:// offline HTMLs,
 * 90s demo re-confirmation & refund flow, calculator positive/negative/split-speed cases,
 * dynamic 0..500 bps thresholds + SLOW_DELIVERY counterexample, ALL 6,012 frontend points vs raw CSVs,
 * and saves fresh real browser screenshots to docs/assets/v05_browser_*.png.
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
const PUBLIC_DIR = path.join(REPO_ROOT, "evidence_v05", "public");
const ASSETS_OUT = path.join(REPO_ROOT, "docs", "assets");

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
};

async function findChromeBinary() {
  if (process.env.CHROME_BIN && fs.existsSync(process.env.CHROME_BIN)) {
    return process.env.CHROME_BIN;
  }
  try {
    const pw = await import("playwright");
    const p = pw.chromium.executablePath();
    if (p) {
      // Prefer Playwright's headless_shell sibling (lighter deps, matches playwright headless:true)
      const cacheRoot = path.resolve(path.dirname(p), "..", "..");
      if (fs.existsSync(cacheRoot)) {
        const hsDir = fs.readdirSync(cacheRoot).find((d) => d.startsWith("chromium_headless_shell-"));
        if (hsDir) {
          const hsBin = path.join(cacheRoot, hsDir, "chrome-linux", "headless_shell");
          if (fs.existsSync(hsBin)) return hsBin;
        }
      }
      if (fs.existsSync(p)) return p;
    }
  } catch {
    // Playwright optional for standalone CDP runner
  }
  const candidates = [
    path.join(process.env.HOME || "", ".local/bin/chrome-headless-shell"),
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/bin/google-chrome",
  ];
  for (const c of candidates) {
    if (fs.existsSync(c)) return c;
  }
  throw new Error("No Chromium binary found (install Playwright chromium or set CHROME_BIN)");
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

function loadExpected6012Points() {
  const pfLines = fs.readFileSync(path.join(PUBLIC_DIR, "group_c_price_freq.csv"), "utf8").trim().split(/\r?\n/).slice(1);
  const pf = { REF_B2_S2: {}, MW_B4_S4: {} };
  for (const line of pfLines) {
    const [arm, sh, paid, cnt] = line.split(",");
    if (!pf[arm]) continue;
    if (!pf[arm][sh]) pf[arm][sh] = [];
    pf[arm][sh].push([Number(paid), Number(cnt)]);
  }
  const smLines = fs.readFileSync(path.join(PUBLIC_DIR, "group_c_seed_metrics.csv"), "utf8").trim().split(/\r?\n/);
  const hdr = smLines[0].split(",");
  const iSh = hdr.indexOf("shock_name"), iArm = hdr.indexOf("arm_id"), iSt = hdr.indexOf("settled_count"), iFl = hdr.indexOf("failed_count");
  const counts = { REF_B2_S2: {}, MW_B4_S4: {} };
  for (let i = 1; i < smLines.length; i += 1) {
    const cols = smLines[i].split(",");
    const arm = cols[iArm], sh = cols[iSh];
    if (!counts[arm]) continue;
    if (!counts[arm][sh]) counts[arm][sh] = { worlds: 0, settled: 0, failed: 0 };
    counts[arm][sh].worlds += 1;
    counts[arm][sh].settled += Number(cols[iSt]);
    counts[arm][sh].failed += Number(cols[iFl]);
  }
  const shocksAll = ["BASE", "DEADLINE_RUSH", "SELLER_RETURN", "HEAVY_USE", "SLOW_DELIVERY"];
  const scopes = ["FIVE_SHOCK_EQ", ...shocksAll];
  const expected = [];
  for (const arm of ["REF_B2_S2", "MW_B4_S4"]) {
    for (const sc of scopes) {
      const shList = sc === "FIVE_SHOCK_EQ" ? shocksAll : [sc];
      let st = 0, fl = 0, nw = 0;
      for (const sh of shList) {
        st += counts[arm][sh].settled;
        fl += counts[arm][sh].failed;
        nw += counts[arm][sh].worlds;
      }
      const vc = st * 10 + fl * 15;
      for (let bps = 0; bps <= 500; bps += 1) {
        let fee = 0;
        for (const sh of shList) {
          for (const [p, c] of pf[arm][sh] || []) fee += Math.floor((p * bps) / 10000) * c;
        }
        expected.push({ arm, sc, bps, fee, vc, contrib: fee - vc, perWorld: (fee - vc) / nw });
      }
    }
  }
  assert.equal(expected.length, 6012);
  return expected;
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
  const chromeBin = await findChromeBinary();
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
    await cdp.send("Emulation.setDeviceMetricsOverride", {
      width: 1440,
      height: 900,
      deviceScaleFactor: 1,
      mobile: false,
    });
    await cdp.send("Page.navigate", { url: baseUrl });
    await cdp.waitFor(`document.querySelector("#btn-late-1s") && document.querySelector("#wb-clock")`);
    await checkLayoutHealth(cdp, ["#btn-late-1s", "#btn-submit-order", "#btn-reset-wb"]);

    // 1. 90s demo flow: 17:50:00 lock ORD-A @ 15 -> double-click idempotent -> late 1s prompts re-confirm -> lock ORD-B @ 11 -> D -> D+1 refund 40/0
    assert.equal(await cdp.evalJS(`document.querySelector("#wb-clock").textContent.trim()`), "2026-12-31 17:50:00");
    await cdp.evalJS(`document.querySelector('[data-guess="ORD-A"]').click()`);
    assert.ok((await cdp.evalJS(`document.querySelector("#guess-box").textContent`)).includes("猜对了"));

    await cdp.evalJS(`document.querySelector("#btn-submit-order").click()`);
    let walletTxt = await cdp.evalJS(`document.querySelector("#wb-wallet-strip").textContent`);
    assert.ok(walletTxt.includes("¥25.00") && walletTxt.includes("¥15.00"));
    await cdp.evalJS(`document.querySelector("#btn-submit-order").click()`);
    assert.ok((await cdp.evalJS(`document.querySelector("#wb-stage-note").textContent`)).includes("幂等保护生效"));
    checksPassed.push("desktop_hero_submit_and_idempotency");

    await cdp.evalJS(`document.querySelector("#btn-late-1s").click()`);
    assert.equal(await cdp.evalJS(`document.querySelector("#wb-clock").textContent.trim()`), "2026-12-31 17:50:01");
    assert.ok((await cdp.evalJS(`document.querySelector("#wb-oor-alert").textContent`)).includes("再次点击"));
    assert.ok((await cdp.evalJS(`document.querySelector("#late-1s-diff").textContent`)).includes("14,399"));
    await checkLayoutHealth(cdp, ["#btn-late-1s", "#btn-submit-order"]);
    await saveScreenshot(cdp, path.join(ASSETS_OUT, "v05_browser_desktop_workbench.png"));
    checksPassed.push("desktop_late_1s_reconfirm_prompt_and_screenshot");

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

    // Unmatched, passive 17, FIXED 6000, OOR, reset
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
    checksPassed.push("desktop_unmatched_passive_fixed_oor_reset");

    // 2. Calculator positive + negative (old default bug) + split-speed + 1pp + blank
    await cdp.evalJS(`document.querySelector('.nav-btn[data-tab="calculator"]').click()`);
    await cdp.waitFor(`document.querySelector("#calc-decision-box")`);
    assert.equal(await cdp.evalJS(`document.querySelector("#calc-decision-box").dataset.calcCode`), "BUY_SAVES");
    await cdp.evalJS(`document.querySelector('[data-calc-preset="infeasible_old"]').click()`);
    assert.equal(await cdp.evalJS(`document.querySelector("#calc-decision-box").dataset.calcCode`), "INFEASIBLE_EVEN_WITH_BUY");
    await cdp.evalJS(`document.querySelector('[data-calc-preset="split"]').click()`);
    assert.equal(await cdp.evalJS(`document.querySelector("#calc-decision-box").dataset.calcCode`), "CONDITIONAL_SPEED_SPLIT");
    await cdp.evalJS(`document.querySelector('[data-calc-preset="own_1pp"]').click()`);
    assert.equal(await cdp.evalJS(`document.querySelector("#calc-decision-box").dataset.calcCode`), "NO_BUY_OWN_SUFFICIENT");
    await cdp.evalJS(`document.querySelector('[data-calc-preset="blank"]').click()`);
    assert.equal(await cdp.evalJS(`document.querySelector("#calc-decision-box").dataset.calcCode`), "MISSING_SPEED");
    checksPassed.push("desktop_calculator_all_v051_cases");

    // 3. Research & Business: dynamic 0..500 thresholds, SLOW_DELIVERY 301/441 counterexample, 6,012 points exact check, screenshot #2
    await cdp.evalJS(`document.querySelector('.nav-btn[data-tab="research"]').click()`);
    await cdp.waitFor(`document.querySelector('[data-res-sub="business"]')`);
    await cdp.evalJS(`document.querySelector('[data-res-sub="business"]').click()`);
    assert.ok(!(await cdp.evalJS(`document.querySelector("#research-root").textContent`)).includes("3.01% 稳定反转"));
    assert.equal(await cdp.evalJS(`document.querySelector("#biz-r-contrib").textContent.trim()`), "+41.840 分");
    assert.equal(await cdp.evalJS(`document.querySelector("#biz-m-contrib").textContent.trim()`), "+12.645 分");
    assert.equal(await cdp.evalJS(`document.querySelector("#biz-mr-diff").textContent.trim()`), "-29.195 分");
    await saveScreenshot(cdp, path.join(ASSETS_OUT, "v05_browser_business_panel.png"));

    // SLOW_DELIVERY counterexample: 100 bps (-69.600), 301 bps (-21.258), dynamic button = 441 bps
    await cdp.evalJS(`(() => { const s = document.querySelector("#sel-shock-scope"); s.value = "SLOW_DELIVERY"; s.dispatchEvent(new Event("change")); })()`);
    assert.equal(await cdp.evalJS(`document.querySelector("#biz-m-contrib").textContent.trim()`), "-69.600 分");
    assert.ok((await cdp.evalJS(`document.querySelector("#btn-dyn-lead").textContent`)).includes("441 bps"));
    await cdp.evalJS(`(() => { const s = document.querySelector("#inp-bps"); s.value = "301"; s.dispatchEvent(new Event("input")); })()`);
    assert.equal(await cdp.evalJS(`document.querySelector("#biz-r-contrib").textContent.trim()`), "+230.008 分");
    assert.equal(await cdp.evalJS(`document.querySelector("#biz-m-contrib").textContent.trim()`), "+208.750 分");
    assert.equal(await cdp.evalJS(`document.querySelector("#biz-mr-diff").textContent.trim()`), "-21.258 分");

    // Switch back to FIVE_SHOCK_EQ & click dynamic 301 bps button
    await cdp.evalJS(`(() => { const s = document.querySelector("#sel-shock-scope"); s.value = "FIVE_SHOCK_EQ"; s.dispatchEvent(new Event("change")); })()`);
    assert.ok((await cdp.evalJS(`document.querySelector("#btn-dyn-lead").textContent`)).includes("301 bps"));
    await cdp.evalJS(`document.querySelector("#btn-dyn-lead").click()`);
    assert.equal(await cdp.evalJS(`document.querySelector("#biz-mr-diff").textContent.trim()`), "+0.652 分");

    // Reconcile ALL 6,012 points in browser against independent CSV computation
    const expected6012 = loadExpected6012Points();
    const mismatches = await cdp.evalJS(`(() => {
      const rows = ${JSON.stringify(expected6012)};
      const api = window.__TOKENX_V05_API__;
      const bad = [];
      for (const r of rows) {
        const g = api.computeExactFeeMetrics(r.arm, r.sc, r.bps, 10, 15);
        if (g.fee !== r.fee || g.cost !== r.vc || g.contrib !== r.contrib || Math.abs(g.contribPerWorld - r.perWorld) > 1e-12) {
          bad.push({ r, g });
          if (bad.length >= 5) break;
        }
      }
      return bad;
    })()`);
    assert.equal(mismatches.length, 0, `6012-point mismatches: ${JSON.stringify(mismatches)}`);

    await cdp.send("Page.reload", {});
    await cdp.waitFor(`document.querySelector("#panel-research.active")`);
    checksPassed.push("desktop_business_dynamic_thresholds_6012_points_and_refresh");

    // 4. Independent survey page
    await cdp.send("Page.navigate", { url: `${baseUrl}survey.html` });
    await cdp.waitFor(`document.querySelector("#q-consent")`);
    assert.ok(!(await cdp.evalJS(`document.body.innerText`)).includes("ORD-A"));
    checksPassed.push("desktop_survey_zero_anchoring");

    // 5. Mobile 390x844 + Screenshot #3
    await cdp.send("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 2, mobile: true });
    await cdp.send("Page.navigate", { url: baseUrl });
    await cdp.waitFor(`document.querySelector("#btn-late-1s")`);
    await checkLayoutHealth(cdp, ["#btn-late-1s", "#btn-submit-order"]);
    await cdp.evalJS(`document.querySelector("#btn-late-1s").click()`);
    await checkLayoutHealth(cdp, ["#btn-late-1s", "#btn-submit-order"]);
    await saveScreenshot(cdp, path.join(ASSETS_OUT, "v05_browser_mobile_workbench.png"));
    checksPassed.push("mobile_390px_zero_overflow_and_screenshot");

    // 6. Direct file:// offline double-click HTMLs
    await cdp.send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
    await cdp.send("Page.navigate", { url: pathToFileURL(path.join(OFFLINE_DIR, "tokenx_v05_offline.html")).href });
    await cdp.waitFor(`document.querySelector("#btn-late-1s")`);
    await cdp.evalJS(`document.querySelector("#btn-late-1s").click()`);
    assert.equal(await cdp.evalJS(`document.querySelector("#wb-clock").textContent.trim()`), "2026-12-31 17:50:01");
    await cdp.evalJS(`document.querySelector('.nav-btn[data-tab="calculator"]').click()`);
    await cdp.evalJS(`document.querySelector('[data-calc-preset="infeasible_old"]').click()`);
    assert.equal(await cdp.evalJS(`document.querySelector("#calc-decision-box").dataset.calcCode`), "INFEASIBLE_EVEN_WITH_BUY");
    assert.equal(await cdp.evalJS(`document.querySelector(".nav-link").getAttribute("href")`), "./tokenx_v05_survey.html");
    checksPassed.push("offline_file_protocol_main_zero_fetch");

    await cdp.send("Page.navigate", { url: pathToFileURL(path.join(OFFLINE_DIR, "tokenx_v05_survey.html")).href });
    await cdp.waitFor(`document.querySelector("#q-consent")`);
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
          points_reconciled: 6012,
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
