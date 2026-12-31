import { TokenXApi } from "./api.js";
import { renderValuationCurveSvg } from "./chart.js";

const DEFAULT_WEEKLY_PARAMS = {
  tasks_per_hour: 5,
  value_per_task_cny: 1.0,
  fixed_cost_cny: 1.0,
  low_cost_bp: 50,
  low_prob_pct: 25,
  normal_cost_bp: 100,
  normal_prob_pct: 50,
  high_cost_bp: 200,
  high_prob_pct: 25,
};

const DEFAULT_FIXED_PARAMS = {
  value_per_1000_points_cny: 3.0,
  max_points_per_hour: 1000,
  fixed_cost_cny: 1.0,
};

const appState = {
  activeTab: "market",
  activeUserId: localStorage.getItem("tokenx_c2c_user") || "buyer_chen",
  system: null,
  market: {
    contractType: "",
    planId: "",
    sortBy: "priority",
    orders: [],
    selectedOrderId: null,
    selectedEvaluation: null,
    minRemainingHours: 4,
    weeklyParams: { ...DEFAULT_WEEKLY_PARAMS },
    fixedParams: { ...DEFAULT_FIXED_PARAMS },
    paramsOpen: false,
  },
  positions: [],
  ordersCenter: {
    subTab: "pending",
    scope: "user",
    data: null,
  },
  ledger: {
    scope: "user",
    entryType: "",
    data: null,
  },
};

const api = new TokenXApi(() => appState.activeUserId);

function esc(val) {
  return String(val ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function fmtFen(fen) {
  const n = Number(fen || 0) / 100;
  return `¥${n.toFixed(2)}`;
}

function fmtSignedFen(fen) {
  const n = Number(fen || 0) / 100;
  const sign = n > 0 ? "+" : "";
  return `${sign}¥${n.toFixed(2)}`;
}

function fmtStatusBadge(status) {
  const map = {
    OPEN: ["挂牌中", "badge-weekly"],
    LOCKED: ["已锁定待交割", "badge-warn"],
    PENDING: ["待交割", "badge-warn"],
    PENDING_SETTLEMENT: ["待交割", "badge-warn"],
    SETTLED: ["已交割成交", "badge-pos"],
    CANCELLED: ["卖方已撤销", "badge-muted"],
    EXPIRED: ["已过期", "badge-muted"],
    FAILED: ["交割失败取消", "badge-neg"],
    TIMEOUT: ["交割超时取消", "badge-neg"],
  };
  const [label, cls] = map[status] || [status, "badge-muted"];
  return `<span class="badge ${cls}">${esc(label)}</span>`;
}

function fmtRole(role) {
  if (role === "BUYER") return "买方";
  if (role === "SELLER") return "卖方";
  return role;
}

function toast(message, type = "ok") {
  const host = document.getElementById("toast-host");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = message;
  host.appendChild(el);
  setTimeout(() => {
    el.remove();
  }, 4500);
}

function openModal(title, html, onBind) {
  document.getElementById("modal-title").textContent = title;
  const body = document.getElementById("modal-body");
  body.innerHTML = html;
  document.getElementById("modal-backdrop").classList.remove("hidden");
  if (onBind) onBind(body);
}

function closeModal() {
  document.getElementById("modal-backdrop").classList.add("hidden");
  document.getElementById("modal-body").innerHTML = "";
}

function buildValuationPayload(contractType) {
  if (contractType === "WEEKLY") {
    const p = appState.market.weeklyParams;
    return {
      tasks_per_hour: Number(p.tasks_per_hour),
      value_per_task_cny: Number(p.value_per_task_cny),
      fixed_cost_cny: Number(p.fixed_cost_cny),
      scenarios: [
        { name: "low", cost_bp: Number(p.low_cost_bp), prob_pct: Number(p.low_prob_pct) },
        { name: "normal", cost_bp: Number(p.normal_cost_bp), prob_pct: Number(p.normal_prob_pct) },
        { name: "high", cost_bp: Number(p.high_cost_bp), prob_pct: Number(p.high_prob_pct) },
      ],
    };
  }
  const p = appState.market.fixedParams;
  return {
    value_per_1000_points_cny: Number(p.value_per_1000_points_cny),
    max_points_per_hour: Number(p.max_points_per_hour),
    fixed_cost_cny: Number(p.fixed_cost_cny),
  };
}

// ---------------------------------------------------------------------------
// Data Loading & Sync
// ---------------------------------------------------------------------------
async function refreshTopbar() {
  const state = await api.getState();
  appState.system = state;
  if (state.active_user && state.active_user.user_id !== appState.activeUserId) {
    appState.activeUserId = state.active_user.user_id;
    localStorage.setItem("tokenx_c2c_user", appState.activeUserId);
  }

  const sel = document.getElementById("topbar-user-select");
  sel.innerHTML = state.users
    .map(
      (u) =>
        `<option value="${esc(u.user_id)}" ${u.user_id === appState.activeUserId ? "selected" : ""}>${esc(
          u.display_name
        )}</option>`
    )
    .join("");

  const cur = state.active_user;
  document.getElementById("topbar-avail-cash").textContent = cur ? `¥${cur.available_cny}` : "¥0.00";
  document.getElementById("topbar-frozen-cash").textContent = cur ? `¥${cur.frozen_cny}` : "¥0.00";
  document.getElementById("topbar-clock").textContent = `${state.clock.display} CST`;

  const pill = document.getElementById("topbar-conservation");
  const ok = state.conservation && state.conservation.ok;
  pill.className = `env-pill ${ok ? "ok" : "err"}`;
  pill.innerHTML = `<span class="dot"></span><span>模拟环境 · ${ok ? "守恒正常" : "守恒异常"}</span>`;

  const pendingCnt = (state.stats && state.stats.pending_settlements) || 0;
  const simTab = document.querySelector('.nav-tab[data-tab="simulator"]');
  const ordTab = document.querySelector('.nav-tab[data-tab="orders"]');
  if (simTab) {
    simTab.innerHTML = pendingCnt > 0 ? `模拟控制台 <span class="badge badge-warn mono">${pendingCnt}</span>` : "模拟控制台";
  }
  if (ordTab) {
    ordTab.innerHTML = pendingCnt > 0 ? `订单中心 <span class="badge badge-warn mono">${pendingCnt}</span>` : "订单中心";
  }
}

async function refreshActiveTab() {
  try {
    await refreshTopbar();
    if (appState.activeTab === "market") {
      await loadMarketView();
    } else if (appState.activeTab === "positions") {
      await loadPositionsView();
    } else if (appState.activeTab === "orders") {
      await loadOrdersView();
    } else if (appState.activeTab === "ledger") {
      await loadLedgerView();
    } else if (appState.activeTab === "simulator") {
      await loadSimulatorView();
    }
  } catch (err) {
    toast(err.message || "加载数据失败", "err");
  }
}

function switchTab(tabName) {
  appState.activeTab = tabName;
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tabName);
  });
  document.querySelectorAll(".view").forEach((sec) => {
    sec.classList.toggle("active", sec.id === `view-${tabName}`);
  });
  refreshActiveTab();
}

// ---------------------------------------------------------------------------
// View 1: Trading Market (交易市场 + 实时估值曲线)
// ---------------------------------------------------------------------------
async function loadMarketView() {
  const m = appState.market;
  const resp = await api.getMarketOrders({
    contractType: m.contractType,
    planId: m.planId,
    sortBy: m.sortBy,
  });
  m.orders = resp.orders;

  if (!m.selectedOrderId || !m.orders.some((o) => o.order_id === m.selectedOrderId)) {
    m.selectedOrderId = m.orders.length ? m.orders[0].order_id : null;
    if (m.selectedOrderId) {
      const selOrd = m.orders[0];
      m.minRemainingHours = selOrd.order_id === "ORD-A" ? 4 : selOrd.order_id === "ORD-B" ? 2 : 0;
    }
  }

  if (m.selectedOrderId) {
    const selOrd = m.orders.find((o) => o.order_id === m.selectedOrderId);
    m.selectedEvaluation = await api.evaluateOrder(m.selectedOrderId, {
      minRemainingMinutes: Math.max(0, Math.round(Number(m.minRemainingHours || 0) * 60)),
      params: buildValuationPayload(selOrd.contract_type),
    });
  } else {
    m.selectedEvaluation = null;
  }

  renderMarketView();
}

async function refreshSelectedEvaluation() {
  const m = appState.market;
  if (!m.selectedOrderId) return;
  const selOrd = m.orders.find((o) => o.order_id === m.selectedOrderId);
  if (!selOrd) return;
  try {
    m.selectedEvaluation = await api.evaluateOrder(m.selectedOrderId, {
      minRemainingMinutes: Math.max(0, Math.round(Number(m.minRemainingHours || 0) * 60)),
      params: buildValuationPayload(selOrd.contract_type),
    });
    renderMarketInspector();
  } catch (err) {
    toast(err.message, "err");
  }
}

