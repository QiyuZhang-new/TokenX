/**
 * TokenX v0.4.2 — 「仿真与回测」交互式前端模块（零 CDN，纯读后端真实 API 结果，支持 LEGACY/DYNAMIC、A/B/C/D/E 五组批次、B4_1H 与消融/S4、原子后台作业状态与导出就绪性一致性、四口径履约率、防连续创建乱序与旧版 N/A 标明）。
 */

import { renderPairedDiffSvg, renderUtilityTimelineSvg } from "./chart.js";

function esc(val) {
  return String(val ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function fmtFen(fen) {
  if (fen === null || fen === undefined) return "N/A";
  return `${Number(fen).toFixed(Number.isInteger(Number(fen)) ? 0 : 1)} 分`;
}

function fmtSignedFen(fen) {
  if (fen === null || fen === undefined) return "N/A";
  const n = Number(fen);
  const s = n > 0 ? "+" : "";
  return `${s}${Number.isInteger(n) ? n : n.toFixed(1)} 分`;
}

function fmtPct(v, missingLabel = "N/A") {
  if (v === null || v === undefined) return missingLabel;
  return `${(Number(v) * 100).toFixed(2)}%`;
}

function fmtRateOrReason(obj, legacyMissing = false) {
  if (obj === undefined) {
    return legacyMissing ? "N/A（旧版不可用）" : "N/A";
  }
  if (obj === null) return "N/A";
  if (typeof obj === "number") return fmtPct(obj);
  if (obj.value === null || obj.value === undefined) {
    return `N/A (${obj.null_reason || "无分母"})`;
  }
  return fmtPct(obj.value);
}

function classifyDatasetSplit(summ) {
  if (!summ) return { label: "N/A", cls: "badge-muted", stage: "未知", nature: "未知" };
  const seeds = summ.seeds || [];
  const mode = String(summ.mode || "");
  if (summ.is_quick_mode || mode.includes("quick") || (seeds.length > 0 && seeds.every((s) => [7, 11, 23].includes(Number(s))))) {
    return { label: "开发集 (dev)", cls: "badge-warn", stage: "开发冒烟", nature: "探索/不作推断" };
  }
  if (mode === "group_c_oos" || (seeds.length > 0 && Math.min(...seeds) >= 4001 && Math.max(...seeds) <= 4120)) {
    return { label: "C 组全新样本外 (4001–4120 · 五情景主检验)", cls: "badge-pos", stage: "C 组确认性主检验", nature: "全新样本外 (确认性)" };
  }
  if (mode === "group_e_supplement" || summ.group_e_summary) {
    return { label: "E 组补充探索 (5001–5064 · 事后机制)", cls: "badge-warn", stage: "E 组事后补充探索", nature: "事后探索（名义区间）" };
  }
  if (mode === "group_d_shift" || (seeds.length > 0 && Math.min(...seeds) >= 5001)) {
    return { label: "D 组分布变化压力集 (5001–5064)", cls: "badge-warn", stage: "D 组压力测试", nature: "探索性分布变化" };
  }
  if (mode === "group_b_ablation") {
    return { label: "B 组补充消融 (3001–3120 · 已看过样本)", cls: "badge-weekly", stage: "B 组事后消融", nature: "事后机制诊断" };
  }
  if (mode === "dynamic_val" || (seeds.length > 0 && Math.min(...seeds) >= 3001)) {
    return { label: "新验证集 (val 3001..3120)", cls: "badge-pos", stage: "A 组基线回归", nature: "v0.4.0 冻结验证集" };
  }
  return { label: "旧评估/诊断集 (eval)", cls: "badge-weekly", stage: "A 组基线回归", nature: "历史基线评估集" };
}

export function createSimController({ api, toast }) {
  const state = {
    subView: "replay", // replay | agent | paired
    options: null,
    form: {
      marketMode: "LEGACY",
      preset: "demo",
      shockName: "BASE",
      masterSeed: 7,
      buyerStrategy: "B2",
      sellerStrategy: "S2",
    },
    runs: [],
    activeRunId: localStorage.getItem("tokenx_sim_run_id") || "",
    activeRun: null,
    eventsStream: "events",
    eventsOffset: 0,
    eventsLimit: 30,
    eventsPage: null,
    selectedAgentId: "",
    agentDetail: null,
    agentCompare: null,
    experiments: [],
    activeBatchId: localStorage.getItem("tokenx_sim_batch_id") || "",
    activeExperiment: null,
    pairedShock: "BASE",
    pairedComp: "SB_B2_minus_B1",
    pollTimer: null,
    // Unified user-intent & per-resource request generation counters to discard stale / out-of-order async responses!
    userIntentGen: 0,
    runReqGen: 0,
    agentReqGen: 0,
    compareReqGen: 0,
    expReqGen: 0,
    eventsReqGen: 0,
  };

  function clearPoll() {
    if (state.pollTimer) {
      clearTimeout(state.pollTimer);
      state.pollTimer = null;
    }
  }

  function invalidateRunDependentState() {
    clearPoll();
    state.agentReqGen += 1;
    state.compareReqGen += 1;
    state.eventsReqGen += 1;
    state.eventsOffset = 0;
    state.eventsPage = null;
    state.agentDetail = null;
    state.agentCompare = null;
  }

  function schedulePollIfActive() {
    clearPoll();
    const runBusy = state.activeRun && state.activeRun.status === "RUNNING";
    const expBusy =
      state.activeExperiment &&
      (state.activeExperiment.status === "RUNNING" || state.activeExperiment.status === "ACCEPTED");
    if (!runBusy && !expBusy) return;
    const pollRunId = state.activeRunId;
    const pollBatchId = state.activeBatchId;
    const pollIntentGen = state.userIntentGen;
    state.pollTimer = setTimeout(async () => {
      try {
        if (runBusy && pollRunId && state.activeRunId === pollRunId && state.userIntentGen === pollIntentGen) {
          await loadActiveRun(pollRunId, { preserveAgentCompare: true, expectedIntentGen: pollIntentGen });
        }
        if (expBusy && pollBatchId && state.activeBatchId === pollBatchId) {
          await loadActiveExperiment(pollBatchId);
        }
        if (state.userIntentGen === pollIntentGen) {
          render();
          schedulePollIfActive();
        }
      } catch (_err) {
        clearPoll();
      }
    }, 600);
  }

  async function loadActiveRun(runId, { preserveAgentCompare = false, expectedIntentGen } = {}) {
    const gen = ++state.runReqGen;
    const intentGen = expectedIntentGen !== undefined ? expectedIntentGen : state.userIntentGen;
    if (!runId) {
      state.activeRunId = "";
      state.activeRun = null;
      invalidateRunDependentState();
      return;
    }
    const switchingRun = state.activeRunId !== runId;
    state.activeRunId = runId;
    localStorage.setItem("tokenx_sim_run_id", runId);
    if (switchingRun || !preserveAgentCompare) {
      invalidateRunDependentState();
    }

    const [runData, evData] = await Promise.all([
      api.getSimRun(runId),
      api.getSimEvents(runId, {
        stream: state.eventsStream,
        offset: state.eventsOffset,
        limit: state.eventsLimit,
      }),
    ]);

    // Guard against stale / out-of-order run fetch or newer createRun/selectRun user intent
    if (gen !== state.runReqGen || intentGen !== state.userIntentGen || state.activeRunId !== runId) {
      return;
    }
    state.activeRun = runData;
    state.eventsPage = evData;

    const agents = (runData.summary && runData.summary.agents) || [];
    if (agents.length && !agents.some((a) => a.agent_id === state.selectedAgentId)) {
      state.selectedAgentId = agents[0].agent_id;
      state.agentDetail = null;
      state.agentCompare = null;
    }
    if (state.agentCompare) {
      const expectedDigest = runData.meta && runData.meta.input_digest;
      if (
        state.agentCompare.run_id !== runId ||
        state.agentCompare.agent_id !== state.selectedAgentId ||
        (expectedDigest && state.agentCompare.input_digest && state.agentCompare.input_digest !== expectedDigest)
      ) {
        state.agentCompare = null;
      }
    }
    if (state.subView === "agent" && state.selectedAgentId) {
      await loadAgentDetail(runId, state.selectedAgentId);
    }
  }

  async function loadAgentDetail(runId, agentId) {
    const gen = ++state.agentReqGen;
    const expectedDigest = state.activeRun && state.activeRun.meta && state.activeRun.meta.input_digest;
    const det = await api.getSimAgentDetail(runId, agentId);
    if (
      gen !== state.agentReqGen ||
      state.activeRunId !== runId ||
      state.selectedAgentId !== agentId ||
      (expectedDigest && det.input_digest && det.input_digest !== expectedDigest)
    ) {
      return;
    }
    state.agentDetail = det;
  }

  async function loadActiveExperiment(batchId) {
    const gen = ++state.expReqGen;
    if (!batchId) {
      state.activeBatchId = "";
      state.activeExperiment = null;
      return;
    }
    const switching = state.activeBatchId !== batchId;
    state.activeBatchId = batchId;
    localStorage.setItem("tokenx_sim_batch_id", batchId);
    if (switching) {
      state.activeExperiment = null;
    }
    const expData = await api.getSimExperiment(batchId);
    // Guard against out-of-order experiment response
    if (gen !== state.expReqGen || state.activeBatchId !== batchId) {
      return;
    }
    state.activeExperiment = expData;
    const summ = expData && expData.summary;
    if (summ) {
      const shocks = summ.shocks || [];
      const gd = summ.group_d_summary && summ.group_d_summary.comparisons;
      const ge = summ.group_e_summary && summ.group_e_summary.within_batch_comparisons;
      if (gd && Object.keys(gd).length) {
        state.pairedShock = "GROUP_D";
        const gdKeys = Object.keys(gd);
        if (!gdKeys.includes(state.pairedComp)) {
          state.pairedComp = gdKeys[0];
        }
      } else if (ge && Object.keys(ge).length) {
        state.pairedShock = "GROUP_E";
        const geKeys = Object.keys(ge);
        if (!geKeys.includes(state.pairedComp)) {
          state.pairedComp = geKeys[0];
        }
      } else {
        if (shocks.length && !shocks.includes(state.pairedShock)) {
          state.pairedShock = shocks[0];
        }
        const comps = Object.keys((summ.paired_comparisons_by_shock || {})[state.pairedShock] || {});
        if (comps.length && !comps.includes(state.pairedComp)) {
          const preferred = summ.market_mode === "DYNAMIC" ? "SB_B4_minus_B2" : "SB_B2_minus_B1";
          state.pairedComp = comps.includes(preferred) ? preferred : comps[0];
        }
      }
    }
  }

  async function load() {
    clearPoll();
    const [opts, runsResp, expsResp] = await Promise.all([
      state.options ? Promise.resolve(state.options) : api.getSimOptions(),
      api.listSimRuns(),
      api.listSimExperiments(),
    ]);
    state.options = opts;
    state.runs = runsResp.runs || [];
    state.experiments = expsResp.experiments || [];

    if (state.activeRunId && !state.runs.some((r) => r.run_id === state.activeRunId)) {
      state.activeRunId = "";
    }
    if (!state.activeRunId && state.runs.length) {
      state.activeRunId = state.runs[0].run_id;
    }
    if (state.activeRunId) {
      await loadActiveRun(state.activeRunId);
    }

    if (state.activeBatchId && !state.experiments.some((e) => e.batch_id === state.activeBatchId)) {
      state.activeBatchId = "";
    }
    if (!state.activeBatchId && state.experiments.length) {
      state.activeBatchId = state.experiments[0].batch_id;
    }
    if (state.activeBatchId) {
      await loadActiveExperiment(state.activeBatchId);
    }

    render();
    schedulePollIfActive();
  }

  async function createRun(formOverride = null) {
    const req = formOverride ? { ...state.form, ...formOverride } : { ...state.form };
    // Allocate monotonic user-intent generation BEFORE async request so consecutive createRun calls never reorder!
    const intentGen = ++state.userIntentGen;
    state.runReqGen += 1;
    clearPoll();
    try {
      const res = await api.createSimRun(req);
      const newRunId = res.meta.run_id;

      // Always refresh history list so backend-created runs remain selectable even if superseded!
      const runsResp = await api.listSimRuns();
      state.runs = runsResp.runs || [];

      if (intentGen !== state.userIntentGen) {
        // Superseded by a newer createRun or selectRun: keep active run / localStorage untouched, only refresh history UI!
        render();
        return res;
      }

      // Latest user intent: drop stale run/compare state, commit new activeRunId & localStorage, load & render.
      invalidateRunDependentState();
      state.selectedAgentId = "";
      state.activeRunId = newRunId;
      localStorage.setItem("tokenx_sim_run_id", newRunId);
      toast(`已创建仿真 ${newRunId}${req.autoRun ? "（后台运行中）" : "（已暂停）"}`, "ok");
      await loadActiveRun(newRunId, { expectedIntentGen: intentGen });
      if (intentGen !== state.userIntentGen) {
        return res;
      }
      render();
      schedulePollIfActive();
      return res;
    } catch (err) {
      if (intentGen === state.userIntentGen) {
        toast(err.message, "err");
      }
      throw err;
    }
  }

  async function selectRun(runId) {
    if (!runId) return;
    const intentGen = ++state.userIntentGen;
    invalidateRunDependentState();
    await loadActiveRun(runId, { expectedIntentGen: intentGen });
    if (intentGen !== state.userIntentGen) return;
    render();
    schedulePollIfActive();
  }

  async function selectSubView(subView) {
    state.subView = subView;
    if (state.subView === "agent" && state.activeRunId && state.selectedAgentId) {
      await loadAgentDetail(state.activeRunId, state.selectedAgentId);
    }
    render();
  }

  async function selectAgent(agentId) {
    state.selectedAgentId = agentId;
    state.agentCompare = null;
    state.agentDetail = null;
    state.compareReqGen += 1;
    if (state.activeRunId && agentId) {
      await loadAgentDetail(state.activeRunId, agentId);
    }
    render();
  }

  async function runAgentCompare() {
    if (!state.activeRunId || !state.selectedAgentId) return null;
    const reqRunId = state.activeRunId;
    const reqAgentId = state.selectedAgentId;
    const reqDigest = state.activeRun && state.activeRun.meta && state.activeRun.meta.input_digest;
    const gen = ++state.compareReqGen;
    try {
      toast(`正在同场景下重跑 ${reqAgentId} 的全策略对照...`, "ok");
      const cmp = await api.compareSimAgent(reqRunId, reqAgentId);
      // Strict guard: verify generation + current run_id + current agent_id + current input_digest!
      const curDigest = state.activeRun && state.activeRun.meta && state.activeRun.meta.input_digest;
      if (
        gen !== state.compareReqGen ||
        state.activeRunId !== reqRunId ||
        state.selectedAgentId !== reqAgentId ||
        cmp.run_id !== state.activeRunId ||
        cmp.agent_id !== state.selectedAgentId ||
        (reqDigest && cmp.input_digest && cmp.input_digest !== reqDigest) ||
        (curDigest && cmp.input_digest && cmp.input_digest !== curDigest)
      ) {
        return null;
      }
      state.agentCompare = cmp;
      render();
      return cmp;
    } catch (err) {
      if (gen === state.compareReqGen && state.activeRunId === reqRunId) {
        toast(err.message, "err");
      }
      return null;
    }
  }

  async function selectExperiment(batchId) {
    if (!batchId) return;
    clearPoll();
    await loadActiveExperiment(batchId);
    render();
    schedulePollIfActive();
  }

  function renderToolbar() {
    const opts = state.options || { market_modes: [], presets: [], shocks: [], buyer_strategies: [], seller_strategies: [] };
    const mmodes = (opts.market_modes && opts.market_modes.length)
      ? opts.market_modes
      : [
          { id: "LEGACY", label: "LEGACY（9h 初始全入场）" },
          { id: "DYNAMIC", label: "DYNAMIC（9h 持续交易 + 9h 消费尾窗）" },
        ];
    const f = state.form;
    const run = state.activeRun;
    const runStatus = run ? run.status : "NONE";
    const isReadonly = runStatus === "LEGACY_READONLY";

    return `
      <div class="sim-toolbar">
        <div class="field">
          <label>市场模式</label>
          <select id="sim-mode-sel">
            ${mmodes.map((m) => `<option value="${esc(m.id)}" ${f.marketMode === m.id ? "selected" : ""}>${esc(m.id)}</option>`).join("")}
          </select>
        </div>
        <div class="field">
          <label>冲击情景</label>
          <select id="sim-shock-sel">
            ${opts.shocks.map((s) => `<option value="${esc(s.id)}" ${f.shockName === s.id ? "selected" : ""}>${esc(s.id)}</option>`).join("")}
          </select>
        </div>
        <div class="field">
          <label>市场规模</label>
          <select id="sim-preset-sel">
            ${opts.presets.map((p) => `<option value="${esc(p.id)}" ${f.preset === p.id ? "selected" : ""}>${esc(p.id)} (${p.agent_count}人)</option>`).join("")}
          </select>
        </div>
        <div class="field" style="max-width:96px">
          <label>主种子</label>
          <input id="sim-seed-inp" type="number" value="${esc(f.masterSeed)}" />
        </div>
        <div class="field">
          <label>买方策略</label>
          <select id="sim-buyer-sel">
            ${opts.buyer_strategies.map((b) => `<option value="${esc(b)}" ${f.buyerStrategy === b ? "selected" : ""}>${esc(b)}</option>`).join("")}
          </select>
        </div>
        <div class="field">
          <label>卖方策略</label>
          <select id="sim-seller-sel">
            ${opts.seller_strategies.map((s) => `<option value="${esc(s)}" ${f.sellerStrategy === s ? "selected" : ""}>${esc(s)}</option>`).join("")}
          </select>
        </div>
        <div class="form-row" style="margin-bottom:0">
          <button class="btn btn-primary btn-sm" id="sim-btn-create-run">一键运行</button>
          <button class="btn btn-sm" id="sim-btn-create-paused">新建并暂停</button>
        </div>
        <div class="field" style="min-width:220px;margin-left:auto">
          <label>已保存仿真 (${state.runs.length})</label>
          <select id="sim-history-sel">
            <option value="">-- 选择历史运行 --</option>
            ${state.runs
              .map(
                (r) =>
                  `<option value="${esc(r.run_id)}" ${state.activeRunId === r.run_id ? "selected" : ""}>${esc(r.run_id)} [${esc(r.market_mode || "LEGACY")} · ${esc(r.buyer_strategy)}+${esc(r.seller_strategy)} · ${esc(r.engine_version || "旧版v0.3")} · ${esc(r.status)}]</option>`
              )
              .join("")}
          </select>
        </div>
      </div>

      <div class="sim-subtabs">
        <button class="btn btn-sm ${state.subView === "replay" ? "btn-primary" : ""}" data-sim-sub="replay">1. 市场回放</button>
        <button class="btn btn-sm ${state.subView === "agent" ? "btn-primary" : ""}" data-sim-sub="agent">2. 个人决策</button>
        <button class="btn btn-sm ${state.subView === "paired" ? "btn-primary" : ""}" data-sim-sub="paired">3. 配对比较与回测</button>
        <span class="sim-badge-synthetic">模拟数据 · 真实撮合账本 (v0.4.2)</span>
        ${
          run
            ? `
          <div style="margin-left:auto;display:flex;gap:6px;flex-wrap:wrap;align-items:center">
            <span class="badge ${runStatus === "COMPLETED" ? "badge-pos" : runStatus === "RUNNING" ? "badge-warn" : isReadonly ? "badge-muted" : "badge-weekly"}">${esc(runStatus)}</span>
            ${run.snapshot_is_live_interim ? `<span class="badge badge-warn">运行中实时快照</span>` : ""}
            <button class="btn btn-sm" id="sim-btn-step" ${runStatus === "RUNNING" || runStatus === "COMPLETED" || isReadonly ? "disabled" : ""}>单步</button>
            <button class="btn btn-sm" id="sim-btn-step10" ${runStatus === "RUNNING" || runStatus === "COMPLETED" || isReadonly ? "disabled" : ""}>+10步</button>
            <button class="btn btn-sm" id="sim-btn-adv30" ${runStatus === "RUNNING" || runStatus === "COMPLETED" || isReadonly ? "disabled" : ""}>快进+30m</button>
            <button class="btn btn-sm btn-primary" id="sim-btn-runall" ${runStatus === "RUNNING" || runStatus === "COMPLETED" || isReadonly ? "disabled" : ""}>后台跑完</button>
            <button class="btn btn-sm btn-danger" id="sim-btn-pause" ${runStatus !== "RUNNING" ? "disabled" : ""}>暂停</button>
            <a class="btn btn-sm" href="/api/c2c/sim/runs/${encodeURIComponent(state.activeRunId)}/export" target="_blank">导出 JSON</a>
          </div>
        `
            : ""
        }
      </div>
    `;
  }

  function renderReplayView() {
    const run = state.activeRun;
    if (!run || !run.summary) {
      return `<div class="panel"><div class="panel-body empty-state">尚无仿真运行。请点击上方「一键运行」或「新建并暂停」启动一轮多主体市场仿真。</div></div>`;
    }
    const meta = run.meta;
    const summ = run.summary;
    const mm = summ.market_metrics || {};
    const book = run.live_book || {};
    const bw = (summ.by_contract || {}).WEEKLY || {};
    const bf = (summ.by_contract || {}).FIXED || {};
    const bySide = summ.by_side || {};
    const buyerUtilSum = bySide.BUYER ? bySide.BUYER.utility_sum_fen : null;
    const sellerUtilSum = bySide.SELLER ? bySide.SELLER.utility_sum_fen : null;
    const d4 = summ.delivery_rates_4way || mm.delivery_rates_4way || null;
    const cws = summ.consumption_window_split || null;
    const swa = summ.shock_window_activity || null;

    // Timeline markers: entry waves, shock trigger, and trading close (DYNAMIC)
    const timelineMarkers = [];
    const startS = Number(meta.start_time_s || summ.start_time_s || 0);
    if (startS > 0 && Array.isArray(meta.entry_waves_seconds)) {
      meta.entry_waves_seconds.forEach((w, idx) => {
        if (idx > 0 && Array.isArray(w) && w.length >= 1) {
          timelineMarkers.push({ time_s: startS + Number(w[0]), label: `波${idx + 1}`, color: "#38bdf8" });
        }
      });
    }
    if (Array.isArray(meta.shocks)) {
      meta.shocks.slice(0, 3).forEach((sh) => {
        timelineMarkers.push({ time_s: Number(sh.trigger_at_s), label: `冲击:${sh.shock_name.slice(0, 5)}`, color: "#f43f5e" });
      });
    }
    if (meta.trade_end_s && meta.end_time_s && Number(meta.trade_end_s) < Number(meta.end_time_s)) {
      timelineMarkers.push({ time_s: Number(meta.trade_end_s), label: "收盘(9h)", color: "#f59e0b" });
    }

    const rPriceRows = ["<2h", "2h-4h", "4h-8h", ">=8h"]
      .map((bk) => {
        const wRow = (bw.prices_by_r_bucket || {})[bk] || { count: 0, mean_fen: null, median_fen: null };
        const fRow = (bf.prices_by_r_bucket || {})[bk] || { count: 0, mean_fen: null, median_fen: null };
        return `<tr><td class="mono">${esc(bk)}</td><td class="num-col mono">${wRow.count}</td><td class="num-col mono">${wRow.mean_fen !== null ? `${wRow.mean_fen} / ${wRow.median_fen}` : "N/A"}</td><td class="num-col mono">${fRow.count}</td><td class="num-col mono">${fRow.mean_fen !== null ? `${fRow.mean_fen} / ${fRow.median_fen}` : "N/A"}</td></tr>`;
      })
      .join("");

    const swaRows = swa && swa.market_wide
      ? Object.entries(swa.market_wide)
          .map(
            ([ph, st]) =>
              `<tr><td class="mono">${esc(ph)}</td><td class="num-col mono">${st.present_agents ?? "N/A"}</td><td class="num-col mono">${st.locks ?? 0}</td><td class="num-col mono">${st.settled ?? 0}</td><td class="num-col mono">${st.delivery_failed ?? 0}</td><td class="mono" style="font-size:11px">${esc(JSON.stringify(st.opportunities_by_category || {}))}</td></tr>`
          )
          .join("")
      : "";

    const askGroups = Object.entries(book.asks_by_expiry || {});
    const askHtml = askGroups.length
      ? askGroups
          .map(
            ([grp, arr]) => `
        <div style="margin-bottom:8px">
          <div class="text-sec mono" style="font-size:11px;margin-bottom:3px">${esc(grp)} (${arr.length} 笔在簿)</div>
          <table class="data-table">
            <thead><tr><th>卖单</th><th class="num-col">数量</th><th class="num-col">现价/原价(分)</th><th>降价状态</th></tr></thead>
            <tbody>
              ${arr
                .map(
                  (a) => `
                <tr>
                  <td class="mono">${esc(a.order_id)}</td>
                  <td class="num-col mono">${a.quantity_units}</td>
                  <td class="num-col mono">${a.ask_price_fen} / ${a.original_ask_price_fen}</td>
                  <td>${a.markdown_triggered ? `<span class="badge badge-warn">已降价</span>` : `<span class="badge badge-muted">初始价</span>`}</td>
                </tr>
              `
                )
                .join("")}
            </tbody>
          </table>
        </div>
      `
          )
          .join("")
      : `<div class="empty-state">当前无在簿卖单（终局已排空或未挂单）</div>`;

    const trades = summ.trades || [];
    const tradesRows = trades
      .slice(0, 40)
      .map(
        (t) => `
      <tr>
        <td class="mono">${esc(t.trade_id)}<div class="text-muted" style="font-size:10px">${esc(t.match_mode)}</div></td>
        <td><span class="badge ${t.contract_type === "WEEKLY" ? "badge-weekly" : "badge-fixed"}">${esc(t.contract_type)}</span></td>
        <td class="mono"><button class="sim-link-btn" data-jump-agent="${esc(t.buyer_user_id)}">${esc(t.buyer_user_id)}</button></td>
        <td class="mono"><button class="sim-link-btn" data-jump-agent="${esc(t.seller_user_id)}">${esc(t.seller_user_id)}</button></td>
        <td class="num-col mono">${t.status === "SETTLED" ? `${t.actual_paid_fen ?? t.price_fen} 分` : `0 分 (锁 ${t.price_fen})`}</td>
        <td class="num-col mono">${t.matched_tier_index !== null && t.matched_tier_index !== undefined ? `T${t.matched_tier_index}` : "-"} / ${Math.round((t.effective_remaining_s || 0) / 60)}m</td>
        <td><span class="badge ${t.status === "SETTLED" ? "badge-pos" : t.status === "PENDING" ? "badge-warn" : "badge-neg"}">${esc(t.status)}</span> ${t.failure_code ? `<span class="text-muted">${esc(t.failure_code)}</span>` : ""}</td>
        <td class="num-col mono">${t.status === "SETTLED" ? `${t.buyer_task_consumed_units} / ${t.buyer_expired_units ?? t.expired_units}` : "0 / 0"}</td>
      </tr>
    `
      )
      .join("");

    const evPage = state.eventsPage || { items: [], total: 0, offset: 0, limit: 30 };
    const evRows = (evPage.items || [])
      .map((ev) => {
        if (state.eventsStream === "decisions") {
          return `<tr><td class="mono">${esc((ev.sim_time_display || "").slice(11, 19))}</td><td><button class="sim-link-btn" data-jump-agent="${esc(ev.agent_id)}">${esc(ev.agent_id)}</button> (${esc(ev.strategy)})</td><td class="mono">${esc(ev.action)}</td><td>${esc(ev.reason)}</td></tr>`;
        }
        if (state.eventsStream === "tasks") {
          return `<tr><td class="mono">${ev.use_at}</td><td><button class="sim-link-btn" data-jump-agent="${esc(ev.agent_id)}">${esc(ev.agent_id)}</button></td><td class="mono">${ev.required_units} / ${ev.value_fen}分</td><td>${ev.completed ? `<span class="badge badge-pos">完成 (${esc(ev.lot_id)})</span>` : `<span class="badge badge-muted">${esc(ev.miss_reason)}</span>`}</td></tr>`;
        }
        return `<tr><td class="mono">${esc((ev.sim_time_display || "").slice(11, 19))}</td><td><span class="badge badge-muted">${esc(ev.kind || ev.outcome || "-")}</span></td><td>${ev.agent_id ? `<button class="sim-link-btn" data-jump-agent="${esc(ev.agent_id)}">${esc(ev.agent_id)}</button>` : "-"}</td><td>${esc(ev.summary || ev.settlement_id || "")}</td></tr>`;
      })
      .join("");

    return `
      <div class="kpi-grid" style="margin-bottom:10px">
        <div class="kpi-box">
          <div class="kpi-label">模拟时钟 / 市场模式</div>
          <div class="kpi-value mono">${esc((meta.sim_time_display || "").slice(5, 19))}</div>
          <div class="kpi-sub">${esc(meta.market_mode || summ.market_mode || "LEGACY")} · 事件 ${meta.events_processed || 0} · ${esc(meta.preset)}/${esc(meta.shock_name)} · seed=${meta.master_seed}</div>
        </div>
        <div class="kpi-box">
          <div class="kpi-label">总福利 W 与双侧净效用 (分)</div>
          <div class="kpi-value mono text-pos">${fmtFen(summ.welfare_fen)}</div>
          <div class="kpi-sub">买方合计 ${fmtFen(buyerUtilSum)} · 卖方合计 ${fmtFen(sellerUtilSum)} · 守恒 ${summ.conservation_ok && summ.welfare_identity_ok ? "✓" : "✗"} · 违规 ${summ.early_entry_violation_count ?? 0}</div>
        </div>
        <div class="kpi-box">
          <div class="kpi-label">履约率（按尝试 / 按唯一包 / 按唯一买家）</div>
          <div class="kpi-value mono">${mm.settled_count || 0}/${mm.locked_count || 0} (${fmtRateOrReason(mm.delivery_success_rate)})</div>
          <div class="kpi-sub">唯一包 ${d4 ? fmtRateOrReason(d4.by_unique_lot) : "N/A"} · 唯一买家 ${d4 ? fmtRateOrReason(d4.by_unique_buyer) : "N/A"} · 降价 ${mm.markdown_triggered_count || 0}</div>
        </div>
        <div class="kpi-box">
          <div class="kpi-label">任务完成（盘中/收盘后）与过期</div>
          <div class="kpi-value mono">${mm.tasks_completed || 0}/${mm.tasks_total || 0} (${fmtRateOrReason(mm.task_completion_rate)})</div>
          <div class="kpi-sub">${cws ? `盘中 ${cws.in_trading.tasks_completed} · 收盘后 ${cws.post_close.tasks_completed}` : "盘中/收盘后 N/A"} · WEEKLY 过期 ${bw.expired_units || 0} bp · FIXED ${bf.expired_units || 0} 点</div>
        </div>
      </div>

      <div class="sim-2col">
        <div class="panel">
          <div class="panel-header">
            <h3>实时盘口（按到期时刻分组）</h3>
            <span class="mono text-sec">买${book.buyers_count || 0}/卖${book.sellers_count || 0} · 卖单 ${book.open_asks_count || 0} · 买单 ${book.open_bids_count || 0} · 待交割 ${book.pending_settlements_count || 0}</span>
          </div>
          <div class="panel-body">
            ${askHtml}
            ${
              (book.pending_settlements || []).length
                ? `<div class="alert alert-info">在途待交割 (${book.pending_settlements.length})：${book.pending_settlements.map((p) => `${esc(p.settlement_id)} (${esc(p.buyer_user_id)}←${esc(p.seller_user_id)} ¥${(p.price_fen / 100).toFixed(2)})`).join("；")}</div>`
                : ""
            }
          </div>
        </div>

        <div class="panel">
          <div class="panel-header">
            <h3>累计总福利 W(t) 走势（含入场/冲击/收盘标记）</h3>
            <span class="mono text-muted">摘要 ${esc((summ.result_digest || "").slice(0, 12))}</span>
          </div>
          <div class="panel-body">
            <div class="chart-box">
              ${renderUtilityTimelineSvg({ timeline: summ.timeline || [], markers: timelineMarkers, label: `${meta.buyer_strategy}+${meta.seller_strategy} 累计福利 W (分)` })}
            </div>
            ${mm.zero_trade_diagnosis ? `<div class="alert alert-err">${esc(mm.zero_trade_diagnosis)}</div>` : ""}
          </div>
        </div>
      </div>

      <div class="sim-2col" style="margin-top:10px">
        <div class="panel">
          <div class="panel-header"><h3>成交价格与剩余期限分布 (按保守可用期限 R 分箱)</h3><span class="text-muted">均值 / 中位数 (分)</span></div>
          <div class="panel-body">
            <table class="data-table">
              <thead><tr><th>R 分箱</th><th class="num-col">WEEKLY笔数</th><th class="num-col">WEEKLY均/中位价</th><th class="num-col">FIXED笔数</th><th class="num-col">FIXED均/中位价</th></tr></thead>
              <tbody>${rPriceRows}</tbody>
            </table>
          </div>
        </div>
        <div class="panel">
          <div class="panel-header"><h3>冲击前后订单与交易机会活动</h3><span class="text-muted">${swa ? esc(swa.repricing_note || (swa.repricing_testable ? "具备冲击后暴露" : "N/A")) : "旧版缺字段 (N/A)"}</span></div>
          <div class="panel-body">
            ${
              swaRows
                ? `<table class="data-table"><thead><tr><th>阶段</th><th class="num-col">在场主体</th><th class="num-col">锁单</th><th class="num-col">成交</th><th class="num-col">失败</th><th>机会分类</th></tr></thead><tbody>${swaRows}</tbody></table>`
                : `<div class="empty-state">N/A（旧版运行无 shock_window_activity 字段）</div>`
            }
          </div>
        </div>
      </div>

      <div class="panel" style="margin-top:10px">
        <div class="panel-header">
          <h3>成交与交割追溯表（点击买方/卖方 ID 跳转「个人决策」）</h3>
          <span class="mono text-sec">共 ${trades.length} 笔锁定记录</span>
        </div>
        <div class="panel-body">
          <table class="data-table">
            <thead><tr><th>Trade / 模式</th><th>合约</th><th>买方(可点击)</th><th>卖方(可点击)</th><th class="num-col">成交价</th><th class="num-col">命中档 / R</th><th>状态</th><th class="num-col">买方消耗/过期</th></tr></thead>
            <tbody>${tradesRows || `<tr><td colspan="8" class="empty-state">暂无锁定成交</td></tr>`}</tbody>
          </table>
        </div>
      </div>

      <div class="panel" style="margin-top:10px">
        <div class="panel-header">
          <h3>事件与决策分页流</h3>
          <div class="sub-tabs">
            ${[
              ["events", "市场事件"],
              ["decisions", "策略决策"],
              ["tasks", "任务执行"],
              ["receipts", "交割回执"],
            ]
              .map(
                ([k, lbl]) =>
                  `<button class="btn btn-sm ${state.eventsStream === k ? "btn-primary" : ""}" data-sim-stream="${k}">${lbl}</button>`
              )
              .join("")}
          </div>
        </div>
        <div class="panel-body">
          <table class="data-table">
            <thead><tr><th>时间</th><th>类型/主体</th><th>动作/量值</th><th>详情/原因</th></tr></thead>
            <tbody>${evRows || `<tr><td colspan="4" class="empty-state">暂无记录</td></tr>`}</tbody>
          </table>
          <div class="sim-pager">
            <span>显示 ${evPage.total ? evPage.offset + 1 : 0} - ${Math.min(evPage.total, evPage.offset + evPage.limit)} / 共 ${evPage.total} 条</span>
            <div>
              <button class="btn btn-sm" id="sim-ev-prev" ${evPage.offset <= 0 ? "disabled" : ""}>上一页</button>
              <button class="btn btn-sm" id="sim-ev-next" ${evPage.offset + evPage.limit >= evPage.total ? "disabled" : ""}>下一页</button>
            </div>
          </div>
        </div>
      </div>
    `;
  }

  function renderAgentView() {
    const run = state.activeRun;
    if (!run || !run.summary) {
      return `<div class="panel"><div class="panel-body empty-state">请先创建或选择一轮仿真运行。</div></div>`;
    }
    const meta = run.meta || {};
    const agents = run.summary.agents || [];
    const det = state.agentDetail && state.agentDetail.run_id === state.activeRunId ? state.agentDetail : null;
    const ag = det && det.agent;

    // Strictly validate agentCompare matches current run_id + agent_id + input_digest!
    const cmp =
      state.agentCompare &&
      state.agentCompare.run_id === state.activeRunId &&
      state.agentCompare.agent_id === state.selectedAgentId &&
      (!meta.input_digest || !state.agentCompare.input_digest || state.agentCompare.input_digest === meta.input_digest)
        ? state.agentCompare
        : null;

    const cmpHtml = cmp
      ? `
      <div class="panel" style="margin-top:10px">
        <div class="panel-header">
          <h3>同一主体跨策略对照（run=${esc(cmp.run_id)} · seed=${cmp.master_seed}，零状态残留重跑）</h3>
          <span class="mono text-muted">input_digest=${esc((cmp.input_digest || "").slice(0, 12))}</span>
        </div>
        <div class="panel-body">
          <table class="data-table">
            <thead><tr><th>策略</th><th class="num-col">已实现净效用 U (分)</th><th class="num-col">相对首行差值</th><th class="num-col">现金变化 (分)</th><th class="num-col">完成/总任务</th><th class="num-col">过期额度</th><th class="num-col">成交笔数</th><th class="num-col">时间加权冻结</th></tr></thead>
            <tbody>
              ${cmp.comparisons
                .map(
                  (c) => `
                <tr>
                  <td class="mono"><strong>${esc(c.strategy)}</strong></td>
                  <td class="num-col mono ${c.agent.net_utility_fen >= 0 ? "text-pos" : "text-neg"}">${fmtFen(c.agent.net_utility_fen)}</td>
                  <td class="num-col mono">${fmtSignedFen(c.diff_vs_first_fen)}</td>
                  <td class="num-col mono">${fmtSignedFen(c.agent.cash_delta_fen)}</td>
                  <td class="num-col mono">${c.agent.tasks_completed} / ${c.agent.tasks_total}</td>
                  <td class="num-col mono">${c.agent.expired_units} ${c.agent.contract_type === "WEEKLY" ? "bp" : "点"}</td>
                  <td class="num-col mono">${c.agent.settled_buys + c.agent.settled_sells}</td>
                  <td class="num-col mono">${c.agent.time_weighted_frozen_fen} 分</td>
                </tr>
              `
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>
    `
      : "";

    const decRows = ((det && det.decisions) || [])
      .slice(0, 60)
      .map(
        (d) => `
      <tr>
        <td class="mono">${esc((d.sim_time_display || "").slice(11, 19))}</td>
        <td class="mono">${esc(d.trigger)}</td>
        <td><span class="badge ${d.action === "NOOP" ? "badge-muted" : d.ok ? "badge-pos" : "badge-neg"}">${esc(d.action)}</span></td>
        <td class="mono">${d.available_fen} / ${d.frozen_fen}</td>
        <td class="mono" style="font-size:11px">${d.quote ? esc(JSON.stringify(d.quote).slice(0, 120)) : "-"}</td>
        <td>${esc(d.reason)}${d.prediction ? `<div class="text-muted mono" style="font-size:10px">预测: ${esc(JSON.stringify(d.prediction).slice(0, 120))}</div>` : ""}</td>
      </tr>
    `
      )
      .join("");

    const taskRows = ((det && det.tasks) || [])
      .slice(0, 60)
      .map(
        (t) => `
      <tr>
        <td class="mono">${esc(t.task_id)}</td>
        <td class="mono">${t.use_at}</td>
        <td class="num-col mono">${t.required_units}</td>
        <td class="num-col mono">${t.value_fen} 分</td>
        <td>${t.completed ? `<span class="badge badge-pos">完成 (${esc(t.lot_id)})</span>` : `<span class="badge badge-muted">未完成: ${esc(t.miss_reason)}</span>`}</td>
      </tr>
    `
      )
      .join("");

    return `
      <div class="sim-toolbar">
        <div class="field" style="min-width:260px">
          <label>选择主体（当前 run=${esc(state.activeRunId)} · seed=${esc(meta.master_seed)} · 共 ${agents.length} 人）</label>
          <select id="sim-agent-sel">
            ${agents
              .map(
                (a) =>
                  `<option value="${esc(a.agent_id)}" ${state.selectedAgentId === a.agent_id ? "selected" : ""}>${esc(a.agent_id)} · ${esc(a.display_name)} [${esc(a.side)}/${esc(a.contract_type)}/${esc(a.strategy)} · U=${a.net_utility_fen}分]</option>`
              )
              .join("")}
          </select>
        </div>
        <button class="btn btn-primary btn-sm" id="sim-btn-compare-agent">在同场景下对比同侧全部策略</button>
      </div>

      ${
        ag
          ? `
        <div class="kpi-grid" style="margin-bottom:10px">
          <div class="kpi-box">
            <div class="kpi-label">主体与策略</div>
            <div class="kpi-value mono">${esc(ag.agent_id)} (${esc(ag.strategy)})</div>
            <div class="kpi-sub">${esc(ag.role)} · ${esc(ag.contract_type)} · 初始资金 ${ag.initial_cash_fen} 分</div>
          </div>
          <div class="kpi-box">
            <div class="kpi-label">已实现净效用 U_i</div>
            <div class="kpi-value mono ${ag.net_utility_fen >= 0 ? "text-pos" : "text-neg"}">${fmtFen(ag.net_utility_fen)}</div>
            <div class="kpi-sub">现金变化 ${fmtSignedFen(ag.cash_delta_fen)} + 任务 ${ag.completed_task_value_fen} − 摩擦 ${ag.friction_fen}</div>
          </div>
          <div class="kpi-box">
            <div class="kpi-label">任务完成与真实消耗</div>
            <div class="kpi-value mono">${ag.tasks_completed} / ${ag.tasks_total}</div>
            <div class="kpi-sub">消耗 ${ag.task_consumed_units} ${ag.contract_type === "WEEKLY" ? "bp" : "点"} · 过期 ${ag.expired_units} ${ag.contract_type === "WEEKLY" ? "bp" : "点"}</div>
          </div>
          <div class="kpi-box">
            <div class="kpi-label">成交与资金占用</div>
            <div class="kpi-value mono">买 ${ag.settled_buys} / 卖 ${ag.settled_sells}</div>
            <div class="kpi-sub">时间加权冻结 ${ag.time_weighted_frozen_fen} 分 · 终局冻结 ${ag.final_frozen_fen} 分</div>
          </div>
        </div>
      `
          : ""
      }

      ${cmpHtml}

      <div class="panel" style="margin-top:10px">
        <div class="panel-header"><h3>决策审计明细（含估值/预测/限价与跳过原因）</h3><span class="mono text-sec">最近 ${((det && det.decisions) || []).length} 条</span></div>
        <div class="panel-body">
          <table class="data-table">
            <thead><tr><th>时刻</th><th>触发</th><th>动作</th><th>可用/冻结(分)</th><th>报价载荷</th><th>原因与预测</th></tr></thead>
            <tbody>${decRows || `<tr><td colspan="6" class="empty-state">暂无决策记录</td></tr>`}</tbody>
          </table>
        </div>
      </div>

      <div class="panel" style="margin-top:10px">
        <div class="panel-header"><h3>个人真实任务与消费流水</h3><span class="mono text-sec">共 ${((det && det.tasks) || []).length} 条</span></div>
        <div class="panel-body">
          <table class="data-table">
            <thead><tr><th>Task ID</th><th>执行秒</th><th class="num-col">耗量</th><th class="num-col">价值</th><th>执行结果</th></tr></thead>
            <tbody>${taskRows || `<tr><td colspan="5" class="empty-state">无任务记录</td></tr>`}</tbody>
          </table>
        </div>
      </div>
    `;
  }

  function renderPairedView() {
    const exp = state.activeExperiment;
    const summ = exp && exp.summary;

    const expReady = Boolean(
      exp &&
        exp.status === "COMPLETED" &&
        summ &&
        exp.export_ready !== false
    );

    const headerBar = `
      <div class="sim-toolbar">
        <div class="field" style="min-width:260px">
          <label>已生成回测批次 (${state.experiments.length})</label>
          <select id="sim-exp-sel">
            <option value="">-- 选择配对回测批次 --</option>
            ${state.experiments
              .map(
                (e) =>
                  `<option value="${esc(e.batch_id)}" ${state.activeBatchId === e.batch_id ? "selected" : ""}>${esc(e.batch_id)} [${esc(e.engine_version || "旧版v0.3")} · ${esc(e.mode || "?")} · ${esc(e.preset || "?")} · ${esc(e.status || "COMPLETED")}${e.exploratory ? " · 探索" : ""}]</option>`
              )
              .join("")}
          </select>
        </div>
        <button class="btn btn-primary btn-sm" id="sim-btn-run-quick-exp">后台快速实验 (LEGACY demo)</button>
        <button class="btn btn-sm" id="sim-btn-run-dyn-quick-exp">后台快速实验 (DYNAMIC demo)</button>
        ${
          state.activeBatchId
            ? expReady
              ? `
          <a class="btn btn-sm" href="/api/c2c/sim/experiments/${encodeURIComponent(state.activeBatchId)}/export?format=markdown" target="_blank">导出 report.md</a>
          <a class="btn btn-sm" href="/api/c2c/sim/experiments/${encodeURIComponent(state.activeBatchId)}/export?format=json" target="_blank">导出 JSON</a>
        `
              : `
          <button class="btn btn-sm" disabled title="批次尚未发布完整结果，暂不可导出">导出 report.md (未就绪)</button>
          <button class="btn btn-sm" disabled title="批次尚未发布完整结果，暂不可导出">导出 JSON (未就绪)</button>
        `
            : ""
        }
      </div>
    `;

    if (!exp) {
      return `${headerBar}<div class="panel"><div class="panel-body empty-state">尚无已选配对回测批次。可点击上方按钮启动快速实验，或运行命令行后刷新本页。</div></div>`;
    }
    if (exp.status === "RUNNING" || exp.status === "ACCEPTED") {
      const prog = exp.progress || {};
      return `${headerBar}<div class="panel"><div class="panel-body"><div class="alert alert-info">配对回测批次 <strong>${esc(exp.batch_id)}</strong> 当前状态：<strong>${esc(exp.status)}</strong>（尝试 #${esc(exp.attempt_no || 1)}，已完成 ${prog.completed_count || 0}/${prog.total_jobs || exp.total_jobs_planned || "?"} 轮，导出就绪：否）... 页面将自动刷新。</div>${exp.error_message ? `<div class="alert alert-err">${esc(exp.error_message)}</div>` : ""}</div></div>`;
    }
    if (exp.status === "DISPATCH_FAILED" || exp.status === "INTERRUPTED" || exp.status === "FAILED" || exp.status === "INCOMPLETE" || !summ) {
      const prog = exp.progress || {};
      return `${headerBar}<div class="panel"><div class="panel-body"><div class="alert alert-err">配对回测批次 <strong>${esc(exp.batch_id)}</strong> 未完成（状态：<strong>${esc(exp.status)}</strong>，尝试 #${esc(exp.attempt_no || 1)}，已完成 ${prog.completed_count || 0}/${prog.total_jobs || exp.total_jobs_planned || "?"} 轮，导出就绪：否）。${exp.error_code ? ` 错误码：<code>${esc(exp.error_code)}</code>。` : ""}${exp.error_message ? ` 详情：${esc(exp.error_message)}` : ""}</div></div></div>`;
    }

    const engineVer = summ.engine_version || (exp.manifest && exp.manifest.engine_version) || "";
    const isLegacy = !engineVer || engineVer < "0.3.2";
    const versionLabel = isLegacy ? `旧版报告 (${engineVer ? `v${engineVer}` : "v0.3.0"})` : `v${engineVer}`;
    const splitInfo = classifyDatasetSplit(summ);
    const batchMarketMode = summ.market_mode || (exp.manifest && exp.manifest.market_mode) || "LEGACY";

    const hasGroupD = Boolean(summ.group_d_summary && summ.group_d_summary.comparisons && Object.keys(summ.group_d_summary.comparisons).length);
    const hasGroupE = Boolean(summ.group_e_summary && summ.group_e_summary.within_batch_comparisons && Object.keys(summ.group_e_summary.within_batch_comparisons).length);
    const shocks = hasGroupD ? ["GROUP_D"] : hasGroupE ? ["GROUP_E"] : (summ.shocks || []);
    const compMap = hasGroupD
      ? summ.group_d_summary.comparisons
      : hasGroupE
        ? summ.group_e_summary.within_batch_comparisons
        : ((summ.paired_comparisons_by_shock || {})[state.pairedShock] || {});
    const compKeys = Object.keys(compMap);
    const activeStats = compMap[state.pairedComp] || null;
    const pt5 = summ.primary_test_v041_5shock_b4_vs_b2 && summ.primary_test_v041_5shock_b4_vs_b2.available
      ? summ.primary_test_v041_5shock_b4_vs_b2
      : null;
    const bootCount = (activeStats && activeStats.n_resamples) || summ.bootstrap_resamples || 2000;
    const activePairs = (summ.paired_rows || []).filter(
      (r) => r.shock_name === state.pairedShock && r.comparison === state.pairedComp
    );
    const isMarketWideComp = state.pairedComp.startsWith("MW_") || state.pairedComp.includes("_M_minus_");
    const underperformLabel = isMarketWideComp ? "总福利低于对照比例（分母=全部配对种子）" : "相对跑输率 ΔU<0（分母=全部配对种子）";
    const underperformVal = activeStats
      ? (activeStats.underperform_rate ?? activeStats.loss_prob)
      : null;
    const pt5Banner = pt5
      ? `<div class="alert alert-info" style="margin-bottom:10px"><strong>确认性主检验复现（五情景等权平均 d_s，重抽单位=n=${pt5.n_seeds} 个独立种子）</strong>：均值 <strong>${fmtSignedFen(pt5.mean)}</strong>，95% CI <strong>[${pt5.ci95_low}, ${pt5.ci95_high}] 分</strong>，99% CI [${pt5.ci99_low}, ${pt5.ci99_high}] 分，胜/平/负 ${pt5.win_count}/${pt5.tie_count}/${pt5.loss_count}；五情景 Bonferroni 99% 全部严格&gt;0：<strong>${pt5.all_five_shocks_bonferroni_99_positive ? "是" : "否"}</strong>。</div>`
      : "";
    const groupESummary = summ.group_e_summary && (summ.group_e_summary.env_arm_stats || summ.group_e_summary.arms) ? summ.group_e_summary : null;
    const groupERowList = [];
    if (groupESummary && groupESummary.env_arm_stats) {
      for (const [envName, armMap] of Object.entries(groupESummary.env_arm_stats)) {
        for (const [armId, st] of Object.entries(armMap || {})) {
          groupERowList.push({ env_name: envName, arm_id: armId, ...st });
        }
      }
    } else if (groupESummary && groupESummary.arms) {
      for (const st of Object.values(groupESummary.arms)) {
        groupERowList.push(st);
      }
    }
    const groupEBanner = groupESummary
      ? `<div class="alert alert-warn" style="margin-bottom:10px"><strong>E 组补充探索实验（${esc(groupESummary.nominal_ci_note || groupESummary.exploratory_notice || "事后机制诊断，非确认性主检验，区间为名义区间")}）</strong>：共 ${groupERowList.length} 臂 × ${summ.n_seeds} 种子 = ${summ.completed_runs} 轮；与 D 组共享同种子世界输入，跨组联结请查看套件分析产物。</div>`
      : "";
    const groupERows = groupERowList
      .map(
        (st) => `
        <tr>
          <td class="mono">${esc(st.env_name)}</td>
          <td class="mono"><strong>${esc(st.arm_id)}</strong></td>
          <td class="num-col mono">${st.n_seeds}</td>
          <td class="num-col mono">${st.sum_welfare_fen} (${Number(st.mean_welfare_fen).toFixed(2)})</td>
          <td class="num-col mono">${st.sum_buyer_utility_fen ?? "N/A"}</td>
          <td class="num-col mono">${st.sum_settled_count ?? st.settled_total ?? 0}</td>
          <td class="num-col mono">${st.settled_entry_3600_count ?? 0} / ${st.settled_entry_5400_count ?? 0}</td>
        </tr>`
      )
      .join("");

    const mwMap = (summ.market_wide_by_shock || {})[state.pairedShock] || {};
    const mwRows = Object.entries(mwMap)
      .map(
        ([combo, s]) => {
          const d4p = s.delivery_rates_4way_pooled || null;
          const d4Txt = d4p
            ? `${fmtRateOrReason(d4p.by_attempt)} / ${fmtRateOrReason(d4p.by_world_equal_weight)} / ${fmtRateOrReason(d4p.by_unique_lot)} / ${fmtRateOrReason(d4p.by_unique_buyer)}`
            : `${fmtPct(s.mean_delivery_success_rate, "N/A")} (旧版无四口径)`;
          return `
      <tr>
        <td class="mono"><strong>${esc(combo)}</strong></td>
        <td class="num-col mono">${s.mean_welfare_fen.toFixed(1)}</td>
        <td class="num-col mono ${(s.delta_welfare_vs_no_trade_fen || 0) >= 0 ? "text-pos" : "text-neg"}">${fmtSignedFen(s.delta_welfare_vs_no_trade_fen ?? null)}</td>
        <td class="num-col mono">${s.mean_buyer_utility_fen !== undefined ? `${s.mean_buyer_utility_fen.toFixed(1)} / ${s.mean_seller_utility_fen.toFixed(1)}` : "N/A（旧版）"}</td>
        <td class="num-col mono">${s.buyer_negative_utility_rate !== undefined ? fmtRateOrReason(s.buyer_negative_utility_rate, isLegacy) : "N/A（旧版）"}</td>
        <td class="num-col mono">${s.mean_tasks_completed.toFixed(1)}/${s.mean_tasks_total.toFixed(1)}</td>
        <td class="num-col mono">${s.mean_settled_count.toFixed(2)} · <span style="font-size:10px">${d4Txt}</span></td>
        <td class="num-col mono">${fmtPct(s.mean_weekly_expiry_rate)} / ${fmtPct(s.mean_weekly_purchased_utilization, "N/A")}</td>
      </tr>
    `;
        }
      )
      .join("");

    const perSeedRows = activePairs
      .slice()
      .sort((a, b) => Number(a.diff_fen) - Number(b.diff_fen) || Number(a.master_seed) - Number(b.master_seed))
      .slice(0, 30)
      .map(
        (p) => `
      <tr>
        <td class="mono">${p.master_seed}</td>
        <td class="mono">${esc(p.agent_id || "MARKET")}</td>
        <td class="mono">${esc(p.target_role || "N/A")}</td>
        <td class="num-col mono">${fmtFen(p.a_utility_fen)}</td>
        <td class="num-col mono">${fmtFen(p.b_utility_fen)}</td>
        <td class="num-col mono ${Number(p.diff_fen) > 0 ? "text-pos" : Number(p.diff_fen) < 0 ? "text-neg" : ""}">${fmtSignedFen(p.diff_fen)}</td>
        <td class="num-col mono">${p.a_settled !== undefined ? `${p.a_settled} / ${p.b_settled}` : "N/A"}</td>
      </tr>
    `
      )
      .join("");

    const sbMap = (summ.single_buyer_by_shock || {})[state.pairedShock] || {};
    const sbRows = Object.entries(sbMap)
      .map(
        ([code, s]) => `
      <tr>
        <td class="mono"><strong>${esc(code)}</strong></td>
        <td class="num-col mono">${s.n_seeds}</td>
        <td class="num-col mono ${s.mean_net_utility_fen >= 0 ? "text-pos" : "text-neg"}">${s.mean_net_utility_fen.toFixed(2)}</td>
        <td class="num-col mono">${fmtSignedFen(s.mean_cash_delta_fen)}</td>
        <td class="num-col mono">${s.mean_tasks_completed.toFixed(2)}/${s.mean_tasks_total.toFixed(2)}</td>
        <td class="num-col mono">${s.mean_expired_units.toFixed(1)} bp</td>
        <td class="num-col mono">${fmtPct(s.settled_buy_rate)}</td>
        <td class="num-col mono">${fmtRateOrReason(s.abs_negative_utility_rate, isLegacy)}</td>
        <td class="num-col mono">${fmtRateOrReason(s.settled_negative_utility_rate, isLegacy)}</td>
      </tr>
    `
      )
      .join("");

    const ssMap = (summ.single_seller_by_shock || {})[state.pairedShock] || {};
    const ssRows = Object.entries(ssMap)
      .map(
        ([code, s]) => `
      <tr>
        <td class="mono"><strong>${esc(code)}</strong></td>
        <td class="num-col mono">${s.n_seeds}</td>
        <td class="num-col mono ${s.mean_net_utility_fen >= 0 ? "text-pos" : "text-neg"}">${s.mean_net_utility_fen.toFixed(2)}</td>
        <td class="num-col mono">${fmtSignedFen(s.mean_cash_delta_fen)}</td>
        <td class="num-col mono">${s.mean_tasks_completed.toFixed(2)}</td>
        <td class="num-col mono">${s.mean_expired_units.toFixed(1)} bp</td>
        <td class="num-col mono">${fmtPct(s.settled_sell_rate)}</td>
        <td class="num-col mono">${fmtRateOrReason(s.abs_negative_utility_rate, isLegacy)}</td>
      </tr>
    `
      )
      .join("");

    return `
      ${headerBar}

      ${isLegacy ? `<div class="alert alert-err">提示：当前选中批次为 <strong>${esc(versionLabel)}</strong> 历史产物，部分新版本指标（如买/卖人均分布、批次账本、合并履约率或绝对/成交条件负效用率）在旧版缺失时标注为「不可用」，不会按零填充。</div>` : ""}
      ${pt5Banner}
      ${groupEBanner}
      ${
        groupERows
          ? `
        <div class="panel" style="margin-bottom:10px">
          <div class="panel-header"><h3>E 组补充探索 9 臂明细（D0_BASE / D3_ULTRASHORT · 5001–5064）</h3><span class="text-muted">名义探索 · 单位：整数分 / 笔</span></div>
          <div class="panel-body">
            <table class="data-table">
              <thead><tr><th>环境</th><th>臂</th><th class="num-col">种子数</th><th class="num-col">W 合计 (均值/场)</th><th class="num-col">买方净效用合计</th><th class="num-col">成功总笔数</th><th class="num-col">1h / 1.5h 成功笔数</th></tr></thead>
              <tbody>${groupERows}</tbody>
            </table>
          </div>
        </div>
      `
          : ""
      }

      <div class="kpi-grid" style="margin-bottom:10px">
        <div class="kpi-box">
          <div class="kpi-label">批次与数据集分区 / 样本性质</div>
          <div class="kpi-value mono">${esc(summ.batch_id)}</div>
          <div class="kpi-sub"><span class="badge ${splitInfo.cls}">${esc(splitInfo.label)}</span> · ${esc(splitInfo.nature)} · ${esc(batchMarketMode)} · ${esc(versionLabel)}</div>
        </div>
        <div class="kpi-box">
          <div class="kpi-label">样本规模与完成轮次（单位：模拟分 / bp / 点）</div>
          <div class="kpi-value mono">n = ${summ.n_seeds} 种子</div>
          <div class="kpi-sub">总计 ${summ.completed_runs} 轮 · 软件失败 ${Object.keys(summ.failed_runs || {}).length} · 耗时 ${summ.elapsed_total_s}s</div>
        </div>
        <div class="kpi-box">
          <div class="kpi-label">当前配对项均值差</div>
          <div class="kpi-value mono">${activeStats ? fmtSignedFen(activeStats.mean) : "N/A"}</div>
          <div class="kpi-sub">${activeStats ? `95%CI [${activeStats.ci95_low}, ${activeStats.ci95_high}] · 胜/平/负 ${activeStats.win_count}/${activeStats.tie_count}/${activeStats.loss_count}` : "请选择对比项"}</div>
        </div>
        <div class="kpi-box">
          <div class="kpi-label">${esc(underperformLabel)} / 最差样本</div>
          <div class="kpi-value mono">${activeStats ? fmtPct(underperformVal) : "N/A"}</div>
          <div class="kpi-sub">${activeStats && activeStats.worst_sample ? `seed=${activeStats.worst_sample.master_seed} (${activeStats.worst_sample.agent_id}): ${fmtSignedFen(activeStats.worst_sample.diff_fen)}` : "N/A"}</div>
        </div>
      </div>

      <div class="panel" style="margin-bottom:10px">
        <div class="panel-header">
          <h3>按种子配对差值图（${Number(bootCount).toLocaleString()} 次固定种子 Bootstrap）</h3>
          <div class="form-row" style="margin-bottom:0">
            <select id="sim-paired-shock">
              ${shocks.map((s) => `<option value="${esc(s)}" ${state.pairedShock === s ? "selected" : ""}>${esc(s)}</option>`).join("")}
            </select>
            <select id="sim-paired-comp">
              ${compKeys.map((k) => `<option value="${esc(k)}" ${state.pairedComp === k ? "selected" : ""}>${esc(k)}</option>`).join("")}
            </select>
          </div>
        </div>
        <div class="panel-body">
          <div class="chart-box">
            ${renderPairedDiffSvg({ pairs: activePairs, stats: activeStats, title: `${state.pairedShock} · ${state.pairedComp} (整数分)` })}
          </div>
          ${activeStats ? `<div class="alert alert-info">${esc(activeStats.evidence_note)}</div>` : ""}
        </div>
      </div>

      ${
        perSeedRows
          ? `
        <div class="panel" style="margin-bottom:10px">
          <div class="panel-header"><h3>逐种子失败与差值追踪（按 Δ 升序展示前 30 条）</h3><span class="text-muted">共 ${activePairs.length} 个种子</span></div>
          <div class="panel-body">
            <table class="data-table">
              <thead><tr><th>Seed</th><th>主体</th><th>角色</th><th class="num-col">策略A净效用</th><th class="num-col">策略B净效用</th><th class="num-col">差值 Δ (分)</th><th class="num-col">成交笔数 (A/B)</th></tr></thead>
              <tbody>${perSeedRows}</tbody>
            </table>
          </div>
        </div>
      `
          : ""
      }

      ${
        sbRows
          ? `
        <div class="panel" style="margin-bottom:10px">
          <div class="panel-header"><h3>实验一：单买方替换指标（${esc(state.pairedShock)}，背景 B2/S2）</h3><span class="text-muted">单位：整数分 / bp · 严格区分三类分母</span></div>
          <div class="panel-body">
            <table class="data-table">
              <thead><tr><th>策略</th><th class="num-col">样本数</th><th class="num-col">均值净效用(分)</th><th class="num-col">现金变化(分)</th><th class="num-col">任务完成</th><th class="num-col">含未成交人均过期</th><th class="num-col">成交率</th><th class="num-col">绝对负效用率(U&lt;0)</th><th class="num-col">成交条件下负效用率</th></tr></thead>
              <tbody>${sbRows}</tbody>
            </table>
          </div>
        </div>
      `
          : ""
      }

      ${
        ssRows
          ? `
        <div class="panel" style="margin-bottom:10px">
          <div class="panel-header"><h3>实验一：单卖方替换指标（${esc(state.pairedShock)}，背景 B2/S2）</h3><span class="text-muted">单位：整数分 / bp</span></div>
          <div class="panel-body">
            <table class="data-table">
              <thead><tr><th>策略</th><th class="num-col">样本数</th><th class="num-col">均值净效用(分)</th><th class="num-col">现金变化(分)</th><th class="num-col">自用任务</th><th class="num-col">人均过期(bp)</th><th class="num-col">卖出率</th><th class="num-col">绝对负效用率(U&lt;0)</th></tr></thead>
              <tbody>${ssRows}</tbody>
            </table>
          </div>
        </div>
      `
          : ""
      }

      ${
        mwRows
          ? `
        <div class="panel" style="margin-bottom:10px">
          <div class="panel-header"><h3>实验二：全市场策略替换与双侧福利分解（${esc(state.pairedShock)}）</h3><span class="text-muted">同批运行内统计 12 买方 / 12 卖方人均，不与单主体替换混淆</span></div>
          <div class="panel-body">
            <table class="data-table">
              <thead><tr><th>策略组合</th><th class="num-col">总福利 W(分)</th><th class="num-col">ΔW vs 无交易</th><th class="num-col">买方/卖方人均(分)</th><th class="num-col">买方负效用占比</th><th class="num-col">任务完成</th><th class="num-col">成交 · 四口径履约率(尝试/世界/唯一包/唯一买家)</th><th class="num-col">WEEKLY 过期/已购使用率</th></tr></thead>
              <tbody>${mwRows}</tbody>
            </table>
          </div>
        </div>
      `
          : ""
      }

      <div class="panel">
        <div class="panel-header"><h3>自动生成中文回测报告原文 (report.md)</h3><span class="text-muted">config_digest: ${esc((summ.config_digest || "").slice(0, 12))}</span></div>
        <div class="panel-body">
          <pre class="sim-report-pre">${esc(exp.report_md || "")}</pre>
        </div>
      </div>
    `;
  }

  function render() {
    const container = document.getElementById("view-sim");
    if (!container) return;
    let body = "";
    if (state.subView === "replay") body = renderReplayView();
    else if (state.subView === "agent") body = renderAgentView();
    else body = renderPairedView();

    container.innerHTML = `${renderToolbar()}${body}`;
    bindEvents(container);
  }

  function bindEvents(container) {
    const syncForm = () => {
      const mm = document.getElementById("sim-mode-sel");
      const sh = document.getElementById("sim-shock-sel");
      const pr = document.getElementById("sim-preset-sel");
      const sd = document.getElementById("sim-seed-inp");
      const bs = document.getElementById("sim-buyer-sel");
      const ss = document.getElementById("sim-seller-sel");
      if (mm) state.form.marketMode = mm.value;
      if (sh) state.form.shockName = sh.value;
      if (pr) state.form.preset = pr.value;
      if (sd) state.form.masterSeed = Number(sd.value || 7);
      if (bs) state.form.buyerStrategy = bs.value;
      if (ss) state.form.sellerStrategy = ss.value;
    };

    document.getElementById("sim-btn-create-run")?.addEventListener("click", () => {
      syncForm();
      createRun({ ...state.form, autoRun: true }).catch(() => {});
    });
    document.getElementById("sim-btn-create-paused")?.addEventListener("click", () => {
      syncForm();
      createRun({ ...state.form, autoRun: false }).catch(() => {});
    });

    document.getElementById("sim-history-sel")?.addEventListener("change", (e) => {
      if (!e.target.value) return;
      selectRun(e.target.value).catch((err) => toast(err.message, "err"));
    });

    container.querySelectorAll("[data-sim-sub]").forEach((btn) => {
      btn.addEventListener("click", () => {
        selectSubView(btn.dataset.simSub).catch((err) => toast(err.message, "err"));
      });
    });

    document.getElementById("sim-btn-step")?.addEventListener("click", async () => {
      try {
        await api.stepSimRun(state.activeRunId, 1);
        await loadActiveRun(state.activeRunId);
        render();
      } catch (err) {
        toast(err.message, "err");
      }
    });

    document.getElementById("sim-btn-step10")?.addEventListener("click", async () => {
      try {
        await api.stepSimRun(state.activeRunId, 10);
        await loadActiveRun(state.activeRunId);
        render();
      } catch (err) {
        toast(err.message, "err");
      }
    });

    document.getElementById("sim-btn-adv30")?.addEventListener("click", async () => {
      try {
        await api.advanceSimRun(state.activeRunId, 30);
        await loadActiveRun(state.activeRunId);
        render();
      } catch (err) {
        toast(err.message, "err");
      }
    });

    document.getElementById("sim-btn-runall")?.addEventListener("click", async () => {
      try {
        await api.runSimAll(state.activeRunId);
        await loadActiveRun(state.activeRunId, { preserveAgentCompare: true });
        render();
        schedulePollIfActive();
      } catch (err) {
        toast(err.message, "err");
      }
    });

    document.getElementById("sim-btn-pause")?.addEventListener("click", async () => {
      try {
        await api.pauseSimRun(state.activeRunId);
        await loadActiveRun(state.activeRunId);
        render();
      } catch (err) {
        toast(err.message, "err");
      }
    });

    container.querySelectorAll("[data-jump-agent]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        state.subView = "agent";
        await selectAgent(btn.dataset.jumpAgent);
      });
    });

    container.querySelectorAll("[data-sim-stream]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const reqRunId = state.activeRunId;
        const gen = ++state.eventsReqGen;
        state.eventsStream = btn.dataset.simStream;
        state.eventsOffset = 0;
        const page = await api.getSimEvents(reqRunId, {
          stream: state.eventsStream,
          offset: state.eventsOffset,
          limit: state.eventsLimit,
        });
        if (gen !== state.eventsReqGen || state.activeRunId !== reqRunId) return;
        state.eventsPage = page;
        render();
      });
    });

    document.getElementById("sim-ev-prev")?.addEventListener("click", async () => {
      const reqRunId = state.activeRunId;
      const gen = ++state.eventsReqGen;
      state.eventsOffset = Math.max(0, state.eventsOffset - state.eventsLimit);
      const page = await api.getSimEvents(reqRunId, {
        stream: state.eventsStream,
        offset: state.eventsOffset,
        limit: state.eventsLimit,
      });
      if (gen !== state.eventsReqGen || state.activeRunId !== reqRunId) return;
      state.eventsPage = page;
      render();
    });

    document.getElementById("sim-ev-next")?.addEventListener("click", async () => {
      const reqRunId = state.activeRunId;
      const gen = ++state.eventsReqGen;
      state.eventsOffset += state.eventsLimit;
      const page = await api.getSimEvents(reqRunId, {
        stream: state.eventsStream,
        offset: state.eventsOffset,
        limit: state.eventsLimit,
      });
      if (gen !== state.eventsReqGen || state.activeRunId !== reqRunId) return;
      state.eventsPage = page;
      render();
    });

    document.getElementById("sim-agent-sel")?.addEventListener("change", (e) => {
      selectAgent(e.target.value).catch((err) => toast(err.message, "err"));
    });

    document.getElementById("sim-btn-compare-agent")?.addEventListener("click", () => {
      runAgentCompare();
    });

    document.getElementById("sim-exp-sel")?.addEventListener("change", (e) => {
      if (!e.target.value) return;
      selectExperiment(e.target.value).catch((err) => toast(err.message, "err"));
    });

    document.getElementById("sim-btn-run-quick-exp")?.addEventListener("click", async () => {
      try {
        const res = await api.createSimExperiment({ mode: "quick", marketMode: "LEGACY", preset: "demo", shocks: ["BASE", "SELLER_RETURN"], seeds: [7, 11, 23] });
        toast(`已启动后台 LEGACY 快速配对回测 ${res.batch_id}`, "ok");
        state.activeBatchId = res.batch_id;
        await load();
      } catch (err) {
        toast(err.message, "err");
      }
    });

    document.getElementById("sim-btn-run-dyn-quick-exp")?.addEventListener("click", async () => {
      try {
        const res = await api.createSimExperiment({ mode: "dynamic_quick", marketMode: "DYNAMIC", preset: "demo", shocks: ["BASE", "SELLER_RETURN"], seeds: [7, 11, 23] });
        toast(`已启动后台 DYNAMIC 快速配对回测 ${res.batch_id}`, "ok");
        state.activeBatchId = res.batch_id;
        await load();
      } catch (err) {
        toast(err.message, "err");
      }
    });

    document.getElementById("sim-paired-shock")?.addEventListener("change", (e) => {
      state.pairedShock = e.target.value;
      const summ = state.activeExperiment && state.activeExperiment.summary;
      const comps = Object.keys(((summ && summ.paired_comparisons_by_shock) || {})[state.pairedShock] || {});
      if (comps.length && !comps.includes(state.pairedComp)) {
        state.pairedComp = comps[0];
      }
      render();
    });

    document.getElementById("sim-paired-comp")?.addEventListener("change", (e) => {
      state.pairedComp = e.target.value;
      render();
    });
  }

  return {
    load,
    clearPoll,
    createRun,
    selectRun,
    selectSubView,
    selectAgent,
    runAgentCompare,
    selectExperiment,
    _debugState: () => ({
      subView: state.subView,
      activeRunId: state.activeRunId,
      selectedAgentId: state.selectedAgentId,
      agentDetail: state.agentDetail,
      agentCompare: state.agentCompare,
      activeBatchId: state.activeBatchId,
      activeExperiment: state.activeExperiment,
    }),
  };
}
