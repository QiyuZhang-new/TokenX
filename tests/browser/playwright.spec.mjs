#!/usr/bin/env node
/**
 * TokenX v0.5.2 Reproducible Playwright Real Chromium E2E Suite (project devDependency, zero NODE_PATH).
 *
 * Verifies:
 *  - /TokenX/ subpath on Desktop (1440x900) & Mobile (390x844), zero errors/404s/outbound/overflow
 *  - 90s demo flow: 17:50:00 lock ORD-A @ 15 -> late 1s opens preview & prompts re-confirm ->
 *    re-confirm locks ORD-B @ 11 -> at D still pending -> D+1s timeout refunds to 40.00 & frozen 0.00
 *  - Calculator positive (save ¥4, max bid ¥19) & negative (old 3.5h*8=28<35 infeasible, split-speed, 1pp idle 29pp)
 *  - Business panel dynamic 0..500 bps scan: SLOW_DELIVERY 301 bps (-21.258) & 441 bps sustained,
 *    FIVE_SHOCK_EQ 301 bps sustained, zero hardcoded "3.01% 稳定反转", AND exact 6,012-point reconciliation
 *    (2 arms x 6 scopes x 501 bps at default 10/15 cost) directly against evidence_v05/public CSVs!
 *  - Hash route refresh (#calculator, #research), survey.html zero-anchoring, and direct file:// offline HTMLs.
 */

import assert from "node:assert/strict";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { chromium } from "playwright";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "..", "..");
const SITE_DIR = path.join(REPO_ROOT, "site");
const OFFLINE_DIR = path.join(REPO_ROOT, "offline");
const PUBLIC_DIR = path.join(REPO_ROOT, "evidence_v05", "public");

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
};

function startSubpathServer() {
  return new Promise((resolve) => {
    const server = http.createServer((req, res) => {
      const u = (req.url || "/").split("?")[0].split("#")[0];
      if (u === "/TokenX") {
        res.writeHead(302, { Location: "/TokenX/" });
        res.end();
        return;
      }
      if (!u.startsWith("/TokenX/")) {
        console.error("Missing static resource", u);
        res.writeHead(404);
        res.end("404 outside /TokenX/");
        return;
      }
      const rel = u.slice("/TokenX/".length) || "index.html";
      const fp = path.resolve(SITE_DIR, rel);
      if (!fp.startsWith(SITE_DIR) || !fs.existsSync(fp) || fs.statSync(fp).isDirectory()) {
        console.error("Missing static resource", u);
        res.writeHead(404);
        res.end("404");
        return;
      }
      res.writeHead(200, { "Content-Type": MIME[path.extname(fp)] || "application/octet-stream" });
      fs.createReadStream(fp).pipe(res);
    });
    server.listen(0, "127.0.0.1", () => resolve({ server, port: server.address().port }));
  });
}