function renderMarketView() {
  const m = appState.market;
  const plans = (appState.system && appState.system.plans) || [];
  const container = document.getElementById("view-market");

  const rowsHtml = m.orders.length
    ? m.orders
        .map((o) => {
          const isSelected = o.order_id === m.selectedOrderId;
          const isOwn = o.seller_user_id === appState.activeUserId;
          const profitFen = o.valuation.expected_profit_fen;
          const profitCls = profitFen >= 0 ? "text-pos" : "text-neg";
          const expiryWarn = o.remaining_s <= 2.5 * 3600 ? "text-warn" : "";
          const cBadge =
            o.contract_type === "WEEKLY"
              ? `<span class="badge badge-weekly">WEEKLY</span>`
              : `<span class="badge badge-fixed">FIXED</span>`;
          const tokenRef =
            o.token_equiv_reference > 0
              ? `<div class="text-muted" style="font-size:10px">≈ ${(o.token_equiv_reference / 1e6).toFixed(2)}M 参考Token</div>`
              : "";
          return `
            <tr class="clickable ${isSelected ? "selected" : ""}" data-order-row="${esc(o.order_id)}">
              <td>
                <div class="mono" style="font-weight:700">${esc(o.order_id)} <span class="badge badge-muted">#${o.spec_rank}</span></div>
                <div class="text-muted" style="font-size:11px">${esc(o.seller_name)}</div>
              </td>
              <td>
                <div style="display:flex;align-items:center;gap:5px">${cBadge}<strong>${esc(o.plan_name)}</strong></div>
                <div class="text-muted" style="font-size:11px">周期 ${esc(o.cycle_id)} · ${esc(o.plan_tier)} ${
                  o.scenario_tag ? `· <span class="text-accent">${esc(o.scenario_tag)}</span>` : ""
                }</div>
              </td>
              <td class="num-col mono">
                <div style="font-weight:700">${esc(o.quantity_display)}</div>
                ${tokenRef}
              </td>
              <td class="num-col mono">
                <div class="${expiryWarn}" style="font-weight:600">${esc(o.remaining_display)}</div>
                <div class="text-muted" style="font-size:10px">E: ${esc(o.quota_expires_short)}</div>
              </td>
              <td class="num-col mono" style="font-weight:700;font-size:13px">¥${esc(o.ask_price_cny)}</td>
              <td class="num-col mono text-sec">${esc(o.unit_price_display)}</td>
              <td class="num-col mono">
                <div>¥${esc(o.valuation.max_bid_cny)}</div>
                <div class="${profitCls}" style="font-size:11px">${fmtSignedFen(profitFen)}</div>
              </td>
              <td class="num-col">
                ${
                  isOwn
                    ? `<button class="btn btn-sm" disabled title="禁止自成交">本人挂单</button>`
                    : `<button class="btn btn-buy btn-sm" data-quick-buy="${esc(o.order_id)}">购买</button>`
                }
              </td>
            </tr>
          `;
        })
        .join("")
    : `<tr><td colspan="8" class="empty-state">当前筛选条件下暂无在售卖单（可在「我的持仓」发布卖单或去「模拟控制台」重置市场）</td></tr>`;

  container.innerHTML = `
    <div class="market-grid">
      <div class="panel">
        <div class="panel-header">
          <div class="panel-title">
            <span>现货卖单盘口</span>
            <span class="badge badge-muted mono">${m.orders.length} 笔在售</span>
          </div>
          <div class="toolbar">
            <div class="pill-group" id="mkt-type-pills">
              <button class="pill-btn ${m.contractType === "" ? "active" : ""}" data-ctype="">全部</button>
              <button class="pill-btn ${m.contractType === "WEEKLY" ? "active" : ""}" data-ctype="WEEKLY">WEEKLY 订阅余量</button>
              <button class="pill-btn ${m.contractType === "FIXED" ? "active" : ""}" data-ctype="FIXED">FIXED 明确额度</button>
            </div>
            <select id="mkt-plan-filter" class="ctrl">
              <option value="">全部套餐</option>
              ${plans
                .map(
                  (p) =>
                    `<option value="${esc(p.plan_id)}" ${m.planId === p.plan_id ? "selected" : ""}>${esc(p.name)}</option>`
                )
                .join("")}
            </select>
            <select id="mkt-sort-select" class="ctrl">
              <option value="priority" ${m.sortBy === "priority" ? "selected" : ""}>价格时间优先（同规格）</option>
              <option value="price_asc" ${m.sortBy === "price_asc" ? "selected" : ""}>整包价格从低到高</option>
              <option value="profit_desc" ${m.sortBy === "profit_desc" ? "selected" : ""}>预期净收益从高到低</option>
              <option value="expiry_asc" ${m.sortBy === "expiry_asc" ? "selected" : ""}>到期时间从近到远</option>
            </select>
            <button id="mkt-refresh-btn" class="btn btn-sm">刷新</button>
          </div>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr>
                <th>卖单 / 排序</th>
                <th>套餐与合约规格</th>
                <th class="num-col">剩余额度</th>
                <th class="num-col">到期倒计时</th>
                <th class="num-col">整包价格</th>
                <th class="num-col">单位价格</th>
                <th class="num-col">估值 / 净收益</th>
                <th class="num-col">操作</th>
              </tr>
            </thead>
            <tbody>${rowsHtml}</tbody>
          </table>
        </div>
      </div>

      <div id="market-inspector" class="panel"></div>
    </div>
  `;

  container.querySelectorAll("#mkt-type-pills .pill-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      appState.market.contractType = btn.dataset.ctype;
      loadMarketView();
    });
  });
  document.getElementById("mkt-plan-filter").addEventListener("change", (e) => {
    appState.market.planId = e.target.value;
    loadMarketView();
  });
  document.getElementById("mkt-sort-select").addEventListener("change", (e) => {
    appState.market.sortBy = e.target.value;
    loadMarketView();
  });
  document.getElementById("mkt-refresh-btn").addEventListener("click", () => loadMarketView());

  container.querySelectorAll("[data-order-row]").forEach((row) => {
    row.addEventListener("click", async (e) => {
      if (e.target.closest("[data-quick-buy]")) return;
      const oid = row.dataset.orderRow;
      appState.market.selectedOrderId = oid;
      appState.market.minRemainingHours = oid === "ORD-A" ? 4 : oid === "ORD-B" ? 2 : 0;
      container.querySelectorAll("[data-order-row]").forEach((r) => r.classList.toggle("selected", r.dataset.orderRow === oid));
      await refreshSelectedEvaluation();
    });
  });

  container.querySelectorAll("[data-quick-buy]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const oid = btn.dataset.quickBuy;
      appState.market.selectedOrderId = oid;
      appState.market.minRemainingHours = oid === "ORD-A" ? 4 : oid === "ORD-B" ? 2 : 0;
      container.querySelectorAll("[data-order-row]").forEach((r) => r.classList.toggle("selected", r.dataset.orderRow === oid));
      await refreshSelectedEvaluation();
      const inspector = document.getElementById("market-inspector");
      if (inspector) inspector.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
  });

  renderMarketInspector();
}

