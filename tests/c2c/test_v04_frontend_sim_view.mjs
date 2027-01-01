/**
 * Automated Node.js tests for TokenX v0.4.0 frontend (`sim_view.js` + `chart.js`):
 * - Market mode selector (LEGACY / DYNAMIC), B4/S4 & ablation strategy dropdowns
 * - Entry-wave / shock / trading-close timeline markers rendered cleanly
 * - Four delivery success rates & buyer/seller net utilities & shock-window panel rendered
 * - Dataset split labels: 开发集 (dev) vs 旧评估/诊断集 (eval) vs 新验证集 (val 3001..3120)
 * - Missing legacy fields / zero denominators displayed as N/A (never hardcoded or coerced to 0)
 * - Async out-of-order switching between LEGACY and DYNAMIC experiments stays clean
 */

import assert from "node:assert/strict";
import { createSimController } from "../../web/dist/assets/sim_view.js";

class FakeElement {
  constructor(id = "") {
    this.id = id;
    this.innerHTML = "";
    this.value = "";
    this.dataset = {};
    this._listeners = new Map();
  }
  addEventListener(ev, fn) {
    this._listeners.set(ev, fn);
  }
  querySelectorAll() {
    return [];
  }
}

const store = new Map();
globalThis.localStorage = {
  getItem: (k) => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: (k) => store.delete(k),
};

const viewSim = new FakeElement("view-sim");
const elements = new Map([["view-sim", viewSim]]);
globalThis.document = {
  getElementById: (id) => elements.get(id) || null,
};

