/**
 * TokenX v0.3 — 「仿真与回测」交互式前端模块（零 CDN，纯读后端真实 API 结果）。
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
  if (fen === null || fen === undefined) return "—";
  return `${Number(fen).toFixed(Number.isInteger(Number(fen)) ? 0 : 1)} 分`;
}

function fmtSignedFen(fen) {
  if (fen === null || fen === undefined) return "—";
  const n = Number(fen);
  const s = n > 0 ? "+" : "";
  return `${s}${Number.isInteger(n) ? n : n.toFixed(1)} 分`;
}

function fmtPct(v) {
  if (v === null || v === undefined) return "null";
  return `${(Number(v) * 100).toFixed(2)}%`;
}

export function createSimController({ api, toast }) {
  const state = {
    subView: "replay", // replay | agent | paired
    options: null,
    form: {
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
  };

  function clearPoll() {
    if (state.pollTimer) {
      clearTimeout(state.pollTimer);
      state.pollTimer = null;
    }
  }

  function schedulePollIfActive() {
    clearPoll();
    const runBusy = state.activeRun && state.activeRun.status === "RUNNING";
    const expBusy = state.activeExperiment && state.activeExperiment.status === "RUNNING";
    if (!runBusy && !expBusy) return;
    state.pollTimer = setTimeout(async () => {
      try {
        if (runBusy && state.activeRunId) {
          await loadActiveRun(state.activeRunId);
        }
        if (expBusy && state.activeBatchId) {
          await loadActiveExperiment(state.activeBatchId);
        }
        render();
        schedulePollIfActive();
      } catch (_err) {
        clearPoll();
      }
    }, 900);
  }

  async function loadActiveRun(runId) {
    if (!runId) {
      state.activeRun = null;
      state.eventsPage = null;
      return;
    }
    state.activeRunId = runId;
    localStorage.setItem("tokenx_sim_run_id", runId);
    state.activeRun = await api.getSimRun(runId);
    state.eventsPage = await api.getSimEvents(runId, {
      stream: state.eventsStream,
      offset: state.eventsOffset,
      limit: state.eventsLimit,
    });
    const agents = (state.activeRun.summary && state.activeRun.summary.agents) || [];
    if (agents.length && !agents.some((a) => a.agent_id === state.selectedAgentId)) {
      state.selectedAgentId = agents[0].agent_id;
    }
    if (state.subView === "agent" && state.selectedAgentId) {
      state.agentDetail = await api.getSimAgentDetail(runId, state.selectedAgentId);
    }
  }

  async function loadActiveExperiment(batchId) {
    if (!batchId) {
      state.activeExperiment = null;
      return;
    }
    state.activeBatchId = batchId;
    localStorage.setItem("tokenx_sim_batch_id", batchId);
    state.activeExperiment = await api.getSimExperiment(batchId);
    const summ = state.activeExperiment && state.activeExperiment.summary;
    if (summ) {
      const shocks = summ.shocks || [];
      if (shocks.length && !shocks.includes(state.pairedShock)) {
        state.pairedShock = shocks[0];
      }
      const comps = Object.keys((summ.paired_comparisons_by_shock || {})[state.pairedShock] || {});
      if (comps.length && !comps.includes(state.pairedComp)) {
        state.pairedComp = comps.includes("SB_B2_minus_B1") ? "SB_B2_minus_B1" : comps[0];
      }
    }
  }

  async function load() {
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

  function renderToolbar() {
    const opts = state.options || { presets: [], shocks: [], buyer_strategies: [], seller_strategies: [] };
    const f = state.form;
    const run = state.activeRun;
    const runStatus = run ? run.status : "NONE";

    return `
      <div class="sim-toolbar">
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
        <div class="field" style="min-width:210px;margin-left:auto">
          <label>已保存仿真 (${state.runs.length})</label>
          <select id="sim-history-sel">
            <option value="">-- 选择历史运行 --</option>
            ${state.runs
              .map(
                (r) =>
                  `<option value="${esc(r.run_id)}" ${state.activeRunId === r.run_id ? "selected" : ""}>${esc(r.run_id)} [${esc(r.buyer_strategy)}+${esc(r.seller_strategy)} · ${esc(r.status)}]</option>`
              )
              .join("")}
          </select>
        </div>
      </div>

      <div class="sim-subtabs">
        <button class="btn btn-sm ${state.subView === "replay" ? "btn-primary" : ""}" data-sim-sub="replay">1. 市场回放</button>
        <button class="btn btn-sm ${state.subView === "agent" ? "btn-primary" : ""}" data-sim-sub="agent">2. 个人决策</button>
        <button class="btn btn-sm ${state.subView === "paired" ? "btn-primary" : ""}" data-sim-sub="paired">3. 配对比较与回测</button>
        <span class="sim-badge-synthetic">模拟数据 · 真实撮合账本</span>
        ${
          run
            ? `
          <div style="margin-left:auto;display:flex;gap:6px;flex-wrap:wrap;align-items:center">
            <span class="badge ${runStatus === "COMPLETED" ? "badge-pos" : runStatus === "RUNNING" ? "badge-warn" : "badge-weekly"}">${esc(runStatus)}</span>
            <button class="btn btn-sm" id="sim-btn-step" ${runStatus === "RUNNING" || runStatus === "COMPLETED" ? "disabled" : ""}>单步</button>
            <button class="btn btn-sm" id="sim-btn-step10" ${runStatus === "RUNNING" || runStatus === "COMPLETED" ? "disabled" : ""}>+10步</button>
            <button class="btn btn-sm" id="sim-btn-adv30" ${runStatus === "RUNNING" || runStatus === "COMPLETED" ? "disabled" : ""}>快进+30m</button>
            <button class="btn btn-sm btn-primary" id="sim-btn-runall" ${runStatus === "RUNNING" || runStatus === "COMPLETED" ? "disabled" : ""}>后台跑完</button>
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
        <td class="num-col mono">${t.price_fen} 分</td>
        <td class="num-col mono">${t.matched_tier_index !== null && t.matched_tier_index !== undefined ? `T${t.matched_tier_index}` : "-"} / ${Math.round((t.effective_remaining_s || 0) / 60)}m</td>
        <td><span class="badge ${t.status === "SETTLED" ? "badge-pos" : t.status === "PENDING" ? "badge-warn" : "badge-neg"}">${esc(t.status)}</span> ${t.failure_code ? `<span class="text-muted">${esc(t.failure_code)}</span>` : ""}</td>
        <td class="num-col mono">${t.buyer_task_consumed_units} / ${t.expired_units}</td>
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
          <div class="kpi-label">模拟时钟 / 已处理事件</div>
          <div class="kpi-value mono">${esc((meta.sim_time_display || "").slice(5, 19))}</div>
          <div class="kpi-sub">事件 ${meta.events_processed || 0} · ${esc(meta.preset)}/${esc(meta.shock_name)} · seed=${meta.master_seed}</div>
        </div>
        <div class="kpi-box">
          <div class="kpi-label">全市场总福利 W (模拟数据)</div>
          <div class="kpi-value mono text-pos">${fmtFen(summ.welfare_fen)}</div>
          <div class="kpi-sub">任务价值 ${summ.completed_task_value_fen} − 摩擦 ${summ.friction_fen} · 守恒 ${summ.conservation_ok && summ.welfare_identity_ok ? "✓" : "✗"}</div>
        </div>
        <div class="kpi-box">
          <div class="kpi-label">成交 / 锁定 / 交割成功率</div>
          <div class="kpi-value mono">${mm.settled_count || 0} / ${mm.locked_count || 0} (${fmtPct((mm.delivery_success_rate || {}).value)})</div>
          <div class="kpi-sub">降价触发 ${mm.markdown_triggered_count || 0} · 买单 ${mm.buy_orders_submitted || 0} / 卖单 ${mm.sell_orders_submitted || 0}</div>
        </div>
        <div class="kpi-box">
          <div class="kpi-label">任务完成与过期浪费 (分合约)</div>
          <div class="kpi-value mono">${mm.tasks_completed || 0}/${mm.tasks_total || 0} (${fmtPct((mm.task_completion_rate || {}).value)})</div>
          <div class="kpi-sub">WEEKLY 过期 ${bw.expired_units || 0} bp (${fmtPct((bw.overall_expiry_rate || {}).value)}) · FIXED 过期 ${bf.expired_units || 0} 点</div>
        </div>
      </div>

      <div class="sim-2col">
        <div class="panel">
          <div class="panel-header">
            <h3>实时盘口（按到期时刻分组）</h3>
            <span class="mono text-sec">卖单 ${book.open_asks_count || 0} · 买单 ${book.open_bids_count || 0} · 待交割 ${book.pending_settlements_count || 0}</span>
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
            <h3>累计总福利 W(t) 走势</h3>
            <span class="mono text-muted">摘要 ${esc((summ.result_digest || "").slice(0, 12))}</span>
          </div>
          <div class="panel-body">
            <div class="chart-box">
              ${renderUtilityTimelineSvg({ timeline: summ.timeline || [], label: `${meta.buyer_strategy}+${meta.seller_strategy} 累计福利 W (分)` })}
            </div>
            ${mm.zero_trade_diagnosis ? `<div class="alert alert-err">${esc(mm.zero_trade_diagnosis)}</div>` : ""}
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
    const agents = run.summary.agents || [];
    const det = state.agentDetail;
    const ag = det && det.agent;

    const cmp = state.agentCompare;
    const cmpHtml =
      cmp && cmp.agent_id === state.selectedAgentId
        ? `
      <div class="panel" style="margin-top:10px">
        <div class="panel-header">
          <h3>同一主体跨策略对照（相同初始世界 seed=${cmp.master_seed}，零状态残留重跑）</h3>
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
          <label>选择主体（共 ${agents.length} 人）</label>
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

    const headerBar = `
      <div class="sim-toolbar">
        <div class="field" style="min-width:260px">
          <label>已生成回测批次 (${state.experiments.length})</label>
          <select id="sim-exp-sel">
            <option value="">-- 选择配对回测批次 --</option>
            ${state.experiments
              .map(
                (e) =>
                  `<option value="${esc(e.batch_id)}" ${state.activeBatchId === e.batch_id ? "selected" : ""}>${esc(e.batch_id)} [${esc(e.mode || "?")} · ${esc(e.preset || "?")} · ${esc(e.status || "COMPLETED")}]</option>`
              )
              .join("")}
          </select>
        </div>
        <button class="btn btn-primary btn-sm" id="sim-btn-run-quick-exp">后台启动快速配对实验 (demo 3种子)</button>
        ${
          state.activeBatchId
            ? `
          <a class="btn btn-sm" href="/api/c2c/sim/experiments/${encodeURIComponent(state.activeBatchId)}/export?format=markdown" target="_blank">导出 report.md</a>
          <a class="btn btn-sm" href="/api/c2c/sim/experiments/${encodeURIComponent(state.activeBatchId)}/export?format=json" target="_blank">导出 JSON</a>
        `
            : ""
        }
      </div>
    `;

    if (!exp) {
      return `${headerBar}<div class="panel"><div class="panel-body empty-state">尚无已选配对回测批次。可点击上方按钮启动快速实验，或运行命令行 <code>make backtest-quick</code> / <code>make backtest</code> 后刷新本页。</div></div>`;
    }
    if (exp.status === "RUNNING" || !summ) {
      const prog = exp.progress || {};
      return `${headerBar}<div class="panel"><div class="panel-body"><div class="alert alert-info">配对回测批次 <strong>${esc(exp.batch_id)}</strong> 正在后台执行（状态：${esc(exp.status)}，已完成 ${prog.completed_count || 0}/${prog.total_jobs || "?"} 轮）... 页面将自动刷新。</div>${exp.error_message ? `<div class="alert alert-err">${esc(exp.error_message)}</div>` : ""}</div></div>`;
    }

    const shocks = summ.shocks || [];
    const compMap = (summ.paired_comparisons_by_shock || {})[state.pairedShock] || {};
    const compKeys = Object.keys(compMap);
    const activeStats = compMap[state.pairedComp] || null;
    const activePairs = (summ.paired_rows || []).filter(
      (r) => r.shock_name === state.pairedShock && r.comparison === state.pairedComp
    );

    const mwMap = (summ.market_wide_by_shock || {})[state.pairedShock] || {};
    const mwRows = Object.entries(mwMap)
      .map(
        ([combo, s]) => `
      <tr>
        <td class="mono"><strong>${esc(combo)}</strong></td>
        <td class="num-col mono">${s.mean_welfare_fen.toFixed(1)}</td>
        <td class="num-col mono ${(s.delta_welfare_vs_no_trade_fen || 0) >= 0 ? "text-pos" : "text-neg"}">${fmtSignedFen(s.delta_welfare_vs_no_trade_fen || 0)}</td>
        <td class="num-col mono">${s.mean_weekly_welfare_fen.toFixed(1)} / ${s.mean_fixed_welfare_fen.toFixed(1)}</td>
        <td class="num-col mono">${s.mean_tasks_completed.toFixed(1)}/${s.mean_tasks_total.toFixed(1)}</td>
        <td class="num-col mono">${s.mean_settled_count.toFixed(2)} (${fmtPct(s.mean_delivery_success_rate)})</td>
        <td class="num-col mono">${fmtPct(s.mean_weekly_expiry_rate)} / ${fmtPct(s.mean_weekly_purchased_utilization)}</td>
        <td class="num-col mono">${fmtPct(s.mean_fixed_expiry_rate)}</td>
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
        <td class="num-col mono">${s.mean_time_weighted_frozen_fen.toFixed(1)}</td>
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
      </tr>
    `
      )
      .join("");

    return `
      ${headerBar}

      <div class="kpi-grid" style="margin-bottom:10px">
        <div class="kpi-box">
          <div class="kpi-label">批次与模式标识</div>
          <div class="kpi-value mono">${esc(summ.batch_id)}</div>
          <div class="kpi-sub">${summ.is_quick_mode ? "⚠ 快速验收模式(开发种子)" : `正式模式 (${esc(summ.mode)})`} · preset=${esc(summ.preset)} · 模拟数据</div>
        </div>
        <div class="kpi-box">
          <div class="kpi-label">样本规模与完成轮次</div>
          <div class="kpi-value mono">n = ${summ.n_seeds} 种子</div>
          <div class="kpi-sub">总计 ${summ.completed_runs} 轮 · 耗时 ${summ.elapsed_total_s}s · 单位：整数分 / bp / 点</div>
        </div>
        <div class="kpi-box">
          <div class="kpi-label">当前配对项均值差</div>
          <div class="kpi-value mono">${activeStats ? fmtSignedFen(activeStats.mean) : "—"}</div>
          <div class="kpi-sub">${activeStats ? `95%CI [${activeStats.ci95_low}, ${activeStats.ci95_high}] · 胜/平/负 ${activeStats.win_count}/${activeStats.tie_count}/${activeStats.loss_count}` : "请选择对比项"}</div>
        </div>
        <div class="kpi-box">
          <div class="kpi-label">亏损概率 / 最差样本</div>
          <div class="kpi-value mono">${activeStats ? fmtPct(activeStats.loss_prob) : "—"}</div>
          <div class="kpi-sub">${activeStats && activeStats.worst_sample ? `seed=${activeStats.worst_sample.master_seed} (${activeStats.worst_sample.agent_id}): ${fmtSignedFen(activeStats.worst_sample.diff_fen)}` : "—"}</div>
        </div>
      </div>

      <div class="panel" style="margin-bottom:10px">
        <div class="panel-header">
          <h3>按种子配对差值图（2,000 次固定种子 Bootstrap）</h3>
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
        sbRows
          ? `
        <div class="panel" style="margin-bottom:10px">
          <div class="panel-header"><h3>实验一：单买方替换指标（${esc(state.pairedShock)}，背景 B2/S2）</h3><span class="text-muted">单位：整数分 / bp</span></div>
          <div class="panel-body">
            <table class="data-table">
              <thead><tr><th>策略</th><th class="num-col">样本数</th><th class="num-col">均值净效用(分)</th><th class="num-col">现金变化(分)</th><th class="num-col">任务完成</th><th class="num-col">过期(bp)</th><th class="num-col">成交率</th><th class="num-col">加权冻结(分)</th></tr></thead>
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
              <thead><tr><th>策略</th><th class="num-col">样本数</th><th class="num-col">均值净效用(分)</th><th class="num-col">现金变化(分)</th><th class="num-col">自用任务</th><th class="num-col">过期(bp)</th><th class="num-col">卖出率</th></tr></thead>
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
          <div class="panel-header"><h3>实验二：全市场策略替换与福利分解（${esc(state.pairedShock)}）</h3><span class="text-muted">WEEKLY(bp) 与 FIXED(点) 分列</span></div>
          <div class="panel-body">
            <table class="data-table">
              <thead><tr><th>策略组合</th><th class="num-col">总福利 W(分)</th><th class="num-col">ΔW vs 无交易</th><th class="num-col">WEEKLY / FIXED 福利</th><th class="num-col">任务完成</th><th class="num-col">成交(履约率)</th><th class="num-col">WEEKLY 过期/使用率</th><th class="num-col">FIXED 过期率</th></tr></thead>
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
      const sh = document.getElementById("sim-shock-sel");
      const pr = document.getElementById("sim-preset-sel");
      const sd = document.getElementById("sim-seed-inp");
      const bs = document.getElementById("sim-buyer-sel");
      const ss = document.getElementById("sim-seller-sel");
      if (sh) state.form.shockName = sh.value;
      if (pr) state.form.preset = pr.value;
      if (sd) state.form.masterSeed = Number(sd.value || 7);
      if (bs) state.form.buyerStrategy = bs.value;
      if (ss) state.form.sellerStrategy = ss.value;
    };

    const onCreate = async (autoRun) => {
      syncForm();
      try {
        const res = await api.createSimRun({ ...state.form, autoRun });
        toast(`已创建仿真 ${res.meta.run_id}${autoRun ? "（后台运行中）" : "（已暂停）"}`, "ok");
        state.activeRunId = res.meta.run_id;
        state.eventsOffset = 0;
        await load();
      } catch (err) {
        toast(err.message, "err");
      }
    };

    document.getElementById("sim-btn-create-run")?.addEventListener("click", () => onCreate(true));
    document.getElementById("sim-btn-create-paused")?.addEventListener("click", () => onCreate(false));

    document.getElementById("sim-history-sel")?.addEventListener("change", async (e) => {
      if (!e.target.value) return;
      state.eventsOffset = 0;
      state.agentCompare = null;
      await loadActiveRun(e.target.value);
      render();
      schedulePollIfActive();
    });

    container.querySelectorAll("[data-sim-sub]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        state.subView = btn.dataset.simSub;
        if (state.subView === "agent" && state.activeRunId && state.selectedAgentId) {
          state.agentDetail = await api.getSimAgentDetail(state.activeRunId, state.selectedAgentId);
        }
        render();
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
        await loadActiveRun(state.activeRunId);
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
        state.selectedAgentId = btn.dataset.jumpAgent;
        state.subView = "agent";
        state.agentCompare = null;
        state.agentDetail = await api.getSimAgentDetail(state.activeRunId, state.selectedAgentId);
        render();
      });
    });

    container.querySelectorAll("[data-sim-stream]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        state.eventsStream = btn.dataset.simStream;
        state.eventsOffset = 0;
        state.eventsPage = await api.getSimEvents(state.activeRunId, {
          stream: state.eventsStream,
          offset: state.eventsOffset,
          limit: state.eventsLimit,
        });
        render();
      });
    });

    document.getElementById("sim-ev-prev")?.addEventListener("click", async () => {
      state.eventsOffset = Math.max(0, state.eventsOffset - state.eventsLimit);
      state.eventsPage = await api.getSimEvents(state.activeRunId, {
        stream: state.eventsStream,
        offset: state.eventsOffset,
        limit: state.eventsLimit,
      });
      render();
    });

    document.getElementById("sim-ev-next")?.addEventListener("click", async () => {
      state.eventsOffset += state.eventsLimit;
      state.eventsPage = await api.getSimEvents(state.activeRunId, {
        stream: state.eventsStream,
        offset: state.eventsOffset,
        limit: state.eventsLimit,
      });
      render();
    });

    document.getElementById("sim-agent-sel")?.addEventListener("change", async (e) => {
      state.selectedAgentId = e.target.value;
      state.agentCompare = null;
      state.agentDetail = await api.getSimAgentDetail(state.activeRunId, state.selectedAgentId);
      render();
    });

    document.getElementById("sim-btn-compare-agent")?.addEventListener("click", async () => {
      if (!state.activeRunId || !state.selectedAgentId) return;
      try {
        toast(`正在同场景下重跑 ${state.selectedAgentId} 的全策略对照...`, "ok");
        state.agentCompare = await api.compareSimAgent(state.activeRunId, state.selectedAgentId);
        render();
      } catch (err) {
        toast(err.message, "err");
      }
    });

    document.getElementById("sim-exp-sel")?.addEventListener("change", async (e) => {
      if (!e.target.value) return;
      await loadActiveExperiment(e.target.value);
      render();
      schedulePollIfActive();
    });

    document.getElementById("sim-btn-run-quick-exp")?.addEventListener("click", async () => {
      try {
        const res = await api.createSimExperiment({ mode: "quick", preset: "demo", shocks: ["BASE", "SELLER_RETURN"], seeds: [7, 11, 23] });
        toast(`已启动后台快速配对回测 ${res.batch_id}`, "ok");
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

  return { load, clearPoll };
}