function renderMarketInspector() {
  const box = document.getElementById("market-inspector");
  if (!box) return;
  const ev = appState.market.selectedEvaluation;
  if (!ev) {
    box.innerHTML = `<div class="panel-header"><div class="panel-title">估值与交割分析</div></div><div class="empty-state">请从左侧盘口选择一笔卖单查看估值曲线与交割条件</div>`;
    return;
  }

  const v = ev.valuation;
  const dl = v.deadline;
  const isOwn = ev.seller_user_id === appState.activeUserId;
  const curUser = appState.system && appState.system.active_user;
  const insufficientCash = curUser && curUser.available_fen < ev.ask_price_fen;
  const profitCls = v.expected_profit_fen >= 0 ? "text-pos" : "text-neg";
  const canBuy = !isOwn && dl.accepted && !insufficientCash && ev.status === "OPEN";

  const curveSvg = renderValuationCurveSvg({
    curve: v.curve || [],
    askPriceFen: ev.ask_price_fen,
    effectiveMinutes: v.effective_remaining_minutes,
    currentMaxBidFen: v.max_bid_fen,
  });

  const scenarioRows = (v.scenarios || [])
    .map(
      (sc) => `
      <tr>
        <td>${esc(sc.label)}</td>
        <td class="num-col mono">${sc.cost_bp} ${ev.contract_type === "WEEKLY" ? "bp" : "点"}</td>
        <td class="num-col mono">${sc.prob_pct}%</td>
        <td class="num-col mono">${sc.tasks} 组</td>
        <td class="num-col mono">${esc(sc.usable_display)}</td>
        <td class="num-col mono">¥${esc(sc.gross_value_cny)}</td>
      </tr>
    `
    )
    .join("");

  const paramsHtml =
    ev.contract_type === "WEEKLY"
      ? `
        <div class="form-grid">
          <div class="field"><label>任务速率 (组/小时)</label><input id="vp-speed" class="ctrl mono" type="number" step="0.5" min="0" value="${appState.market.weeklyParams.tasks_per_hour}" /></div>
          <div class="field"><label>每组任务价值 (元)</label><input id="vp-val" class="ctrl mono" type="number" step="0.1" min="0" value="${appState.market.weeklyParams.value_per_task_cny}" /></div>
          <div class="field"><label>固定交易成本 (元)</label><input id="vp-cost" class="ctrl mono" type="number" step="0.1" min="0" value="${appState.market.weeklyParams.fixed_cost_cny}" /></div>
          <div class="field"><label>低消耗 (bp / %)</label><div style="display:flex;gap:4px"><input id="vp-l-bp" class="ctrl mono" style="width:55%" type="number" value="${appState.market.weeklyParams.low_cost_bp}" /><input id="vp-l-p" class="ctrl mono" style="width:45%" type="number" value="${appState.market.weeklyParams.low_prob_pct}" /></div></div>
          <div class="field"><label>常规 (bp / %)</label><div style="display:flex;gap:4px"><input id="vp-n-bp" class="ctrl mono" style="width:55%" type="number" value="${appState.market.weeklyParams.normal_cost_bp}" /><input id="vp-n-p" class="ctrl mono" style="width:45%" type="number" value="${appState.market.weeklyParams.normal_prob_pct}" /></div></div>
          <div class="field"><label>高消耗 (bp / %)</label><div style="display:flex;gap:4px"><input id="vp-h-bp" class="ctrl mono" style="width:55%" type="number" value="${appState.market.weeklyParams.high_cost_bp}" /><input id="vp-h-p" class="ctrl mono" style="width:45%" type="number" value="${appState.market.weeklyParams.high_prob_pct}" /></div></div>
        </div>
      `
      : `
        <div class="form-grid">
          <div class="field"><label>每千点价值 (元)</label><input id="fp-val" class="ctrl mono" type="number" step="0.5" min="0" value="${appState.market.fixedParams.value_per_1000_points_cny}" /></div>
          <div class="field"><label>每小时使用上限 (点)</label><input id="fp-cap" class="ctrl mono" type="number" step="100" min="0" value="${appState.market.fixedParams.max_points_per_hour}" /></div>
          <div class="field"><label>固定交易成本 (元)</label><input id="fp-cost" class="ctrl mono" type="number" step="0.1" min="0" value="${appState.market.fixedParams.fixed_cost_cny}" /></div>
        </div>
      `;

  box.innerHTML = `
    <div class="panel-header">
      <div class="panel-title">
        <span class="mono">${esc(ev.order_id)}</span>
        <span>${esc(ev.plan_name)}</span>
      </div>
      <span class="badge ${ev.contract_type === "WEEKLY" ? "badge-weekly" : "badge-fixed"}">${esc(ev.quantity_display)} · ¥${esc(ev.ask_price_cny)}</span>
    </div>
    <div class="panel-body">
      <div style="font-size:11px;color:var(--text-secondary);display:flex;gap:10px;flex-wrap:wrap;margin-bottom:6px">
        <span>档位: <strong>${esc(ev.plan_tier)}</strong></span>
        <span>周期: <strong class="mono">${esc(ev.cycle_id)}</strong></span>
        <span>规则: <strong class="mono">${esc(ev.rule_version)}</strong></span>
        ${ev.shared_pool_key ? `<span>共享池: <strong class="mono">${esc(ev.shared_pool_key)}</strong></span>` : ""}
      </div>

      <!-- L / D / E Triad -->
      <div class="time-triad">
        <div class="time-box">
          <div class="tag">L 报价失效</div>
          <div class="val mono">${esc(ev.times.listing_expires_display.slice(5, 16))}</div>
        </div>
        <div class="time-box">
          <div class="tag">D 最迟交割</div>
          <div class="val mono ${dl.accepted ? "text-pos" : "text-neg"}">${esc(ev.times.delivery_deadline_display.slice(5, 16))}</div>
        </div>
        <div class="time-box">
          <div class="tag">E 原套餐到期</div>
          <div class="val mono">${esc(ev.times.quota_expires_display.slice(5, 16))}</div>
        </div>
      </div>

      <!-- Buyer H input -->
      <div class="form-row" style="justify-content:space-between;background:#0d1422;padding:7px 9px;border-radius:5px;border:1px solid var(--border)">
        <div style="display:flex;align-items:center;gap:6px">
          <label for="buy-min-h" style="font-size:12px;color:var(--text-secondary)">最低可用时间 H (小时)</label>
          <input id="buy-min-h" class="ctrl mono" type="number" step="0.5" min="0" max="24" style="width:68px" value="${appState.market.minRemainingHours}" />
        </div>
        <div style="display:flex;gap:4px">
          ${[0, 2, 4, 6]
            .map(
              (h) =>
                `<button class="btn btn-sm ${Number(appState.market.minRemainingHours) === h ? "btn-primary" : ""}" data-preset-h="${h}">${h}h</button>`
            )
            .join("")}
        </div>
      </div>

      <div style="font-size:11px;color:var(--text-muted);margin-bottom:6px">
        D = min(接单时间 + 10分钟, E - H)；交割后最保守有效时长 E - D = <strong class="mono text-primary">${esc(ev.times.effective_remaining_display)}</strong>（${v.effective_remaining_minutes} 分钟）
      </div>

      ${!dl.accepted ? `<div class="alert alert-err">拒单预警：${esc(dl.error_message)}</div>` : ""}
      ${isOwn ? `<div class="alert alert-err">当前模拟用户为该单卖方，系统禁止自成交。请在右上角切换为买家（如苏沐晨）。</div>` : ""}
      ${!isOwn && insufficientCash ? `<div class="alert alert-err">当前买家可用资金不足（需要 ¥${esc(ev.ask_price_cny)}，当前可用 ¥${esc(curUser.available_cny)}）。</div>` : ""}

      <!-- 4 Core Valuation KPIs -->
      <div class="kpi-grid-2" style="margin-top:8px">
        <div class="kpi-box">
          <div class="kpi-label">建议最高购买价（预期估值）</div>
          <div class="kpi-value mono text-accent">¥${esc(v.max_bid_cny)}</div>
          <div class="kpi-sub mono">毛价值 ¥${esc(v.gross_expected_value_cny)} − 固定成本</div>
        </div>
        <div class="kpi-box">
          <div class="kpi-label">预期净收益（对比售价 ¥${esc(ev.ask_price_cny)}）</div>
          <div class="kpi-value mono ${profitCls}">${fmtSignedFen(v.expected_profit_fen)}</div>
          <div class="kpi-sub">${v.expected_profit_fen >= 0 ? "报价低于预期净值" : "报价高于预期净值"}</div>
        </div>
        <div class="kpi-box">
          <div class="kpi-label">保守估值（最差消耗情景）</div>
          <div class="kpi-value mono text-warn">¥${esc(v.conservative_max_bid_cny)}</div>
          <div class="kpi-sub mono">最差毛价值 ¥${esc(v.conservative_gross_value_cny)}</div>
        </div>
        <div class="kpi-box">
          <div class="kpi-label">预计可使用量 / 预期任务</div>
          <div class="kpi-value mono">${esc(v.expected_usable_display)}</div>
          <div class="kpi-sub mono">约 ${Number(v.expected_tasks).toFixed(2)} ${ev.contract_type === "WEEKLY" ? "组任务" : "千点"}</div>
        </div>
      </div>

      <!-- Curve Chart -->
      <div class="chart-box">${curveSvg}</div>

      <!-- Scenario breakdown -->
      <div class="table-wrap" style="border:1px solid var(--border);border-radius:4px;margin-bottom:8px">
        <table class="data-table">
          <thead>
            <tr>
              <th>情景</th>
              <th class="num-col">单组消耗</th>
              <th class="num-col">概率</th>
              <th class="num-col">任务数</th>
              <th class="num-col">预计消耗</th>
              <th class="num-col">毛价值</th>
            </tr>
          </thead>
          <tbody>${scenarioRows}</tbody>
        </table>
      </div>

      <!-- Editable Valuation Parameters -->
      <details class="collapsible" id="val-params-details" ${appState.market.paramsOpen ? "open" : ""}>
        <summary>调整估值模型参数（自定义定价假设）</summary>
        <div class="collapsible-body">
          ${paramsHtml}
          <div class="form-row" style="margin-top:8px;margin-bottom:0;justify-content:flex-end">
            <button id="btn-reset-vparams" class="btn btn-sm">恢复默认参数</button>
            <button id="btn-apply-vparams" class="btn btn-primary btn-sm">应用并重算</button>
          </div>
        </div>
      </details>

      <div class="text-muted" style="font-size:11px;margin:6px 0 10px">
        提示：${esc(v.advisory_notice)} 实际交割仍按整包约定额度 ${esc(ev.quantity_display)} 核验转移。
      </div>

      <button id="btn-confirm-buy" class="btn btn-buy btn-block" ${canBuy ? "" : "disabled"}>
        确认购买并冻结资金 ¥${esc(ev.ask_price_cny)}（最迟交割 ${esc(ev.times.delivery_deadline_display.slice(11, 16))}）
      </button>
    </div>
  `;

  document.getElementById("buy-min-h").addEventListener("change", (e) => {
    appState.market.minRemainingHours = Math.max(0, Number(e.target.value || 0));
    refreshSelectedEvaluation();
  });
  box.querySelectorAll("[data-preset-h]").forEach((btn) => {
    btn.addEventListener("click", () => {
      appState.market.minRemainingHours = Number(btn.dataset.presetH);
      refreshSelectedEvaluation();
    });
  });

  const det = document.getElementById("val-params-details");
  det.addEventListener("toggle", () => {
    appState.market.paramsOpen = det.open;
  });

  document.getElementById("btn-reset-vparams").addEventListener("click", () => {
    appState.market.weeklyParams = { ...DEFAULT_WEEKLY_PARAMS };
    appState.market.fixedParams = { ...DEFAULT_FIXED_PARAMS };
    refreshSelectedEvaluation();
  });

  document.getElementById("btn-apply-vparams").addEventListener("click", () => {
    if (ev.contract_type === "WEEKLY") {
      appState.market.weeklyParams = {
        tasks_per_hour: Number(document.getElementById("vp-speed").value),
        value_per_task_cny: Number(document.getElementById("vp-val").value),
        fixed_cost_cny: Number(document.getElementById("vp-cost").value),
        low_cost_bp: Number(document.getElementById("vp-l-bp").value),
        low_prob_pct: Number(document.getElementById("vp-l-p").value),
        normal_cost_bp: Number(document.getElementById("vp-n-bp").value),
        normal_prob_pct: Number(document.getElementById("vp-n-p").value),
        high_cost_bp: Number(document.getElementById("vp-h-bp").value),
        high_prob_pct: Number(document.getElementById("vp-h-p").value),
      };
    } else {
      appState.market.fixedParams = {
        value_per_1000_points_cny: Number(document.getElementById("fp-val").value),
        max_points_per_hour: Number(document.getElementById("fp-cap").value),
        fixed_cost_cny: Number(document.getElementById("fp-cost").value),
      };
    }
    refreshSelectedEvaluation();
  });

  document.getElementById("btn-confirm-buy").addEventListener("click", async () => {
    try {
      const minRemMinutes = Math.max(0, Math.round(Number(appState.market.minRemainingHours || 0) * 60));
      const res = await api.buyOrder(ev.order_id, { minRemainingMinutes: minRemMinutes });
      toast(
        `已锁定卖单 ${res.order_id}，冻结 ¥${(res.price_fen / 100).toFixed(2)}，交割单 ${res.settlement_id}（最迟 ${res.delivery_deadline_display.slice(11, 16)}）`,
        "ok"
      );
      await refreshActiveTab();
    } catch (err) {
      toast(err.message, "err");
    }
  });
}