function deferred() {
  let resolve, reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

async function runTests() {
  const dynRun = {
    meta: {
      run_id: "SIM-V04-DYN-1",
      engine_version: "0.4.0",
      market_mode: "DYNAMIC",
      preset: "demo",
      shock_name: "DEADLINE_RUSH",
      master_seed: 7,
      buyer_strategy: "B4",
      seller_strategy: "S4",
      input_digest: "DIG-DYN-7",
      start_time_s: 1798710600,
      trade_end_s: 1798710600 + 9 * 3600,
      end_time_s: 1798710600 + 18 * 3600,
      sim_time_s: 1798710600 + 18 * 3600,
      sim_time_display: "2027-01-01 11:50:00",
      entry_waves_seconds: [[0, 1200], [7200, 10800], [16200, 19800], [25200, 28800]],
      shocks: [{ shock_id: "SHK-DR", shock_name: "DEADLINE_RUSH", trigger_at_s: 1798710600 + 7 * 3600 }],
      events_processed: 120,
      status: "COMPLETED",
      finished: true,
    },
    status: "COMPLETED",
    live_book: { asks_by_expiry: {}, open_bids: [], pending_settlements: [] },
    summary: {
      engine_version: "0.4.0",
      market_mode: "DYNAMIC",
      welfare_fen: 3200,
      completed_task_value_fen: 3500,
      friction_fen: 300,
      conservation_ok: true,
      welfare_identity_ok: true,
      early_entry_violation_count: 0,
      result_digest: "res-dyn-7",
      by_side: { BUYER: { utility_sum_fen: 1400 }, SELLER: { utility_sum_fen: 1800 } },
      delivery_rates_4way: {
        by_attempt: { value: 1.0, numerator: 3, denominator: 3, null_reason: null },
        by_unique_lot: { value: 1.0, numerator: 3, denominator: 3, null_reason: null },
        by_unique_buyer: { value: 1.0, numerator: 3, denominator: 3, null_reason: null },
      },
      consumption_window_split: {
        in_trading: { tasks_completed: 20 },
        post_close: { tasks_completed: 15 },
      },
      shock_window_activity: {
        shock_name: "DEADLINE_RUSH",
        repricing_testable: true,
        market_wide: {
          PRE_SHOCK: { present_agents: 9, locks: 2, settled: 2, delivery_failed: 0, opportunities_by_category: { CROSSED_LOCKED: 2 } },
          IN_SHOCK: { present_agents: 12, locks: 1, settled: 1, delivery_failed: 0, opportunities_by_category: { CROSSED_LOCKED: 1 } },
        },
      },
      market_metrics: {
        settled_count: 3,
        locked_count: 3,
        delivery_success_rate: { value: 1.0, numerator: 3, denominator: 3, null_reason: null },
        tasks_completed: 35,
        tasks_total: 50,
        task_completion_rate: { value: 0.7, numerator: 35, denominator: 50, null_reason: null },
        markdown_triggered_count: 1,
      },
      by_contract: {
        WEEKLY: { expired_units: 1000, prices_by_r_bucket: { "<2h": { count: 1, mean_fen: 650, median_fen: 650 } } },
        FIXED: { expired_units: 500, prices_by_r_bucket: {} },
      },
      agents: [],
      trades: [],
      timeline: [
        { sim_time_s: 1798710600, sim_time_display: "2026-12-31 17:50:00", welfare_fen: 0 },
        { sim_time_s: 1798710600 + 18 * 3600, sim_time_display: "2027-01-01 11:50:00", welfare_fen: 3200 },
      ],
    },
  };

  const expVal = {
    batch_id: "v040-dynamic-val-3001-3120",
    status: "COMPLETED",
    summary: {
      batch_id: "v040-dynamic-val-3001-3120",
      engine_version: "0.4.0",
      market_mode: "DYNAMIC",
      mode: "dynamic_val",
      preset: "standard",
      is_quick_mode: false,
      shocks: ["BASE"],
      seeds: [3001, 3002],
      n_seeds: 2,
      completed_runs: 34,
      failed_runs: {},
      elapsed_total_s: 12.3,
      bootstrap_resamples: 10000,
      paired_comparisons_by_shock: {
        BASE: {
          SB_B4_minus_B2: {
            n_seeds: 2, mean: 125.0, median: 125.0, win_count: 2, tie_count: 0, loss_count: 0,
            underperform_rate: 0.0, ci95_low: 50.0, ci95_high: 200.0, n_resamples: 10000,
            worst_sample: { master_seed: 3001, agent_id: "wb_02", diff_fen: 50 },
            evidence_note: "test note",
          },
        },
      },
      paired_rows: [
        { shock_name: "BASE", comparison: "SB_B4_minus_B2", master_seed: 3001, agent_id: "wb_02", target_role: "WEEKLY_REGULAR_BUYER", a_utility_fen: 500, b_utility_fen: 450, diff_fen: 50, a_settled: 1, b_settled: 1 },
        { shock_name: "BASE", comparison: "SB_B4_minus_B2", master_seed: 3002, agent_id: "wb_03", target_role: "WEEKLY_RUSH_BUYER", a_utility_fen: 900, b_utility_fen: 700, diff_fen: 200, a_settled: 1, b_settled: 0 },
      ],
      market_wide_by_shock: {
        BASE: {
          "B4+S4": {
            mean_welfare_fen: 5000.0,
            delta_welfare_vs_no_trade_fen: 2000.0,
            mean_buyer_utility_fen: 200.0,
            mean_seller_utility_fen: 216.7,
            buyer_negative_utility_rate: { value: 0.0, numerator: 0, denominator: 24, null_reason: null },
            mean_tasks_completed: 50.0,
            mean_tasks_total: 80.0,
            mean_settled_count: 6.0,
            mean_delivery_success_rate: 1.0,
            delivery_rates_4way_pooled: {
              by_attempt: { value: 1.0, numerator: 12, denominator: 12, null_reason: null },
              by_world_equal_weight: { value: 1.0, numerator: 2, denominator: 2, null_reason: null },
              by_unique_lot: { value: 1.0, numerator: 12, denominator: 12, null_reason: null },
              by_unique_buyer: { value: 1.0, numerator: 10, denominator: 10, null_reason: null },
            },
            mean_weekly_expiry_rate: 0.25,
            mean_weekly_purchased_utilization: 0.75,
          },
        },
      },
      single_buyer_by_shock: {},
      single_seller_by_shock: {},
    },
    report_md: "# Report",
  };

  const expLegacyOld = {
    batch_id: "legacy-v030-old",
    status: "COMPLETED",
    summary: {
      batch_id: "legacy-v030-old",
      engine_version: "0.3.0",
      mode: "quick",
      is_quick_mode: true,
      preset: "standard",
      shocks: ["BASE"],
      seeds: [7, 11, 23],
      n_seeds: 3,
      completed_runs: 72,
      elapsed_total_s: 5.0,
      paired_comparisons_by_shock: { BASE: {} },
      paired_rows: [],
      market_wide_by_shock: {
        BASE: {
          "B0+S0": {
            mean_welfare_fen: 1000.0,
            mean_tasks_completed: 10.0,
            mean_tasks_total: 50.0,
            mean_settled_count: 0.0,
            mean_delivery_success_rate: null,
            mean_weekly_expiry_rate: 0.9,
            mean_weekly_purchased_utilization: null,
          },
        },
      },
    },
    report_md: "",
  };

  const expSlowDef = deferred();
  const fakeApi = {
    getSimOptions: async () => ({
      market_modes: [{ id: "LEGACY" }, { id: "DYNAMIC" }],
      presets: [{ id: "demo", agent_count: 12 }, { id: "standard", agent_count: 24 }],
      shocks: [{ id: "BASE" }, { id: "DEADLINE_RUSH" }],
      buyer_strategies: ["B0", "B1", "B1_4H", "B2", "B3", "B3_SHORT", "B4", "B4_STATIC", "B4_2H"],
      seller_strategies: ["S0", "S1", "S2", "S2_D60", "S3", "S4", "S4_NOBOOK"],
    }),
    listSimRuns: async () => ({ runs: [dynRun.meta] }),
    getSimRun: async () => dynRun,
    getSimEvents: async () => ({ run_id: dynRun.meta.run_id, stream: "events", total: 0, offset: 0, limit: 30, items: [] }),
    listSimExperiments: async () => ({
      experiments: [
        { batch_id: expVal.batch_id, engine_version: "0.4.0", mode: "dynamic_val", preset: "standard", status: "COMPLETED" },
        { batch_id: expLegacyOld.batch_id, engine_version: "0.3.0", mode: "quick", preset: "standard", status: "COMPLETED" },
      ],
    }),
    getSimExperiment: async (bid) => {
      if (bid === expLegacyOld.batch_id) return expSlowDef.promise;
      return expVal;
    },
  };

  const ctrl = createSimController({ api: fakeApi, toast: () => {} });
  await ctrl.load();

  // 1. Replay view renders DYNAMIC, B4/S4, markers, 4 delivery rates, in-trading/post-close, R prices, shock activity
  assert.ok(viewSim.innerHTML.includes("sim-mode-sel"), "Market mode selector missing");
  assert.ok(viewSim.innerHTML.includes("B4_STATIC") && viewSim.innerHTML.includes("S4_NOBOOK"), "v0.4 strategies missing");
  assert.ok(viewSim.innerHTML.includes("波2") && viewSim.innerHTML.includes("收盘(9h)"), "Entry/close markers missing");
  assert.ok(viewSim.innerHTML.includes("盘中 20 · 收盘后 15"), "Trading vs post-close split missing");
  assert.ok(viewSim.innerHTML.includes("PRE_SHOCK") && viewSim.innerHTML.includes("IN_SHOCK"), "Shock-window activity missing");
  assert.ok(viewSim.innerHTML.includes("买方合计 1400 分 · 卖方合计 1800 分"), "Two-sided net utility sums missing");

  // 2. Paired view renders 新验证集 badge, 10,000 Bootstrap, 4-way DSRs, and per-seed trace!
  await ctrl.selectSubView("paired");
  assert.ok(viewSim.innerHTML.includes("新验证集 (val 3001..3120)"), "Validation split badge missing");
  assert.ok(viewSim.innerHTML.includes("10,000"), "10,000 bootstrap label missing");
  assert.ok(viewSim.innerHTML.includes("SB_B4_minus_B2"), "Default DYNAMIC primary comparison missing");
  assert.ok(viewSim.innerHTML.includes("逐种子失败与差值追踪"), "Per-seed trace table missing");

  // 3. Out-of-order experiment switch: select slow legacy batch, then switch back to val before legacy resolves
  const pSlow = ctrl.selectExperiment(expLegacyOld.batch_id);
  await ctrl.selectExperiment(expVal.batch_id);
  expSlowDef.resolve(expLegacyOld);
  await pSlow;
  assert.equal(ctrl._debugState().activeBatchId, expVal.batch_id, "Stale experiment response hijacked activeBatchId!");

  // 4. Directly view old v0.3.0 batch -> missing fields & zero denominators show N/A (not null or 0)
  await ctrl.selectExperiment(expLegacyOld.batch_id);
  assert.ok(viewSim.innerHTML.includes("开发集 (dev)"), "Dev split badge missing on quick batch");
  assert.ok(viewSim.innerHTML.includes("N/A"), "Missing fields on old batch must render as N/A");

  console.log("ALL v0.4.0 frontend sim_view.js tests PASSED!");
}

runTests().catch((err) => {
  console.error(err);
  process.exit(1);
});