function loadExpected6012PointsFromCsv() {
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

async function main() {
  const { server, port } = await startSubpathServer();
  const baseUrl = `http://127.0.0.1:${port}/TokenX/`;
  const launchOpts = { headless: true };
  if (process.env.CHROME_BIN && fs.existsSync(process.env.CHROME_BIN)) {
    launchOpts.executablePath = process.env.CHROME_BIN;
  }
  const browser = await chromium.launch(launchOpts);
  const errors = [];

  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
    page.on("console", (m) => { if (m.type() === "error") errors.push(`console.error: ${m.text()} at ${m.location().url}`); });
    page.on("response", (r) => { if (r.status() >= 400) errors.push(`HTTP ${r.status()} ${r.url()}`); });
    page.on("request", (req) => {
      const u = req.url();
      if (!u.startsWith(`http://127.0.0.1:${port}/`) && !u.startsWith("file://") && !u.startsWith("blob:") && !u.startsWith("data:")) {
        errors.push(`Outbound request: ${u}`);
      }
    });

    // 1. Desktop /TokenX/ + 90s demo flow (lock A 15 -> late 1s new preview prompt -> lock B 11 -> D -> D+1 refund 40/0)
    await page.goto(baseUrl, { waitUntil: "networkidle" });
    const buildMeta = await page.getAttribute('meta[name="tokenx-build"]', "content");
    assert.ok(buildMeta && buildMeta.startsWith("v0.5.2-"), `Missing v0.5.2 build meta: ${buildMeta}`);

    await page.click("#btn-submit-order");
    assert.ok((await page.textContent("#wb-stage-badge")).includes("ORD-A"));
    await page.click("#btn-submit-order");
    assert.ok((await page.textContent("#wb-stage-note")).includes("幂等保护生效"));

    await page.click("#btn-late-1s");
    assert.equal((await page.textContent("#wb-clock")).trim(), "2026-12-31 17:50:01");
    assert.ok((await page.textContent("#wb-oor-alert")).includes("再次点击"));
    await page.click("#btn-submit-order");
    assert.ok((await page.textContent("#wb-stage-badge")).includes("ORD-B"));
    assert.ok((await page.textContent("#wb-wallet-strip")).includes("¥29.00"));
    await page.click('[data-stage="at_D"]');
    assert.ok((await page.textContent("#wb-stage-badge")).includes("仍处于待交割"));
    await page.click('[data-stage="timeout"]');
    const afterTo = await page.textContent("#wb-wallet-strip");
    assert.ok(afterTo.includes("¥40.00") && afterTo.includes("¥0.00"));

    // 2. Calculator positive + old default bug infeasible + split-speed + 1pp + hash refresh
    await page.click('.nav-btn[data-tab="calculator"]');
    assert.equal(await page.getAttribute("#calc-decision-box", "data-calc-code"), "BUY_SAVES");
    await page.click('[data-calc-preset="infeasible_old"]');
    assert.equal(await page.getAttribute("#calc-decision-box", "data-calc-code"), "INFEASIBLE_EVEN_WITH_BUY");
    await page.click('[data-calc-preset="split"]');
    assert.equal(await page.getAttribute("#calc-decision-box", "data-calc-code"), "CONDITIONAL_SPEED_SPLIT");
    await page.click('[data-calc-preset="own_1pp"]');
    assert.equal(await page.getAttribute("#calc-decision-box", "data-calc-code"), "NO_BUY_OWN_SUFFICIENT");
    await page.reload({ waitUntil: "networkidle" });
    assert.ok(await page.isVisible("#panel-calculator.active"));

    // 3. Research & Business: SLOW_DELIVERY counterexample -> FIVE_SHOCK_EQ -> 6,012-point exact match
    await page.click('.nav-btn[data-tab="research"]');
    await page.click('[data-res-sub="business"]');
    assert.ok(!(await page.textContent("#research-root")).includes("3.01% 稳定反转"), "Hardcoded label must be removed");
    assert.equal((await page.textContent("#biz-r-contrib")).trim(), "+41.840 分");
    assert.equal((await page.textContent("#biz-m-contrib")).trim(), "+12.645 分");
    assert.ok((await page.textContent("#btn-dyn-lead")).includes("301 bps"));

    await page.selectOption("#sel-shock-scope", "SLOW_DELIVERY");
    assert.equal((await page.textContent("#biz-m-contrib")).trim(), "-69.600 分");
    assert.ok((await page.textContent("#btn-dyn-lead")).includes("441 bps"));
    await page.evaluate(() => {
      const s = document.querySelector("#inp-bps");
      s.value = "301";
      s.dispatchEvent(new Event("input"));
    });
    assert.equal((await page.textContent("#biz-r-contrib")).trim(), "+230.008 分");
    assert.equal((await page.textContent("#biz-m-contrib")).trim(), "+208.750 分");
    assert.equal((await page.textContent("#biz-mr-diff")).trim(), "-21.258 分");

    await page.selectOption("#sel-shock-scope", "FIVE_SHOCK_EQ");
    await page.click("#btn-dyn-lead");
    assert.equal((await page.textContent("#biz-mr-diff")).trim(), "+0.652 分");

    // Exhaustive 6,012-point browser vs raw CSV check!
    const expected6012 = loadExpected6012PointsFromCsv();
    const browserMismatches = await page.evaluate((expRows) => {
      const bad = [];
      const api = window.__TOKENX_V05_API__;
      for (const row of expRows) {
        const got = api.computeExactFeeMetrics(row.arm, row.sc, row.bps, 10, 15);
        if (got.fee !== row.fee || got.cost !== row.vc || got.contrib !== row.contrib || Math.abs(got.contribPerWorld - row.perWorld) > 1e-12) {
          bad.push({ row, got });
          if (bad.length >= 5) break;
        }
      }
      return bad;
    }, expected6012);
    assert.equal(browserMismatches.length, 0, `6012-point mismatch: ${JSON.stringify(browserMismatches)}`);

    // Real pointer/key paths catch DOM replacement bugs that fill() and synthetic input miss.
    await page.click('[data-tab="workbench"]');
    await page.click("#btn-reset-wb");
    for (const state of ["ORD-A", "尚未冻结", "ORD-B", "仍处于待交割", "全额退款"]) {
      await page.click("#guide-next");
      assert.ok((await page.textContent("#wb-stage-badge")).includes(state));
    }
    assert.equal(await page.isDisabled("#btn-submit-order"), true);
    await page.click("#guide-next");
    const work = page.locator("#c-work");
    for (const val of ["15", "35", "3.5", "3.25", "0.5", "20", "12.5"]) {
      await work.press("Control+a");
      await work.press("Backspace");
      await work.pressSequentially(val);
      assert.equal(await work.inputValue(),val);
    }
    await work.press("Backspace"); await work.press("7");
    assert.equal(await work.inputValue(),"12.7");
    await work.press("Control+a"); await work.pressSequentially("1");
    for (const [id,v] of Object.entries({rem:0,wait:10,slow:6,fast:6,need:5})) await page.fill("#c-"+id,String(v));
    assert.equal(await page.getAttribute("#calc-decision-box","data-calc-code"),"BUY_SAVES");
    await page.click('[data-tab="business"]');
    for (const id of ["bps","cok","cfail"]) {
      await page.click("#btn-biz-reset");
      const slider = page.locator("#inp-"+id);
      await slider.scrollIntoViewIfNeeded();
      const rect = await slider.boundingBox();
      const max = Number(await slider.getAttribute("max")), start = Number(await slider.inputValue());
      const dragTo = v => page.mouse.move(rect.x+8+(rect.width-16)*v/max,rect.y+rect.height/2);
      await dragTo(start); await page.mouse.down();
      for (let i=1; i<=6; i++) await dragTo(start+(0.8*max-start)*i/6);
      await page.mouse.up();
      const after = Number(await slider.inputValue());
      assert.ok(Math.abs(after-0.8*max)<=1, id+" drag stopped at "+after);
      await slider.press("ArrowLeft"); assert.equal(Number(await slider.inputValue()),after-1);
    }
    const costs = async (id,v) => page.locator("#inp-"+id).evaluate((s,x)=>{
      s.value = String(x); s.dispatchEvent(new Event("input",{bubbles:true}));
    },v);
    await costs("cok",15); await costs("cfail",44); await costs("bps",499);
    assert.ok((await page.textContent("#btn-dyn-lead")).includes("回落"));
    assert.equal(await page.textContent("#biz-mr-diff"),"+0.088 分");
    await page.click('[data-bps="500"]');
    assert.equal(await page.textContent("#biz-mr-diff"),"-0.203 分");
    await page.click("#btn-slow");
    const deltas = () => page.locator("#biz-pairs tr").evaluateAll(rows=>rows.map(r=>+r.dataset.delta));
    assert.deepEqual(await deltas(),[-4912,4170,-219,-1590]);
    await page.click("#btn-biz-reset");
    await page.click('[data-bps="0"]');
    assert.equal((await deltas())[0],0);
    await page.click('[data-bps="100"]');
    await page.click('[data-grouping="hours"]');
    assert.deepEqual(await deltas(),[-7325,-1921,-8271]);
    await page.selectOption("#sel-shock-scope","SELLER_RETURN");
    assert.ok((await page.textContent("#biz-market")).includes("8608.750"));
    await page.selectOption("#sel-shock-scope","BASE");
    assert.ok((await page.textContent("#biz-market")).includes("3893.750"));
    assert.ok((await page.textContent("#btn-dyn-lead")).includes("257 bps"));
    await page.click("#btn-biz-reset");

    await page.reload({ waitUntil: "networkidle" });
    assert.ok(await page.isVisible("#panel-research.active"));

    // 4. Mobile 390x844 overflow check
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(baseUrl, { waitUntil: "networkidle" });
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    assert.ok(overflow <= 1, `Mobile horizontal overflow: ${overflow}`);

    // 5. Survey zero-anchoring
    await page.goto(`${baseUrl}survey.html`, { waitUntil: "networkidle" });
    assert.ok(!(await page.textContent("body")).includes("ORD-A"));

    // 6. Direct file:// offline HTMLs (if offline/ exists in checkout)
    const offlineMain = path.join(OFFLINE_DIR, "tokenx_v05_offline.html");
    if (fs.existsSync(offlineMain)) {
      await page.setViewportSize({ width: 1440, height: 900 });
      await page.goto(pathToFileURL(offlineMain).href, { waitUntil: "load" });
      await page.click("#btn-late-1s");
      assert.equal((await page.textContent("#wb-clock")).trim(), "2026-12-31 17:50:01");
      await page.click('.nav-btn[data-tab="calculator"]');
      await page.click('[data-calc-preset="infeasible_old"]');
      assert.equal(await page.getAttribute("#calc-decision-box", "data-calc-code"), "INFEASIBLE_EVEN_WITH_BUY");
      const surveyHref = await page.getAttribute(".nav-link", "href");
      assert.equal(surveyHref, "./tokenx_v05_survey.html");
      await page.click(".nav-link");
      const frame = page.frameLocator("#survey-dialog iframe");
      await frame.locator("#q-consent").waitFor({state:"visible", timeout:6000});
      assert.equal(await frame.locator("#q-consent").inputValue(), "");
      assert.equal(await frame.locator("#btn-export-csv").isDisabled(),true);
      await frame.locator("#q-consent").selectOption("1");
      assert.ok(await frame.locator("#sec-screen").isVisible());
      await page.click("#survey-dialog form button");
      assert.ok(!(await page.isVisible("#survey-dialog")));
    }

    assert.equal(errors.length, 0, `Browser errors: ${errors.join("; ")}`);
    console.log(
      JSON.stringify({
        ok: true,
        runner: "playwright.spec.mjs",
        build_marker: buildMeta,
        points_reconciled: 6012,
        mobile_overflow: overflow,
        errors: 0,
      })
    );
  } finally {
    await browser.close();
    server.close();
  }
}

main().catch((e) => {
  console.error("[playwright.spec.mjs] FAILED:", e);
  process.exit(1);
});