// ---------------------------------------------------------------------------
// View 2: My Positions (我的持仓)
// ---------------------------------------------------------------------------
async function loadPositionsView() {
  const resp = await api.getPositions();
  appState.positions = resp.positions;
  renderPositionsView();
}

function renderPositionsView() {
  const pos = appState.positions;
  const plans = (appState.system && appState.system.plans) || [];
  const container = document.getElementById("view-positions");

  const sellableCount = pos.filter((p) => p.can_list).length;
  const frozenCount = pos.filter((p) => p.frozen_units > 0).length;
  const purchasedCount = pos.filter((p) => p.holding_role === "PURCHASED").length;

  const rowsHtml = pos.length
    ? pos
        .map((p) => {
          const roleBadge =
            p.holding_role === "PURCHASED"
              ? `<span class="badge badge-pos">已购入（仅自用）</span>`
              : `<span class="badge badge-weekly">原始持有</span>`;
          const orderInfo = p.active_order_id
            ? `<div class="mono text-warn" style="font-size:11px">卖单 ${esc(p.active_order_id)} (${esc(p.active_order_status)} · ¥${esc(p.active_ask_price_cny)})</div>`
            : "";
          return `
            <tr>
              <td>
                <div class="mono" style="font-weight:700">${esc(p.lot_id)}</div>
                <div style="margin-top:2px">${roleBadge}</div>
              </td>
              <td>
                <div><strong>${esc(p.plan_name)}</strong> <span class="badge ${p.contract_type === "WEEKLY" ? "badge-weekly" : "badge-fixed"}">${p.contract_type}</span></div>
                <div class="text-muted" style="font-size:11px">周期 ${esc(p.cycle_id)} · 档位 ${esc(p.plan_tier)} ${
                  p.shared_pool_key ? `· 共享池 ${esc(p.shared_pool_key)}` : ""
                }</div>
                ${orderInfo}
              </td>
              <td class="num-col mono">${esc(p.seller_available_display)}</td>
              <td class="num-col mono text-warn">${esc(p.frozen_display)}</td>
              <td class="num-col mono text-pos">${esc(p.buyer_available_display)}</td>
              <td class="num-col mono text-sec">${esc(p.consumed_display)} / ${esc(p.expired_display)}</td>
              <td class="num-col mono">
                <div class="${p.is_expired ? "text-neg" : ""}">${esc(p.remaining_display)}</div>
                <div class="text-muted" style="font-size:10px">${esc(p.quota_expires_display.slice(5, 16))}</div>
              </td>
              <td class="num-col">
                <div style="display:flex;gap:5px;justify-content:flex-end;flex-wrap:wrap">
                  ${
                    p.can_list
                      ? `<button class="btn btn-primary btn-sm" data-list-lot="${esc(p.lot_id)}">发布卖单</button>`
                      : p.holding_role === "PURCHASED"
                      ? `<button class="btn btn-sm" disabled title="第一版暂不支持二次转售">不可转售</button>`
                      : ""
                  }
                  ${
                    p.can_consume
                      ? `<button class="btn btn-buy btn-sm" data-consume-lot="${esc(p.lot_id)}">模拟消费</button>`
                      : ""
                  }
                  ${
                    p.active_order_id && p.active_order_status === "OPEN" && p.seller_user_id === appState.activeUserId
                      ? `<button class="btn btn-danger btn-sm" data-cancel-ord="${esc(p.active_order_id)}">撤销挂牌</button>`
                      : ""
                  }
                </div>
              </td>
            </tr>
          `;
        })
        .join("")
    : `<tr><td colspan="8" class="empty-state">当前模拟用户暂无持仓批次。可前往「交易市场」购买额度，或在下方登记新的模拟批次。</td></tr>`;

  container.innerHTML = `
    <div class="kpi-grid" style="margin-bottom:12px">
      <div class="kpi-box"><div class="kpi-label">当前持仓批次</div><div class="kpi-value mono">${pos.length}</div></div>
      <div class="kpi-box"><div class="kpi-label">可挂牌出售批次</div><div class="kpi-value mono text-accent">${sellableCount}</div></div>
      <div class="kpi-box"><div class="kpi-label">待交割冻结批次</div><div class="kpi-value mono text-warn">${frozenCount}</div></div>
      <div class="kpi-box"><div class="kpi-label">已购入自用批次</div><div class="kpi-value mono text-pos">${purchasedCount}</div></div>
    </div>

    <div class="panel">
      <div class="panel-header">
        <div class="panel-title">个人套餐持仓明细（整包交易 · 禁止二次转售）</div>
        <button id="pos-refresh" class="btn btn-sm">刷新持仓</button>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>批次 / 来源</th>
              <th>套餐与周期</th>
              <th class="num-col">可出售余量</th>
              <th class="num-col">已冻结余量</th>
              <th class="num-col">已购买余量</th>
              <th class="num-col">已消耗 / 已失效</th>
              <th class="num-col">到期倒计时</th>
              <th class="num-col">操作</th>
            </tr>
          </thead>
          <tbody>${rowsHtml}</tbody>
        </table>
      </div>
    </div>

    <div class="panel">
      <div class="panel-header">
        <div class="panel-title">登记新模拟套餐批次（验证 ChatGPT / Codex 共享额度池防重复登记）</div>
      </div>
      <div class="panel-body">
        <form id="reg-lot-form" class="form-grid" style="align-items:end">
          <div class="field">
            <label>选择套餐产品</label>
            <select id="reg-plan-id" class="ctrl">
              ${plans
                .map(
                  (p) =>
                    `<option value="${esc(p.plan_id)}" data-ctype="${esc(p.contract_type)}">${esc(p.name)} (${p.contract_type})</option>`
                )
                .join("")}
            </select>
          </div>
          <div class="field">
            <label>周期编号 (Cycle ID)</label>
            <input id="reg-cycle-id" class="ctrl mono" value="2026-W53" required />
          </div>
          <div class="field">
            <label id="reg-units-label">剩余额度 (WEEKLY 填 pp / FIXED 填点数)</label>
            <input id="reg-units" class="ctrl mono" type="number" step="1" min="1" value="25" required />
          </div>
          <div class="field">
            <label>原套餐到期时间 (北京时间)</label>
            <input id="reg-expiry" class="ctrl mono" value="2026-12-31 22:00:00" required />
          </div>
          <div class="field">
            <button type="submit" class="btn btn-primary">登记批次</button>
          </div>
        </form>
      </div>
    </div>
  `;

  document.getElementById("pos-refresh").addEventListener("click", () => loadPositionsView());

  container.querySelectorAll("[data-list-lot]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const lot = pos.find((p) => p.lot_id === btn.dataset.listLot);
      if (!lot) return;
      openModal(
        `发布卖单 — ${lot.plan_name}`,
        `
          <div class="alert alert-info">整包挂牌数量：<strong class="mono">${esc(lot.seller_available_display)}</strong> · 原到期时间 <strong class="mono">${esc(lot.quota_expires_display)}</strong></div>
          <form id="list-order-form">
            <div class="field" style="margin-bottom:10px">
              <label>整包售价（元）</label>
              <input id="modal-ask-cny" class="ctrl mono" type="number" step="0.5" min="0.01" value="${lot.contract_type === "WEEKLY" ? "18.00" : "5.00"}" required />
            </div>
            <div class="field" style="margin-bottom:12px">
              <label>报价失效时间 L（北京时间，不得晚于到期时间 E）</label>
              <input id="modal-list-exp" class="ctrl mono" value="${esc(lot.quota_expires_display)}" required />
            </div>
            <div style="display:flex;gap:8px;justify-content:flex-end">
              <button type="button" class="btn" id="modal-cancel-btn">取消</button>
              <button type="submit" class="btn btn-primary">确认挂牌</button>
            </div>
          </form>
        `,
        (body) => {
          body.querySelector("#modal-cancel-btn").addEventListener("click", closeModal);
          body.querySelector("#list-order-form").addEventListener("submit", async (e) => {
            e.preventDefault();
            try {
              const askCny = Number(body.querySelector("#modal-ask-cny").value);
              const askFen = Math.round(askCny * 100);
              const listExp = body.querySelector("#modal-list-exp").value.trim();
              const res = await api.createOrder({
                lotId: lot.lot_id,
                askPriceFen: askFen,
                listingExpiresAt: listExp,
              });
              closeModal();
              toast(`卖单 ${res.order_id} 挂牌成功（整包价 ¥${(res.ask_price_fen / 100).toFixed(2)}）`, "ok");
              await refreshActiveTab();
            } catch (err) {
              toast(err.message, "err");
            }
          });
        }
      );
    });
  });

  container.querySelectorAll("[data-consume-lot]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const lot = pos.find((p) => p.lot_id === btn.dataset.consumeLot);
      if (!lot) return;
      const isWeekly = lot.contract_type === "WEEKLY";
      const defaultVal = isWeekly
        ? Math.min(12, lot.consumable_units / 100)
        : Math.min(4200, lot.consumable_units);
      openModal(
        `模拟额度消费 — ${lot.plan_name}`,
        `
          <div class="alert alert-info">当前可用余量：<strong class="mono">${esc(lot.consumable_display)}</strong>（严禁超额消费）</div>
          <form id="consume-form">
            <div class="field" style="margin-bottom:10px">
              <label>本次消费数量（${isWeekly ? "单位：pp，底层自动换算为整数 bp" : "单位：点"}）</label>
              <input id="modal-consume-amt" class="ctrl mono" type="number" step="${isWeekly ? "0.5" : "100"}" min="${isWeekly ? "0.01" : "1"}" value="${defaultVal}" required />
            </div>
            <div class="field" style="margin-bottom:12px">
              <label>用途备注</label>
              <input id="modal-consume-note" class="ctrl" value="课堂模拟任务推理消费" />
            </div>
            <div style="display:flex;gap:8px;justify-content:flex-end">
              <button type="button" class="btn" id="modal-cancel-btn">取消</button>
              <button type="submit" class="btn btn-buy">确认消费</button>
            </div>
          </form>
        `,
        (body) => {
          body.querySelector("#modal-cancel-btn").addEventListener("click", closeModal);
          body.querySelector("#consume-form").addEventListener("submit", async (e) => {
            e.preventDefault();
            try {
              const rawVal = Number(body.querySelector("#modal-consume-amt").value);
              const units = isWeekly ? Math.round(rawVal * 100) : Math.round(rawVal);
              const note = body.querySelector("#modal-consume-note").value.trim();
              const res = await api.consumeLot(lot.lot_id, { amountUnits: units, note });
              closeModal();
              toast(
                `消费成功！剩余可用 ${isWeekly ? (res.remaining_available_units / 100).toFixed(2) + " pp" : res.remaining_available_units + " 点"}`,
                "ok"
              );
              await refreshActiveTab();
            } catch (err) {
              toast(err.message, "err");
            }
          });
        }
      );
    });
  });

  container.querySelectorAll("[data-cancel-ord]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await api.cancelOrder(btn.dataset.cancelOrd);
        toast(`已撤销未锁定卖单 ${btn.dataset.cancelOrd}`, "ok");
        await refreshActiveTab();
      } catch (err) {
        toast(err.message, "err");
      }
    });
  });

  const regPlanSel = document.getElementById("reg-plan-id");
  regPlanSel.addEventListener("change", () => {
    const ctype = regPlanSel.selectedOptions[0].dataset.ctype;
    const cycleInp = document.getElementById("reg-cycle-id");
    const unitsInp = document.getElementById("reg-units");
    const expInp = document.getElementById("reg-expiry");
    if (ctype === "FIXED") {
      cycleInp.value = "API-202612-NEW";
      unitsInp.value = "3000";
      expInp.value = "2027-01-01 00:00:00";
    } else {
      cycleInp.value = "2026-W53";
      unitsInp.value = "25";
      expInp.value = "2026-12-31 22:00:00";
    }
  });

  document.getElementById("reg-lot-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const sel = document.getElementById("reg-plan-id");
      const planId = sel.value;
      const ctype = sel.selectedOptions[0].dataset.ctype;
      const cycleId = document.getElementById("reg-cycle-id").value.trim();
      const rawUnits = Number(document.getElementById("reg-units").value);
      const units = ctype === "WEEKLY" ? Math.round(rawUnits * 100) : Math.round(rawUnits);
      const expiry = document.getElementById("reg-expiry").value.trim();
      const res = await api.registerLot({ planId, cycleId, quotaExpiresAt: expiry, initialUnits: units });
      toast(`成功登记模拟批次 ${res.lot_id}`, "ok");
      await refreshActiveTab();
    } catch (err) {
      toast(err.message, "err");
    }
  });
}

// ---------------------------------------------------------------------------
// View 3: Orders Center (订单中心)
// ---------------------------------------------------------------------------
async function loadOrdersView() {
  const oc = appState.ordersCenter;
  oc.data = await api.getOrdersCenter({ scope: oc.scope });
  renderOrdersView();
}

function renderChecks(checks) {
  if (!checks || !checks.length) return "";
  return `<div class="check-list">${checks
    .map(
      (c) =>
        `<span class="check-pill ${c.passed ? "pass" : "fail"}" title="预期: ${esc(c.expected)} | 实际: ${esc(c.actual)}">${
          c.passed ? "✓" : "✗"
        } ${esc(c.label)}</span>`
    )
    .join("")}</div>`;
}

function renderOrdersView() {
  const oc = appState.ordersCenter;
  const d = oc.data;
  const container = document.getElementById("view-orders");
  if (!d) return;

  const tabs = [
    ["pending", `待交割订单 (${d.pending_settlements.length})`],
    ["my_sells", `我的卖单 (${d.my_sell_orders.length})`],
    ["my_buys", `我的买单 (${d.my_buy_orders.length})`],
    ["settled", `已成交订单 (${d.settled_trades.length})`],
    ["cancelled", `撤销及失败订单 (${d.cancelled_failed_orders.length + d.cancelled_failed_trades.length})`],
  ];

  let bodyHtml = "";
  if (oc.subTab === "my_sells") {
    const rows = d.my_sell_orders
      .map(
        (o) => `
        <tr>
          <td class="mono"><strong>${esc(o.order_id)}</strong><div class="text-muted" style="font-size:10px">${esc(o.lot_id)}</div></td>
          <td>${esc(o.plan_name)} <span class="badge ${o.contract_type === "WEEKLY" ? "badge-weekly" : "badge-fixed"}">${o.contract_type}</span></td>
          <td class="num-col mono">${esc(o.quantity_display)}</td>
          <td class="num-col mono">¥${esc(o.ask_price_cny)}</td>
          <td class="mono text-sec">L: ${esc(o.listing_expires_display.slice(5, 16))}<br/>E: ${esc(o.quota_expires_display.slice(5, 16))}</td>
          <td>${fmtStatusBadge(o.status)} ${o.cancel_reason ? `<div class="text-muted" style="font-size:10px">${esc(o.cancel_reason)}</div>` : ""}</td>
          <td class="num-col">
            ${
              o.can_cancel
                ? `<button class="btn btn-danger btn-sm" data-oc-cancel="${esc(o.order_id)}">撤销卖单</button>`
                : `<span class="text-muted">-</span>`
            }
          </td>
        </tr>
      `
      )
      .join("");
    bodyHtml = `
      <table class="data-table">
        <thead><tr><th>卖单 / 批次</th><th>套餐</th><th class="num-col">额度</th><th class="num-col">整包价</th><th>L / E 时间</th><th>状态</th><th class="num-col">操作</th></tr></thead>
        <tbody>${rows || `<tr><td colspan="7" class="empty-state">暂无卖单记录</td></tr>`}</tbody>
      </table>
    `;
  } else if (oc.subTab === "pending" || oc.subTab === "my_buys" || oc.subTab === "settled") {
    const list =
      oc.subTab === "pending"
        ? d.pending_settlements
        : oc.subTab === "my_buys"
        ? d.my_buy_orders
        : d.settled_trades;
    const rows = list
      .map(
        (t) => `
        <tr>
          <td class="mono"><strong>${esc(t.trade_id)}</strong><div class="text-muted" style="font-size:10px">${esc(t.settlement_id)} · ${esc(t.order_id)}</div></td>
          <td>
            <div><strong>${esc(t.plan_name)}</strong> (${esc(t.quantity_display)})</div>
            <div class="text-muted" style="font-size:11px">卖方: ${esc(t.seller_name)} → 买方: ${esc(t.buyer_name)}</div>
            ${renderChecks(t.verification_checks)}
          </td>
          <td class="num-col mono">¥${esc(t.price_cny)}</td>
          <td class="mono">
            <div>D: ${esc(t.delivery_deadline_display.slice(5, 16))}</div>
            <div class="text-muted" style="font-size:10px">E: ${esc(t.quota_expires_display.slice(5, 16))} (H=${t.min_remaining_minutes}m)</div>
          </td>
          <td>
            ${fmtStatusBadge(t.settlement_status)}
            ${t.failure_reason ? `<div class="text-neg" style="font-size:11px;margin-top:2px">${esc(t.failure_reason)}</div>` : ""}
          </td>
          <td class="num-col">
            ${
              t.settlement_status === "PENDING"
                ? `<div style="display:flex;gap:5px;justify-content:flex-end">
                     <button class="btn btn-buy btn-sm" data-oc-settle="${esc(t.settlement_id)}">正常交割</button>
                     <button class="btn btn-sm" data-go-sim="1">去控制台</button>
                   </div>`
                : `<span class="mono text-muted" style="font-size:11px">${esc(t.executed_display)}</span>`
            }
          </td>
        </tr>
      `
      )
      .join("");
    bodyHtml = `
      <table class="data-table">
        <thead><tr><th>成交 / 交割单</th><th>标的与交割核验</th><th class="num-col">金额</th><th>D / E 时间</th><th>状态</th><th class="num-col">操作 / 交割时间</th></tr></thead>
        <tbody>${rows || `<tr><td colspan="6" class="empty-state">暂无相关交易记录</td></tr>`}</tbody>
      </table>
    `;
  } else {
    const ordRows = d.cancelled_failed_orders
      .map(
        (o) => `
        <tr>
          <td class="mono">${esc(o.order_id)} <span class="badge badge-muted">卖单</span></td>
          <td>${esc(o.plan_name)} (${esc(o.quantity_display)})</td>
          <td class="num-col mono">¥${esc(o.ask_price_cny)}</td>
          <td>${fmtStatusBadge(o.status)}</td>
          <td class="text-sec">${esc(o.cancel_reason || "-")}</td>
        </tr>
      `
      )
      .join("");
    const trdRows = d.cancelled_failed_trades
      .map(
        (t) => `
        <tr>
          <td class="mono">${esc(t.settlement_id)} <span class="badge badge-neg">交割单</span></td>
          <td>${esc(t.plan_name)} (${esc(t.quantity_display)}) ${renderChecks(t.verification_checks)}</td>
          <td class="num-col mono">¥${esc(t.price_cny)}</td>
          <td>${fmtStatusBadge(t.settlement_status)}</td>
          <td class="text-neg">${esc(t.failure_reason || t.failure_code)}</td>
        </tr>
      `
      )
      .join("");
    bodyHtml = `
      <table class="data-table">
        <thead><tr><th>单号</th><th>标的与核验明细</th><th class="num-col">金额</th><th>状态</th><th>撤销 / 失败原因</th></tr></thead>
        <tbody>${ordRows + trdRows || `<tr><td colspan="5" class="empty-state">暂无撤销或失败记录</td></tr>`}</tbody>
      </table>
    `;
  }

  container.innerHTML = `
    <div class="panel">
      <div class="panel-header">
        <div class="sub-tabs" id="oc-subtabs">
          ${tabs
            .map(
              ([id, label]) =>
                `<button class="btn btn-sm ${oc.subTab === id ? "btn-primary" : ""}" data-oc-tab="${id}">${esc(label)}</button>`
            )
            .join("")}
        </div>
        <div class="toolbar">
          <div class="pill-group">
            <button class="pill-btn ${oc.scope === "user" ? "active" : ""}" data-oc-scope="user">仅当前用户</button>
            <button class="pill-btn ${oc.scope === "all" ? "active" : ""}" data-oc-scope="all">全市场视图</button>
          </div>
          <button id="oc-refresh" class="btn btn-sm">刷新</button>
        </div>
      </div>
      <div class="table-wrap">${bodyHtml}</div>
    </div>
  `;

  container.querySelectorAll("[data-oc-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      appState.ordersCenter.subTab = btn.dataset.ocTab;
      renderOrdersView();
    });
  });
  container.querySelectorAll("[data-oc-scope]").forEach((btn) => {
    btn.addEventListener("click", () => {
      appState.ordersCenter.scope = btn.dataset.ocScope;
      loadOrdersView();
    });
  });
  document.getElementById("oc-refresh").addEventListener("click", () => loadOrdersView());

  container.querySelectorAll("[data-oc-cancel]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await api.cancelOrder(btn.dataset.ocCancel);
        toast(`卖单 ${btn.dataset.ocCancel} 已撤销`, "ok");
        await refreshActiveTab();
      } catch (err) {
        toast(err.message, "err");
      }
    });
  });

  container.querySelectorAll("[data-oc-settle]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        const res = await api.executeSettlement(btn.dataset.ocSettle, { faultMode: "NONE" });
        if (res.passed) {
          toast(`交割单 ${res.settlement_id} 核验通过并完成原子交割！`, "ok");
        } else {
          toast(`交割单 ${res.settlement_id} 核验失败：${res.failure_reason}`, "warn");
        }
        await refreshActiveTab();
      } catch (err) {
        toast(err.message, "err");
      }
    });
  });

  container.querySelectorAll("[data-go-sim]").forEach((btn) => {
    btn.addEventListener("click", () => switchTab("simulator"));
  });
}

// ---------------------------------------------------------------------------
// View 4: Assets & Ledger (资产与流水)
// ---------------------------------------------------------------------------
async function loadLedgerView() {
  const lg = appState.ledger;
  lg.data = await api.getLedger({ scope: lg.scope, entryType: lg.entryType });
  renderLedgerView();
}

function renderLedgerView() {
  const lg = appState.ledger;
  const d = lg.data;
  const container = document.getElementById("view-ledger");
  if (!d) return;

  const c = d.conservation;
  const w = d.wallet_summary;

  const ledgerRows = d.ledger
    .map((e) => {
      const isCash = e.entry_type === "CASH";
      const fmtVal = (v) => (isCash ? fmtSignedFen(v) : `${v > 0 ? "+" : ""}${v} ${e.unit_label}`);
      const fmtBal = (v) => (isCash ? fmtFen(v) : `${v} ${e.unit_label}`);
      return `
        <tr>
          <td class="mono text-muted">#${e.entry_id}</td>
          <td class="mono">${esc(e.sim_time_display.slice(5))}</td>
          <td><span class="badge ${isCash ? "badge-pos" : "badge-weekly"}">${isCash ? "资金" : "额度"}</span> <span class="mono">${esc(e.action)}</span></td>
          <td>${esc(e.user_name)}</td>
          <td class="num-col mono ${e.delta_available > 0 ? "text-pos" : e.delta_available < 0 ? "text-neg" : "text-muted"}">${e.delta_available ? fmtVal(e.delta_available) : "-"}</td>
          <td class="num-col mono ${e.delta_frozen ? "text-warn" : "text-muted"}">${e.delta_frozen ? fmtVal(e.delta_frozen) : "-"}</td>
          <td class="num-col mono">${fmtBal(e.balance_available_after)} / ${fmtBal(e.balance_frozen_after)}</td>
          <td class="text-sec">${esc(e.note)}</td>
        </tr>
      `;
    })
    .join("");

  const lotAuditRows = d.lot_audit
    .map((l) => {
      const sum =
        l.seller_available_units +
        l.frozen_units +
        l.buyer_available_units +
        l.consumed_units +
        l.expired_units;
      const ok = sum === l.initial_units;
      return `
        <tr>
          <td class="mono">${esc(l.lot_id)}</td>
          <td>${esc(l.plan_name)}</td>
          <td class="num-col mono">${l.initial_units}</td>
          <td class="num-col mono">${l.seller_available_units}</td>
          <td class="num-col mono text-warn">${l.frozen_units}</td>
          <td class="num-col mono text-pos">${l.buyer_available_units}</td>
          <td class="num-col mono">${l.consumed_units}</td>
          <td class="num-col mono text-muted">${l.expired_units}</td>
          <td class="num-col"><span class="badge ${ok ? "badge-pos" : "badge-neg"}">${ok ? "守恒 PASS" : "异常"}</span></td>
        </tr>
      `;
    })
    .join("");

  const settlementRows = (d.settlements || [])
    .map(
      (s) => `
      <tr>
        <td class="mono"><strong>${esc(s.settlement_id)}</strong><div class="text-muted" style="font-size:10px">${esc(s.trade_id)}</div></td>
        <td>
          <div><strong>${esc(s.plan_name)}</strong> (${esc(s.expected_quantity_display)})</div>
          <div class="text-muted" style="font-size:11px">${esc(s.seller_name)} → ${esc(s.buyer_name)}</div>
          ${renderChecks(s.verification_checks)}
        </td>
        <td class="num-col mono">¥${esc(s.price_cny)}</td>
        <td class="mono text-sec">D: ${esc(s.delivery_deadline_display.slice(5, 16))}<br/>执行: ${esc(s.executed_display)}</td>
        <td>
          ${fmtStatusBadge(s.status)}
          ${s.failure_reason ? `<div class="text-neg" style="font-size:11px;margin-top:2px">${esc(s.failure_reason)}</div>` : ""}
        </td>
      </tr>
    `
    )
    .join("");

  const eventRows = d.events
    .slice(0, 25)
    .map(
      (ev) => `
      <tr>
        <td class="mono text-muted">#${ev.event_id}</td>
        <td class="mono">${esc(ev.sim_time_display.slice(5))}</td>
        <td class="mono text-accent">${esc(ev.event_type)}</td>
        <td>${esc(ev.summary)}</td>
      </tr>
    `
    )
    .join("");

  container.innerHTML = `
    <div class="alert ${c.ok ? "alert-ok" : "alert-err"}" style="display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px">
      <div>
        <strong>全市场守恒核验 ${c.ok ? "PASS" : "FAILED"}：</strong>
        初始总资金 <span class="mono">¥${esc(c.initial_total_cash_cny)}</span> =
        全部可用 <span class="mono">¥${esc(c.total_available_cash_cny)}</span> +
        全部冻结 <span class="mono">¥${esc(c.total_frozen_cash_cny)}</span>
        ｜ 已核验 <span class="mono">${c.lots_checked}</span> 个批次额度守恒（全部非负）
      </div>
      <div class="mono">${c.violations.length ? esc(c.violations.join("; ")) : "0 异常"}</div>
    </div>

    ${
      w
        ? `
        <div class="kpi-grid" style="margin-bottom:12px">
          <div class="kpi-box"><div class="kpi-label">可用资金（初始 ¥${esc(w.initial_cny)}）</div><div class="kpi-value mono text-pos">¥${esc(w.available_cny)}</div></div>
          <div class="kpi-box"><div class="kpi-label">冻结资金</div><div class="kpi-value mono text-warn">¥${esc(w.frozen_cny)}</div></div>
          <div class="kpi-box"><div class="kpi-label">累计交割卖出收入</div><div class="kpi-value mono text-accent">+¥${esc(w.income_cny)}</div></div>
          <div class="kpi-box"><div class="kpi-label">累计交割买入支出</div><div class="kpi-value mono text-neg">-¥${esc(w.expense_cny)}</div></div>
        </div>
      `
        : ""
    }

    <div class="panel">
      <div class="panel-header">
        <div class="panel-title">账本流水（LedgerEntry）</div>
        <div class="toolbar">
          <div class="pill-group">
            <button class="pill-btn ${lg.scope === "user" ? "active" : ""}" data-lg-scope="user">当前用户</button>
            <button class="pill-btn ${lg.scope === "all" ? "active" : ""}" data-lg-scope="all">全市场</button>
          </div>
          <div class="pill-group">
            <button class="pill-btn ${lg.entryType === "" ? "active" : ""}" data-lg-type="">全部</button>
            <button class="pill-btn ${lg.entryType === "CASH" ? "active" : ""}" data-lg-type="CASH">资金流水</button>
            <button class="pill-btn ${lg.entryType === "QUOTA" ? "active" : ""}" data-lg-type="QUOTA">额度流水</button>
          </div>
          <button id="lg-refresh" class="btn btn-sm">刷新</button>
        </div>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>ID</th>
              <th>模拟时间</th>
              <th>类型 / 动作</th>
              <th>账户</th>
              <th class="num-col">可用变动</th>
              <th class="num-col">冻结变动</th>
              <th class="num-col">变动后(可用/冻结)</th>
              <th>摘要</th>
            </tr>
          </thead>
          <tbody>${ledgerRows || `<tr><td colspan="8" class="empty-state">暂无账本流水</td></tr>`}</tbody>
        </table>
      </div>
    </div>

    <div class="panel">
      <div class="panel-header"><div class="panel-title">历史交割记录（Settlement · 7 项交割核验审计）</div></div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>交割 / 成交单</th>
              <th>标的、买卖双方与核验明细</th>
              <th class="num-col">成交金额</th>
              <th>截止 / 执行时间</th>
              <th>状态与原因</th>
            </tr>
          </thead>
          <tbody>${settlementRows || `<tr><td colspan="5" class="empty-state">暂无交割记录</td></tr>`}</tbody>
        </table>
      </div>
    </div>

    <div class="panel">
      <div class="panel-header"><div class="panel-title">批次额度守恒核验明细（初始 = 卖方可用 + 冻结 + 买方可用 + 已消耗 + 已失效）</div></div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>批次</th>
              <th>套餐</th>
              <th class="num-col">初始额度</th>
              <th class="num-col">卖方可用</th>
              <th class="num-col">冻结</th>
              <th class="num-col">买方可用</th>
              <th class="num-col">已消耗</th>
              <th class="num-col">已失效</th>
              <th class="num-col">守恒状态</th>
            </tr>
          </thead>
          <tbody>${lotAuditRows}</tbody>
        </table>
      </div>
    </div>

    <div class="panel">
      <div class="panel-header"><div class="panel-title">市场事件审计日志（MarketEvent）</div></div>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>ID</th><th>模拟时间</th><th>事件类型</th><th>说明</th></tr></thead>
          <tbody>${eventRows || `<tr><td colspan="4" class="empty-state">暂无事件</td></tr>`}</tbody>
        </table>
      </div>
    </div>
  `;

  container.querySelectorAll("[data-lg-scope]").forEach((btn) => {
    btn.addEventListener("click", () => {
      appState.ledger.scope = btn.dataset.lgScope;
      loadLedgerView();
    });
  });
  container.querySelectorAll("[data-lg-type]").forEach((btn) => {
    btn.addEventListener("click", () => {
      appState.ledger.entryType = btn.dataset.lgType;
      loadLedgerView();
    });
  });
  document.getElementById("lg-refresh").addEventListener("click", () => loadLedgerView());
}

// ---------------------------------------------------------------------------
// View 5: Simulator Console (模拟控制台)
// ---------------------------------------------------------------------------
async function loadSimulatorView() {
  const oc = await api.getOrdersCenter({ scope: "all" });
  renderSimulatorView(oc.all_pending_settlements || []);
}

function renderSimulatorView(pendingSettlements) {
  const sys = appState.system;
  if (!sys) return;
  const container = document.getElementById("view-simulator");

  const userCardsHtml = sys.users
    .map(
      (u) => `
      <button class="user-card ${u.user_id === appState.activeUserId ? "active" : ""}" data-sim-user="${esc(u.user_id)}">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
          <strong>${esc(u.display_name)}</strong>
          <span class="badge ${u.role === "BUYER" ? "badge-pos" : "badge-weekly"}">${fmtRole(u.role)}</span>
        </div>
        <div class="mono" style="margin-top:6px;font-size:12px">
          可用 <span class="text-pos">¥${esc(u.available_cny)}</span> · 冻结 <span class="text-warn">¥${esc(u.frozen_cny)}</span>
        </div>
        <div class="text-muted" style="font-size:11px;margin-top:4px">${esc(u.bio)}</div>
      </button>
    `
    )
    .join("");

  const pendingHtml = pendingSettlements.length
    ? pendingSettlements
        .map((s) => {
          const isWeekly = s.contract_type === "WEEKLY";
          const defaultShortage = isWeekly ? 28 : Math.max(0, s.quantity_units - 500);
          return `
            <div class="kpi-box" style="margin-bottom:8px">
              <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px">
                <div>
                  <strong class="mono">${esc(s.settlement_id)}</strong>
                  <span>${esc(s.plan_name)} (${esc(s.quantity_display)} · ¥${esc(s.price_cny)})</span>
                </div>
                <span class="badge badge-warn">最迟交割 D: ${esc(s.delivery_deadline_display.slice(5))}</span>
              </div>
              <div class="text-sec" style="font-size:11px;margin:4px 0 8px">
                卖方 ${esc(s.seller_name)} → 买方 ${esc(s.buyer_name)} ｜ 预期周期 <span class="mono">${esc(s.expected_cycle_id)}</span> ｜ 规则 <span class="mono">${esc(s.expected_rule_version)}</span>
              </div>
              <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
                <button class="btn btn-buy btn-sm" data-sim-settle="${esc(s.settlement_id)}" data-fault="NONE">正常交割</button>
                <div style="display:inline-flex;align-items:center;gap:4px">
                  <input class="ctrl mono" style="width:68px;padding:3px 6px" type="number" step="${isWeekly ? "1" : "100"}" min="0"
                         data-shortage-input="${esc(s.settlement_id)}" data-ctype="${s.contract_type}" value="${defaultShortage}" />
                  <button class="btn btn-danger btn-sm" data-sim-settle="${esc(s.settlement_id)}" data-fault="SHORTAGE">
                    模拟余额短缺 (${isWeekly ? "pp" : "点"})
                  </button>
                </div>
                <button class="btn btn-warn btn-sm" data-sim-settle="${esc(s.settlement_id)}" data-fault="WRONG_CYCLE">模拟错误周期</button>
                <button class="btn btn-warn btn-sm" data-sim-settle="${esc(s.settlement_id)}" data-fault="RULE_CHANGE">模拟规则变更</button>
              </div>
            </div>
          `;
        })
        .join("")
    : `<div class="empty-state">当前没有待交割订单。请先在「交易市场」以买家身份认购一笔卖单（如 ORD-A 或 ORD-E）。</div>`;

  container.innerHTML = `
    <div class="sim-grid">
      <div>
        <div class="panel">
          <div class="panel-header">
            <div class="panel-title">切换模拟用户视角</div>
            <span class="badge badge-muted">实时权限隔离</span>
          </div>
          <div class="panel-body">
            <div class="user-cards">${userCardsHtml}</div>
          </div>
        </div>

        <div class="panel">
          <div class="panel-header">
            <div class="panel-title">虚拟市场时钟控制（自动触发超时取消与到期失效）</div>
            <span class="mono text-accent" style="font-weight:700">${esc(sys.clock.display)} CST</span>
          </div>
          <div class="panel-body">
            <div class="clock-btns">
              <button class="btn btn-sm" data-clock-delta="1">+1 分钟</button>
              <button class="btn btn-sm" data-clock-delta="5">+5 分钟</button>
              <button class="btn btn-primary btn-sm" data-clock-delta="10">+10 分钟</button>
              <button class="btn btn-warn btn-sm" data-clock-delta="11">+11 分钟</button>
              <button class="btn btn-sm" data-clock-delta="60">+1 小时</button>
              <button class="btn btn-sm" data-clock-target="2026-12-31T18:00:00+08:00">跳至 18:00 (场景A)</button>
              <button class="btn btn-warn btn-sm" data-clock-target="2026-12-31T18:01:00+08:00">跳至 18:01 (场景D超时)</button>
              <button class="btn btn-sm" data-clock-target="2026-12-31T22:00:00+08:00">跳至 22:00 (Pro到期)</button>
              <button class="btn btn-sm" data-clock-target="2027-01-01T00:00:00+08:00">跳至 次日00:00 (API到期)</button>
            </div>
            <div class="form-row" style="margin-top:10px;margin-bottom:0">
              <input id="sim-custom-min" class="ctrl mono" type="number" min="1" value="15" style="width:90px" />
              <button id="sim-custom-min-btn" class="btn btn-sm">推进指定分钟</button>
              <div style="flex:1"></div>
              <button id="sim-reset-btn" class="btn btn-danger">重置模拟市场（回到 17:50）</button>
            </div>
          </div>
        </div>
      </div>

      <div>
        <div class="panel">
          <div class="panel-header">
            <div class="panel-title">待交割订单核验与故障演练台</div>
            <span class="badge badge-warn mono">${pendingSettlements.length} 笔待交割</span>
          </div>
          <div class="panel-body">${pendingHtml}</div>
        </div>

        <div class="panel">
          <div class="panel-header"><div class="panel-title">课堂演示场景 A–E 快速核对基准</div></div>
          <div class="table-wrap">
            <table class="data-table">
              <thead><tr><th>场景</th><th>标的与操作</th><th>关键核对结果</th></tr></thead>
              <tbody>
                <tr>
                  <td><strong>场景 A</strong></td>
                  <td>苏沐晨(40元)买 <span class="mono">ORD-A</span> (30pp, 22:00, 15元, H=4h) → 推进至 18:00 正常交割 → 用 12pp → 推进至 22:00</td>
                  <td class="mono">估值 17.75 / 保守 14.00 / 净益 +2.75；余额 25 元，卖方 +15 元；18pp 失效</td>
                </tr>
                <tr>
                  <td><strong>场景 B</strong></td>
                  <td>在交易市场点击 <span class="mono">ORD-B</span> (30pp, 20:00 到期，交割后仅剩 2h)</td>
                  <td class="mono">预期估值 = 9.00 元</td>
                </tr>
                <tr>
                  <td><strong>场景 C</strong></td>
                  <td>重置后买 <span class="mono">ORD-A</span> → 本页点击「模拟余额短缺 (28 pp)」</td>
                  <td class="mono">交易取消解冻，买方余额恢复 40.00 元</td>
                </tr>
                <tr>
                  <td><strong>场景 D</strong></td>
                  <td>重置后买 <span class="mono">ORD-A</span> (D=18:00) → 推进至 18:01</td>
                  <td class="mono">自动超时取消并解冻，买方恢复 40.00 元</td>
                </tr>
                <tr>
                  <td><strong>场景 E</strong></td>
                  <td>顾清河买 <span class="mono">ORD-E</span> (6000点 FIXED, 9元) → 交割 → 用 4200点 → 推进至 00:00</td>
                  <td class="mono">1800 点失效，卖方仍保留 9.00 元收入</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  `;

  container.querySelectorAll("[data-sim-user]").forEach((btn) => {
    btn.addEventListener("click", () => {
      appState.activeUserId = btn.dataset.simUser;
      localStorage.setItem("tokenx_c2c_user", appState.activeUserId);
      toast(`已切换当前模拟用户为 ${btn.dataset.simUser}`, "ok");
      refreshActiveTab();
    });
  });

  container.querySelectorAll("[data-clock-delta]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        const mins = Number(btn.dataset.clockDelta);
        const res = await api.advanceClock({ deltaMinutes: mins });
        const tr = res.triggered;
        toast(
          `时钟推进至 ${res.current_display}（超时 ${tr.timed_out_settlements.length} / 过期单 ${tr.expired_orders.length} / 到期批次 ${tr.expired_lots.length}）`,
          tr.timed_out_settlements.length ? "warn" : "ok"
        );
        await refreshActiveTab();
      } catch (err) {
        toast(err.message, "err");
      }
    });
  });

  container.querySelectorAll("[data-clock-target]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        const res = await api.advanceClock({ targetTime: btn.dataset.clockTarget });
        const tr = res.triggered;
        toast(
          `时钟已推进至 ${res.current_display}（超时 ${tr.timed_out_settlements.length} / 过期单 ${tr.expired_orders.length} / 到期批次 ${tr.expired_lots.length}）`,
          tr.timed_out_settlements.length ? "warn" : "ok"
        );
        await refreshActiveTab();
      } catch (err) {
        toast(err.message, "err");
      }
    });
  });

  document.getElementById("sim-custom-min-btn").addEventListener("click", async () => {
    try {
      const mins = Number(document.getElementById("sim-custom-min").value);
      const res = await api.advanceClock({ deltaMinutes: mins });
      toast(`时钟已推进至 ${res.current_display}`, "ok");
      await refreshActiveTab();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  document.getElementById("sim-reset-btn").addEventListener("click", async () => {
    try {
      const res = await api.resetMarket();
      toast(`模拟市场已重置至 ${res.current_display}（第 ${res.reset_count} 次重置）`, "ok");
      await refreshActiveTab();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  container.querySelectorAll("[data-sim-settle]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        const stId = btn.dataset.simSettle;
        const fault = btn.dataset.fault;
        let actualDeliverableUnits = null;
        if (fault === "SHORTAGE") {
          const inp = container.querySelector(`[data-shortage-input="${stId}"]`);
          const raw = Number(inp.value);
          actualDeliverableUnits = inp.dataset.ctype === "WEEKLY" ? Math.round(raw * 100) : Math.round(raw);
        }
        const res = await api.executeSettlement(stId, {
          faultMode: fault,
          actualDeliverableUnits,
        });
        if (res.passed) {
          toast(`交割单 ${stId} 核验通过！原子交割完成。`, "ok");
        } else {
          toast(`交割单 ${stId} 核验未通过（${res.failure_code}）：${res.failure_reason}`, "warn");
        }
        await refreshActiveTab();
      } catch (err) {
        toast(err.message, "err");
      }
    });
  });
}

// ---------------------------------------------------------------------------
// Global Wiring & Bootstrap
// ---------------------------------------------------------------------------
function init() {
  document.querySelectorAll("#main-nav .nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  document.getElementById("topbar-user-select").addEventListener("change", (e) => {
    appState.activeUserId = e.target.value;
    localStorage.setItem("tokenx_c2c_user", appState.activeUserId);
    toast(`当前模拟用户已切换`, "ok");
    refreshActiveTab();
  });

  document.getElementById("topbar-conservation").addEventListener("click", () => switchTab("ledger"));
  document.getElementById("modal-close").addEventListener("click", closeModal);
  document.getElementById("modal-backdrop").addEventListener("click", (e) => {
    if (e.target.id === "modal-backdrop") closeModal();
  });

  refreshActiveTab();
}

init();
