/* TokenX v0.5 Browser Workbench — Authoritative Engine Precomputed Replay + Local Calculator + Research Panel */
(function () {
  "use strict";

  const fenToYuan = (fen) => (Number(fen || 0) / 100).toFixed(2);
  const fmtSignedFen = (fen) => {
    const n = Number(fen || 0);
    return (n > 0 ? "+" : "") + n.toLocaleString("zh-CN", { maximumFractionDigits: 2 });
  };
  const fmtInt = (n) => Number(n || 0).toLocaleString("zh-CN");
  const esc = (s) =>
    String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  let BUNDLE = null;

  // Panel 1 state
  const wb = {
    mode: "weekly_taker",
    timeCode: "175000",
    tier2_4h: 17,
    askA: 15,
    askB: 11,
    fixedBid: 9,
    passiveLot: "2200",
    passiveAsk: 15,
    guess: null,
    stage: "preview", // preview | submitted | at_D | settled | consumed | shortage | timeout | canceled
    submitClicks: 0,
    settleClicks: 0,
    cancelClicks: 0,
    outOfRangeMsg: "",
    branchSeq: 1,
    branchHistory: [],
    prevCaseId: null,
  };

  // Panel 3 state
  const resState = {
    subtab: "personal", // personal | d3 | business
    showPersonalTable: false,
    showD3Table: false,
    showBizTable: false,
    feeBps: 100,
    cOk: 10,
    cFail: 15,
    shockScope: "FIVE_SHOCK_EQ",
  };

  function getActiveCaseId() {
    if (wb.mode === "weekly_taker") {
      return `WT_${wb.timeCode}_T${wb.tier2_4h}_A${wb.askA}_B${wb.askB}`;
    }
    if (wb.mode === "fixed_taker") {
      return `FT_175000_B${wb.fixedBid}`;
    }
    return `BP_175000_${wb.passiveLot}_A${wb.passiveAsk}`;
  }

  function getActiveCase() {
    return BUNDLE.exchange_grid.cases[getActiveCaseId()];
  }

  function recordBranchIfPostLock(reason) {
    if (wb.stage !== "preview") {
      const oldCase = getActiveCase();
      wb.branchHistory.unshift({
        branchNo: wb.branchSeq,
        caseId: oldCase.case_id,
        stage: wb.stage,
        clock: oldCase.clock_display,
        summary: oldCase.submit.matched
          ? `${oldCase.submit.match.alias} @ ¥${fenToYuan(oldCase.submit.match.locked_price_fen)}`
          : "未成交挂单",
      });
      if (wb.branchHistory.length > 6) wb.branchHistory.pop();
      wb.branchSeq += 1;
      wb.stage = "preview";
      wb.submitClicks = 0;
      wb.settleClicks = 0;
      wb.cancelClicks = 0;
      wb.outOfRangeMsg = `已开启新分支 #${wb.branchSeq} 预览（${reason}），下方保留最近 6 次历史摘要；请再次点击「确认下单并冻结」以在新分支执行锁定。`;
    } else {
      wb.outOfRangeMsg = "";
    }
  }

  // ---------- Navigation & Hash Routing ----------
  function setMainTab(tab, updateHash) {
    const valid = ["workbench", "calculator", "research", "business", "d3"];
    const target = valid.includes(tab) ? tab : "workbench";
    const panel = ["business","d3"].includes(target) ? "research" : target;
    if (panel === "research") {
      resState.subtab = target === "research" ? "personal" : target;
      renderResearch();
    }
    if (updateHash) window.scrollTo(0,0);
    document.querySelectorAll(".nav-btn[data-tab]").forEach((btn) => {
      const on = btn.dataset.tab === (target === "d3" ? "research" : target);
      btn.classList.toggle("active", on);
      btn.setAttribute("aria-selected", on ? "true" : "false");
    });
    document.querySelectorAll(".section-panel").forEach((el) => {
      el.classList.toggle("active", el.id === `panel-${panel}`);
    });
    if (updateHash && window.location.hash !== `#${target}`) {
      history.replaceState(null, "", `#${target}`);
    }
  }

  // ---------- Panel 1: Exchange Workbench ----------
  function exchangeGuide(c, buyer) {
    const defaultPair = c.case_id === "WT_175000_T17_A15_B11" || c.case_id === "WT_175001_T17_A15_B11";
    const early = wb.timeCode === "175000";
    const preview = wb.stage === "preview";
    const submitted = wb.stage === "submitted";
    const late = wb.stage === "at_D";
    const locked = c.submit.matched;
    const money = value => "¥" + fenToYuan(value);
    const order = locked ? c.submit.match.alias + " · " + money(c.submit.match.locked_price_fen) : "留簿等待";
    let title, note, action, target, progress;
    if (defaultPair && early && preview) {
      [title,note,action,target,progress] = ["同一张买单，晚 1 秒会怎样？","买入 30 个百分点的周额度。A 卖 15 元，22 点到期。B 只卖 11 元，20 点到期。哪一包会先成交？","在 17:50:00 下单","#btn-submit-order",1];
    } else if (defaultPair && early && submitted) {
      [title,note,action,target,progress] = ["先锁定了更贵的 A","A 刚好能保证 4 小时，买方愿付 17 元，限价余量 2 元。B 只有 1 元余量。把买单推迟一秒，试试同样的报价。","晚 1 秒重新预览","#btn-late-1s",2];
    } else if (defaultPair && preview) {
      [title,note,action,target,progress] = ["少了 1 秒，A 就跌出 4 小时档","A 只剩 3 小时 59 分 59 秒，买方限价从 17 元降至 12 元，低于卖价。B 仍能保证 2 小时。这是独立的新订单预览。","确认新订单","#btn-submit-order",3];
    } else if (preview) {
      [title,note,action,target,progress] = ["自选订单 · 预撮合","下方可调整报价和有效期。确认后查看钱包、锁定价格及可用额度变化。","确认当前订单","#btn-submit-order",1];
    } else if (submitted && !locked) {
      [title,note,action,target,progress] = ["尚无合适对手，订单留在簿上","撤单后检查本次挂单冻结的资金或额度是否已释放。","撤单并解冻","[data-stage=canceled]",4];
    } else if (submitted) {
      [title,note,action,target,progress] = [defaultPair ? "改选 B，锁定 11 元" : "已锁定，等待卖家交割","资金暂时冻结，卖方尚未收款。到最迟交割时刻 D，检查买方的钱包。","推进到交割截止时刻","[data-stage=at_D]",4];
    } else if (late) {
      [title,note,action,target,progress] = ["刚好到 D，卖家仍可交割","交割截止时刻本身有效。再过 1 秒，系统会取消订单，买方能拿回全部冻结款吗？","再过 1 秒，查看退款","[data-stage=timeout]",5];
    } else {
      title = {timeout:"已超时，冻结款全额退回",shortage:"额度短缺，买方已获退款",settled:"交割成功，额度归买方",consumed:"到期后，闲置额度失效",canceled:"订单已撤回"}[wb.stage];
      note = wb.stage === "settled" ? "现在可以使用额度。原到期时刻保持不变，使用不完的风险由买方承担。" :
        "可在下方对比同一订单的其他结局。下一步，试算新买的额度能否帮你按时完成任务。";
      action = wb.stage === "settled" ? "使用额度并推进到期" : "进入到期试算";
      target = wb.stage === "settled" ? "[data-stage=consumed]" : "calculator";
      progress = 6;
    }
    const wallet = buyer.open_bid_frozen_fen + buyer.pending_settlement_frozen_fen;
    const label = preview ? "预撮合" : (submitted || late) ? "当前订单" : "原订单";
    const guide = defaultPair ? `课堂演示　${progress} / 6` : "自由探索";
    return `<section class="exchange-guide" aria-live="polite">
      <div class="story">
        <div class="overline"><span class="glow"></span> ${guide} <span class="mini-time mono">${esc(c.clock_display.slice(-8))} 下单</span></div>
        <h1>${title}</h1><p>${note}</p>
        <div class="btn-group"><button id="guide-next" data-next="${target}">${action}　→</button>
          ${late ? '<button class="ghost" data-next="[data-stage=settled]">改为正常交割</button>' : ""}
          ${!preview || !early || !defaultPair ? '<button class="ghost" data-next="#btn-reset-wb">重置本场</button>' : ""}
        </div>
      </div>
      <div class="ticket">
        <div class="ticket-header"><span>${label}</span><b>${defaultPair && early && preview && !wb.guess ? "等待你的选择" : esc(order)}</b></div>
        <div class="ticket-stats"><div><span>买方可用</span><b>${money(buyer.available_fen)}</b></div>
          <div><span>买方冻结</span><b>${money(wallet)}</b></div></div>
        <div class="balance-bar"><span style="width:${100 * buyer.available_fen / (buyer.initial_fen || 1)}%"></span><i style="width:${100 * wallet / (buyer.initial_fen || 1)}%"></i></div>
        <small>${preview?"确认前不新增冻结":wb.stage==="timeout"?"交割失败 · 冻结已解除":wb.stage==="consumed"?"使用结束 · 余量失效":late?"交割截止 · 仍在等待":"按当前账本快照展示"}</small>
      </div>
    </section>`;
  }

  function renderWorkbench() {
    const c = getActiveCase();
    const isWeekly = wb.mode === "weekly_taker";
    const isFixed = wb.mode === "fixed_taker";
    const isPassive = wb.mode === "buyer_first_passive";
    const heroDefault = BUNDLE.exchange_grid.cases["WT_175000_T17_A15_B11"];
    const compareBaseline =
      isWeekly && wb.timeCode === "175001" && wb.tier2_4h === 17 && wb.askA === 15 && wb.askB === 11
        ? heroDefault
        : null;

    // Determine current wallets & lot snapshot according to wb.stage
    let curWallets = c.initial_wallets;
    let curLot = null;
    let stageLabel = "预撮合预览（尚未冻结资金）";
    let stageTone = "badge-blue";
    let stageNote = "";

    if (wb.stage === "submitted") {
      curWallets = c.submit.wallets;
      curLot = c.submit.lot || null;
      if (c.submit.matched) {
        const m = c.submit.match;
        stageLabel = `已锁定：${m.alias} @ ¥${fenToYuan(m.locked_price_fen)}（待交割）`;
        stageTone = "badge-teal";
        stageNote = isPassive
          ? `卖方主动挂牌后按在簿有效买价 ¥${fenToYuan(m.locked_price_fen)} 锁定，买方立即退回多余预留 ¥${fenToYuan(m.refunded_reserve_fen)}。`
          : `系统只按最高档预留一次 ¥${fenToYuan(c.submit.reserved_max_fen)}，按在簿卖价 ¥${fenToYuan(m.locked_price_fen)} 锁定并立即退回 ¥${fenToYuan(m.refunded_reserve_fen)}。`;
      } else {
        stageLabel = "未成交：已作为在簿挂单留存";
        stageTone = "badge-amber";
        stageNote = isPassive
          ? "当前在簿买价均低于卖方要价，卖单留簿等待新买家或可随时撤单。"
          : `当前无满足限价与剩余时长的卖单，买单留簿并形成挂单冻结 ¥${fenToYuan(c.submit.reserved_max_fen)}，可随时撤单全额解冻。`;
      }
      if (wb.submitClicks > 1) {
        stageNote += ` 【幂等保护生效】你连续点击了 ${wb.submitClicks} 次下单（幂等键 ${c.submit.idempotency_verified.key}），引擎返回同一结果，未重复扣款或重复冻结。`;
      }
    } else if (wb.stage === "at_D") {
      const b = c.branches.at_D_still_pending;
      curWallets = b.wallets;
      curLot = b.lot;
      stageLabel = `时钟 = 最迟交割时刻 D（${b.clock_display}）：仍处于待交割`;
      stageTone = "badge-amber";
      stageNote = "核验边界：到达精确 D 时刻时交易尚未超时（状态仍为 PENDING），卖方仍可完成正常交割；再晚 1 秒（D+1 秒）才会触发自动超时退款。";
    } else if (wb.stage === "settled") {
      const b = c.branches.settle_normal;
      curWallets = b.wallets;
      curLot = b.lot;
      stageLabel = "交割成功：资金已划转至卖家，额度归买方独占";
      stageTone = "badge-teal";
      stageNote = "7 项交割条件核验通过，买方待交割冻结清零，卖家实收成交价；此后额度使用与到期未用失效风险由买方自行承担。";
      if (wb.settleClicks > 1) {
        stageNote += ` 【幂等保护生效】重复点击交割 ${wb.settleClicks} 次，资金仅结算一次。`;
      }
    } else if (wb.stage === "consumed") {
      const b = c.branches.consume_and_expire;
      curWallets = b.wallets;
      curLot = b.lot;
      const unitStr = isFixed ? "点" : "bp";
      stageLabel = `使用并到期：已用 ${fmtInt(b.consumed_units)} ${unitStr}，未用 ${fmtInt(b.expired_units)} ${unitStr} 到期失效`;
      stageTone = "badge-muted";
      stageNote = `时钟推进至原到期时间之后（${b.clock_display}），未用部分自动归零失效；卖家已收款项不受影响，全账本守恒 PASS。`;
    } else if (wb.stage === "shortage") {
      const b = c.branches.shortage_refund;
      curWallets = b.wallets;
      curLot = b.lot;
      stageLabel = `交割失败（余额短缺）：交易取消，资金全额退回`;
      stageTone = "badge-warn";
      stageNote = `交割核验发现实际可交割额度不足（${b.failure_code}：${b.failure_reason}），系统原子取消交易、全额退还买方待交割冻结资金，并解冻卖方批次。`;
    } else if (wb.stage === "timeout") {
      const b = c.branches.timeout_at_D_plus_1;
      curWallets = b.wallets;
      curLot = b.lot;
      stageLabel = `交割超时（D+1 秒，${b.clock_display}）：自动取消并全额退款`;
      stageTone = "badge-warn";
      stageNote = `时钟越过最迟交割时刻 1 秒（D+1s），系统自动触发 ${b.failure_code}，买方冻结资金 100% 退回可用余额。`;
    } else if (wb.stage === "canceled") {
      const b = c.branches.cancel_resting;
      curWallets = b.wallets;
      curLot = b.lot || curLot;
      stageLabel = "挂单已撤回：预留冻结资金全额释放";
      stageTone = "badge-muted";
      stageNote = "在簿挂单已撤销，挂单冻结清零，账户余额恢复至初始状态。";
      if (wb.cancelClicks > 1) {
        stageNote += ` 【幂等保护生效】重复点击撤单 ${wb.cancelClicks} 次，无重复解冻。`;
      }
    }

    // Guess feedback
    let guessHtml = "";
    if (wb.stage === "preview" && isWeekly && wb.timeCode === "175000" && wb.tier2_4h === 17 && wb.askA === 15 && wb.askB === 11) {
      let fb = "";
      if (wb.guess === "ORD-B") {
        fb = `<span class="badge badge-warn">猜错啦</span> 虽然 ORD-B 只要 ¥11（更便宜），但 20:00 到期只能保证 2 小时（买方最多出 ¥12，限价余量 ¥1）；而 ORD-A 保证满 4 小时（命中 4h 档 ¥17，卖价 ¥15，限价余量 ¥2 更大），所以先选 ORD-A！点右边「晚 1 秒」看看下一秒会发生什么。`;
      } else if (wb.guess === "ORD-A") {
        fb = `<span class="badge badge-teal">猜对了！</span> 17:50:00 下单时 ORD-A 刚好保证 14,400 秒（满 4 小时），命中 4h 档 ¥17，相对卖价 ¥15 的限价余量 ¥2 > ORD-B 的 ¥1，且早于同价的 ORD-A2 挂出。现在点「晚 1 秒」看结果反转！`;
      } else if (wb.guess === "NONE") {
        fb = `<span class="badge badge-amber">其实会成交</span> 17:50:00 时两包都满足条件，其中 ORD-A 限价余量更大（¥2 vs ¥1），按 ¥15 锁定。点「晚 1 秒」再看 17:50:01 的变化。`;
      }
      guessHtml = `
        <div class="guess-box" id="guess-box">
          <strong>先猜一猜</strong>　买家最低要求 2 小时，哪一包优先？
          <div class="btn-group">
            <button type="button" class="pill-btn ${wb.guess === "ORD-B" ? "active" : ""}" data-guess="ORD-B">猜 ORD-B（更便宜 ¥11）</button>
            <button type="button" class="pill-btn ${wb.guess === "ORD-A" ? "active" : ""}" data-guess="ORD-A">猜 ORD-A（更久 ¥15）</button>
            <button type="button" class="pill-btn ${wb.guess === "NONE" ? "active" : ""}" data-guess="NONE">猜不会成交</button>
          </div>
          ${fb ? `<div style="width:100%;margin-top:4px;">${fb}</div>` : ""}
        </div>`;
    }

    // Mode-specific controls
    let controlsHtml = "";
    if (isWeekly) {
      const nextTime = wb.timeCode === "175000" ? "175001" : "175000";
      const heroBtnText =
        wb.timeCode === "175000"
          ? "晚 1 秒（17:50:00 → 17:50:01）"
          : "回到 17:50:00 对比";
      controlsHtml = `
        <div class="hero-bar">
          <div>
            <div style="font-weight:700;font-size:15px;">下单时刻：<span class="mono" id="wb-clock">${esc(c.clock_display)}</span>（北京时间 UTC+8）</div>
            <div style="font-size:12px;color:var(--text-sec);">
              买方苏沐晨初始余额 <strong>¥40.00</strong> · 3 档阶梯买单：2h/¥12 · <strong>4h/¥${wb.tier2_4h}</strong> · 8h/¥24（只预留一次最高档 ¥24.00）
            </div>
          </div>
          <div class="btn-group">
            <button type="button" class="btn btn-hero" id="btn-late-1s" data-jump-time="${nextTime}">${heroBtnText}</button>
            <button type="button" class="btn btn-primary" id="btn-submit-order">${wb.stage === "preview" ? "确认下单并冻结" : "再次点击下单（测幂等）"}</button>
            <button type="button" class="btn" id="btn-reset-wb">重置本场景</button>
          </div>
        </div>
        <div class="controls-grid">
          <div class="field">
            <label for="sel-time">下单时刻（精确支持 4 档）</label>
            <select id="sel-time">
              ${BUNDLE.exchange_grid.axes.weekly_taker.time_slots
                .map((t) => `<option value="${t.code}" ${wb.timeCode === t.code ? "selected" : ""}>2026-12-31 ${t.label}</option>`)
                .join("")}
            </select>
          </div>
          <div class="field">
            <label for="sel-tier4h">买单 4h 档最高限价</label>
            <select id="sel-tier4h">
              ${BUNDLE.exchange_grid.axes.weekly_taker.tier2_4h_yuan
                .map((v) => `<option value="${v}" ${wb.tier2_4h === v ? "selected" : ""}>¥${v}.00${v === 17 ? "（默认）" : ""}</option>`)
                .join("")}
            </select>
          </div>
          <div class="field">
            <label for="sel-aska">22:00 卖单 ORD-A / A2 要价</label>
            <select id="sel-aska">
              ${BUNDLE.exchange_grid.axes.weekly_taker.ord_a_ask_yuan
                .map((v) => `<option value="${v}" ${wb.askA === v ? "selected" : ""}>¥${v}.00${v === 15 ? "（默认）" : ""}</option>`)
                .join("")}
            </select>
          </div>
          <div class="field">
            <label for="sel-askb">20:00 卖单 ORD-B 要价</label>
            <select id="sel-askb">
              ${BUNDLE.exchange_grid.axes.weekly_taker.ord_b_ask_yuan
                .map((v) => `<option value="${v}" ${wb.askB === v ? "selected" : ""}>¥${v}.00${v === 11 ? "（默认）" : ""}</option>`)
                .join("")}
            </select>
          </div>
        </div>
        <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:8px;font-size:12px;">
          <span style="color:var(--text-sec);">快捷场景：</span>
          <button type="button" class="pill-btn" data-preset="hero_a">17:50:00 选 ORD-A</button>
          <button type="button" class="pill-btn" data-preset="hero_b">17:50:01 改选 ORD-B</button>
          <button type="button" class="pill-btn" data-preset="unmatched">18:00:01 未成交挂单</button>
          <button type="button" class="pill-btn" id="btn-test-oor">测试网格外输入提示</button>
        </div>`;
    } else if (isPassive) {
      controlsHtml = `
        <div class="hero-bar">
          <div>
            <div style="font-weight:700;font-size:15px;">买方先挂、卖方后挂：按在簿有效买价成交（示例 ¥17.00）</div>
            <div style="font-size:12px;color:var(--text-sec);">
              在簿买单：苏沐晨（2h/¥12 · 4h/¥17 · 8h/¥24，挂单冻结 ¥24.00）与顾清河（2h/¥16，挂单冻结 ¥16.00）
            </div>
          </div>
          <div class="btn-group">
            <button type="button" class="btn btn-primary" id="btn-submit-order">${wb.stage === "preview" ? "卖家挂牌撮合" : "再次点击挂牌（测幂等）"}</button>
            <button type="button" class="btn" id="btn-reset-wb">重置本场景</button>
          </div>
        </div>
        <div class="controls-grid">
          <div class="field">
            <label for="sel-passive-lot">卖家待售 30 pp 批次到期时间</label>
            <select id="sel-passive-lot">
              ${BUNDLE.exchange_grid.axes.buyer_first_passive.lots
                .map((l) => `<option value="${l.exp_code}" ${wb.passiveLot === l.exp_code ? "selected" : ""}>${esc(l.desc)}</option>`)
                .join("")}
            </select>
          </div>
          <div class="field">
            <label for="sel-passive-ask">卖家挂牌要价</label>
            <select id="sel-passive-ask">
              ${BUNDLE.exchange_grid.axes.buyer_first_passive.seller_ask_yuan
                .map((v) => `<option value="${v}" ${wb.passiveAsk === v ? "selected" : ""}>¥${v}.00${v === 15 ? "（默认，命中被动买价）" : "（高于买价，留簿）"}</option>`)
                .join("")}
            </select>
          </div>
        </div>`;
    } else {
      controlsHtml = `
        <div class="hero-bar">
          <div>
            <div style="font-weight:700;font-size:15px;">FIXED 明确点数包：模拟 API Plan A · 6,000 点（2027-01-01 00:00 到期）</div>
            <div style="font-size:12px;color:var(--text-sec);">
              卖盘对比：ORD-E（¥9.00，后挂但价格更优）vs ORD-E2（¥10.50，先挂） · 买方顾清河初始余额 ¥50.00
            </div>
          </div>
          <div class="btn-group">
            <button type="button" class="btn btn-primary" id="btn-submit-order">${wb.stage === "preview" ? "确认下单并冻结" : "再次点击下单（测幂等）"}</button>
            <button type="button" class="btn" id="btn-reset-wb">重置本场景</button>
          </div>
        </div>
        <div class="controls-grid">
          <div class="field">
            <label for="sel-fixed-bid">买方最高限价（保证至少 2 小时）</label>
            <select id="sel-fixed-bid">
              ${BUNDLE.exchange_grid.axes.fixed_taker.bid_yuan
                .map((v) => `<option value="${v}" ${wb.fixedBid === v ? "selected" : ""}>¥${v}.00${v === 9 ? "（默认，价格优先选 ORD-E）" : v === 8 ? "（低于卖价，未成交）" : "（仍按卖价 ¥9 锁定）"}</option>`)
                .join("")}
            </select>
          </div>
        </div>`;
    }

    // Candidate comparison table
    const cands = c.preview.candidates || [];
    const candRows = cands
      .map((cand) => {
        const isSel = c.preview.selected && ((isPassive && cand.buy_order_id === c.preview.selected.buy_order_id) || (!isPassive && cand.order_id === c.preview.selected.order_id));
        const baseCand = compareBaseline
          ? compareBaseline.preview.candidates.find((x) => x.alias === cand.alias)
          : null;
        const rChanged = baseCand && baseCand.effective_remaining_s !== cand.effective_remaining_s;
        const bidChanged = baseCand && baseCand.effective_bid_fen !== cand.effective_bid_fen;
        const tierLabel =
          cand.matched_tier_min_remaining_s > 0
            ? `${Math.round(cand.matched_tier_min_remaining_s / 3600)}h 档`
            : "无命中档";
        let reasonText = "";
        if (isSel) {
          reasonText = isPassive
            ? `✓ 胜出（按在簿买价 ¥${fenToYuan(cand.locked_price_fen)} 锁定）`
            : `✓ 选中（限价余量最大${cand.alias === "ORD-A" ? "，且早于同价 ORD-A2" : ""}）`;
        } else if (cand.eligible) {
          reasonText =
            cand.alias === "ORD-A2"
              ? `可成交，但同价同条件排队落后于 ORD-A（序号 #${cand.priority_seq}）`
              : `可成交，但排名第 ${cand.rank || "-"}（限价余量或价格落后）`;
        } else {
          reasonText = `✕ 淘汰：${cand.reject_reason || cand.reject_code}`;
        }
        return `
          <tr class="${isSel ? "row-selected" : cand.eligible ? "" : "row-rejected"}">
            <td><strong>${esc(cand.alias)}</strong><div style="font-size:11px;color:var(--text-muted);">${esc(isPassive ? cand.buyer_name : cand.seller_name)} · #${cand.priority_seq}</div></td>
            <td class="mono">${esc((cand.quota_expires_display || "").slice(5, 19))}</td>
            <td class="mono">${esc((cand.delivery_deadline_display || "").slice(11, 19))}</td>
            <td class="mono">${rChanged ? `<span class="diff-hi">${fmtInt(cand.effective_remaining_s)} 秒</span>` : `${fmtInt(cand.effective_remaining_s)} 秒`}<div style="font-size:11px;color:var(--text-muted);">${esc(cand.effective_remaining_display)}</div></td>
            <td>${tierLabel}</td>
            <td class="mono">${bidChanged ? `<span class="diff-hi">¥${fenToYuan(cand.effective_bid_fen)}</span>` : `¥${fenToYuan(cand.effective_bid_fen)}`}</td>
            <td class="mono">¥${fenToYuan(cand.ask_price_fen)}</td>
            <td class="mono">${cand.eligible ? `¥${fenToYuan(cand.limit_surplus_fen)}` : "-"}</td>
            <td>${esc(reasonText)}</td>
          </tr>`;
      })
      .join("");

    // Side-by-side 17:50:00 vs 17:50:01 delta callout when on 17:50:01
    let diffBanner = "";
    if (compareBaseline) {
      diffBanner = `
        <div class="alert alert-amber" id="late-1s-diff">
          <strong>为什么晚 1 秒就换了成交对象？</strong>
          17:50:00 时，ORD-A 最迟交割 <code>D = 18:00:00</code>，保证可用 <code>R = 14,400 秒</code>（刚好满 4h 档 ¥17），以 ¥15 锁定；
          <strong>仅晚 1 秒到 17:50:01</strong>，ORD-A 的 <code>D = 18:00:01</code>，保证可用降为 <strong><code>14,399 秒</code>（比 4 小时少 1 秒）</strong>，自动降档至 ¥12 &lt; ¥15 淘汰；
          而 ORD-B 的 <code>D = min(18:00:01, 20:00−2h) = 18:00:00</code> 仍保证 <code>7,200 秒</code>，于是系统改选 <strong>ORD-B（¥11）</strong>！
        </div>`;
    }

    // Wallet & quota strip
    const focusBuyer = isFixed
      ? "buyer_diana"
      : isPassive && c.submit.matched
        ? c.submit.match.buyer_user_id
        : "buyer_chen";
    const focusSeller = c.submit.matched
      ? c.submit.match.seller_user_id
      : isPassive
        ? c.params.seller_user_id
        : "seller_alice";
    const bw = curWallets[focusBuyer];
    const sw = curWallets[focusSeller];
    const unitLabel = isFixed ? "点" : "bp";
    const lotDesc = curLot
      ? `卖方可用 ${fmtInt(curLot.seller_available_units)} · 冻结 ${fmtInt(curLot.frozen_units)} · 买方可用 ${fmtInt(curLot.buyer_available_units)} · 已用 ${fmtInt(curLot.consumed_units)} · 过期 ${fmtInt(curLot.expired_units)} ${unitLabel}`
      : "尚未锁定具体额度批次（卖盘仍在原卖家名下）";

    // Lifecycle action buttons
    let lifecycleHtml = "";
    if (wb.stage !== "preview") {
      if (c.submit.matched) {
        lifecycleHtml = `
          <div class="card" style="background:var(--surface-alt);margin-top:10px;margin-bottom:0;">
            <div style="font-weight:700;margin-bottom:8px;">对比不同结局 · 每次从同一锁单快照独立回放，不叠加扣款</div>
            <div class="btn-group">
              <button type="button" class="btn btn-sm ${wb.stage === "at_D" ? "btn-primary" : ""}" data-stage="at_D">1. 推进至精确 D 时刻（验证尚未超时）</button>
              <button type="button" class="btn btn-sm btn-teal" data-stage="settled">2. 正常交割（可重复点击测幂等）</button>
              <button type="button" class="btn btn-sm ${wb.stage === "consumed" ? "btn-primary" : ""}" data-stage="consumed">3. 买方部分消费并推进至到期失效</button>
              <button type="button" class="btn btn-sm ${wb.stage === "shortage" ? "btn-hero" : ""}" data-stage="shortage">4. 模拟卖方短缺并全额退款</button>
              <button type="button" class="btn btn-sm ${wb.stage === "timeout" ? "btn-hero" : ""}" data-stage="timeout">5. 推进至 D+1 秒触发超时退款</button>
            </div>
          </div>`;
      } else {
        lifecycleHtml = `
          <div class="card" style="background:var(--surface-alt);margin-top:10px;margin-bottom:0;">
            <div style="font-weight:700;margin-bottom:8px;">在簿挂单后续操作</div>
            <div class="btn-group">
              <button type="button" class="btn btn-sm btn-primary" data-stage="canceled">撤回在簿挂单并全额解冻（可重复点击测幂等）</button>
            </div>
          </div>`;
      }
    }

    const branchHistHtml =
      wb.branchHistory.length > 0
        ? `<div class="branch-list"><span style="font-size:12px;color:var(--text-sec);">已保留的历史分支：</span>${wb.branchHistory
            .map((b) => `<span class="badge badge-muted">分支 #${b.branchNo} · ${esc(b.caseId)} · ${esc(b.summary)} (${esc(b.stage)})</span>`)
            .join("")}</div>`
        : "";

    const container = document.getElementById("workbench-root");
    container.innerHTML = `
      ${exchangeGuide(c,bw)}
      <div class="section-header free-trade">
        <div><h2>订单簿与交割</h2></div>
        <div class="btn-group" role="tablist" aria-label="交易模式切换">
          <button type="button" class="pill-btn ${isWeekly ? "active" : ""}" data-wb-mode="weekly_taker">周额度主动买单</button>
          <button type="button" class="pill-btn ${isPassive ? "active" : ""}" data-wb-mode="buyer_first_passive">买方先挂</button>
          <button type="button" class="pill-btn ${isFixed ? "active" : ""}" data-wb-mode="fixed_taker">固定 6,000 点包</button>
        </div>
      </div>

      ${guessHtml}

      <div class="card">
        ${controlsHtml}
        ${wb.outOfRangeMsg ? `<div class="alert alert-warn" id="wb-oor-alert">${esc(wb.outOfRangeMsg)}</div>` : ""}
        ${diffBanner}

        <div class="card-title" style="margin-top:8px;">
          <span>候选对手盘逐项比对（按引擎真实排序）</span>
          <span class="badge ${stageTone}" id="wb-stage-badge">${esc(stageLabel)}</span>
        </div>
        <div style="font-size:12px;color:var(--text-sec);margin-bottom:8px;">
          提示：<strong>限价余量 = 有效买价 − 卖价</strong>，仅用于排序择优，<strong>不等于</strong>买方最终实际盈利（实际盈利取决于交割后能否在到期前完成足够任务）。
        </div>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>对手单（排队序号）</th>
                <th>原到期 E</th>
                <th>最迟交割 D</th>
                <th>保证可用 R</th>
                <th>命中档位</th>
                <th>有效买价</th>
                <th>卖价</th>
                <th>限价余量(≠盈利)</th>
                <th>引擎判定理由</th>
              </tr>
            </thead>
            <tbody>${candRows}</tbody>
          </table>
        </div>

        ${stageNote ? `<div class="alert ${wb.stage === "shortage" || wb.stage === "timeout" ? "alert-warn" : "alert-ok"}" id="wb-stage-note">${esc(stageNote)}</div>` : ""}

        <div class="kpi-strip" id="wb-wallet-strip">
          <div class="kpi-box">
            <div class="kpi-label">买方可用（${esc(bw.display_name.split("（")[0])}）</div>
            <div class="kpi-val mono">¥${fenToYuan(bw.available_fen)}</div>
            <div class="kpi-sub">初始 ¥${fenToYuan(bw.initial_fen)}</div>
          </div>
          <div class="kpi-box">
            <div class="kpi-label">买方挂单冻结</div>
            <div class="kpi-val mono">¥${fenToYuan(bw.open_bid_frozen_fen)}</div>
            <div class="kpi-sub">未成交留簿时占用</div>
          </div>
          <div class="kpi-box">
            <div class="kpi-label">买方待交割冻结</div>
            <div class="kpi-val mono">¥${fenToYuan(bw.pending_settlement_frozen_fen)}</div>
            <div class="kpi-sub">锁定后至交割前托管</div>
          </div>
          <div class="kpi-box">
            <div class="kpi-label">卖家余额（${esc(sw.display_name.split("（")[0])}）</div>
            <div class="kpi-val mono">¥${fenToYuan(sw.available_fen)}</div>
            <div class="kpi-sub">初始 ¥${fenToYuan(sw.initial_fen)} · 变动 ¥${fenToYuan(sw.available_fen - sw.initial_fen)}</div>
          </div>
        </div>
        <div style="font-size:12px;color:var(--text-sec);padding:6px 10px;background:var(--surface-alt);border-radius:6px;border:1px solid var(--border);">
          <strong>额度归属与守恒：</strong>${esc(lotDesc)} · <span class="badge badge-teal">账本守恒 PASS</span>
        </div>

        ${lifecycleHtml}
        ${branchHistHtml}

        <details>
          <summary>展开：技术公式、案例 ID、原始数据导出与本地复算命令</summary>
          <div style="margin-top:8px;font-size:12px;color:var(--text-sec);">
            <p style="margin:4px 0;">
              <strong>核心整数秒公式：</strong>最迟交割 <code>D = min(t + 600, E − H)</code>，保证可用时长 <code>R = E − D</code>（<code>H</code> 为买单最低剩余时长门槛，本例 <code>7,200 秒</code>）。
              同质规格下，买方主动单优先选择 <code>限价余量 = 有效买价 − 卖价</code> 最大者，按在簿卖价成交；卖方主动单按在簿有效买价成交；同分按先挂优先（<code>priority_seq</code>）。
            </p>
            <p style="margin:4px 0;">
              <strong>当前案例 ID：</strong><code id="wb-case-id">${esc(c.case_id)}</code> ·
              <strong>引擎指纹：</strong><code>${esc(BUNDLE.exchange_grid.code_fingerprint.slice(0, 16))}…</code> ·
              <strong>完整交互终端：</strong>本地运行 <code>make c2c-demo</code>（更多自由挂单、多用户切换与时间快进保留在本地终端）。
            </p>
            <div class="btn-group" style="margin-top:8px;">
              <button type="button" class="btn btn-sm" id="btn-dl-case">下载当前案例 JSON</button>
            </div>
            <pre class="code-box">${esc(c.repro_cmd)}</pre>
          </div>
        </details>
      </div>
    `;

    // Wire events
    container.querySelectorAll("[data-wb-mode]").forEach((el) => {
      el.addEventListener("click", () => {
        const nm = el.dataset.wbMode;
        if (nm !== wb.mode) {
          recordBranchIfPostLock(`切换交易模式至 ${nm}`);
          wb.mode = nm;
          wb.guess = null;
          renderWorkbench();
        }
      });
    });
    container.querySelectorAll("[data-guess]").forEach((el) => {
      el.addEventListener("click", () => {
        wb.guess = el.dataset.guess;
        renderWorkbench();
      });
    });
    const lateBtn = container.querySelector("#btn-late-1s");
    if (lateBtn) {
      lateBtn.addEventListener("click", () => {
        const target = lateBtn.dataset.jumpTime;
        recordBranchIfPostLock(`调整时刻至 ${target}`);
        wb.timeCode = target;
        renderWorkbench();
      });
    }
    const selTime = container.querySelector("#sel-time");
    if (selTime) {
      selTime.addEventListener("change", () => {
        recordBranchIfPostLock(`调整时刻至 ${selTime.value}`);
        wb.timeCode = selTime.value;
        renderWorkbench();
      });
    }
    const selT4 = container.querySelector("#sel-tier4h");
    if (selT4) {
      selT4.addEventListener("change", () => {
        recordBranchIfPostLock(`调整 4h 限价至 ¥${selT4.value}`);
        wb.tier2_4h = Number(selT4.value);
        renderWorkbench();
      });
    }
    const selA = container.querySelector("#sel-aska");
    if (selA) {
      selA.addEventListener("change", () => {
        recordBranchIfPostLock(`调整 ORD-A 卖价至 ¥${selA.value}`);
        wb.askA = Number(selA.value);
        renderWorkbench();
      });
    }
    const selB = container.querySelector("#sel-askb");
    if (selB) {
      selB.addEventListener("change", () => {
        recordBranchIfPostLock(`调整 ORD-B 卖价至 ¥${selB.value}`);
        wb.askB = Number(selB.value);
        renderWorkbench();
      });
    }
    const selFixed = container.querySelector("#sel-fixed-bid");
    if (selFixed) {
      selFixed.addEventListener("change", () => {
        recordBranchIfPostLock(`调整 FIXED 买价至 ¥${selFixed.value}`);
        wb.fixedBid = Number(selFixed.value);
        renderWorkbench();
      });
    }
    const selPLot = container.querySelector("#sel-passive-lot");
    if (selPLot) {
      selPLot.addEventListener("change", () => {
        recordBranchIfPostLock(`切换待售批次 ${selPLot.value}`);
        wb.passiveLot = selPLot.value;
        renderWorkbench();
      });
    }
    const selPAsk = container.querySelector("#sel-passive-ask");
    if (selPAsk) {
      selPAsk.addEventListener("change", () => {
        recordBranchIfPostLock(`调整卖家要价至 ¥${selPAsk.value}`);
        wb.passiveAsk = Number(selPAsk.value);
        renderWorkbench();
      });
    }
    container.querySelectorAll("[data-preset]").forEach((el) => {
      el.addEventListener("click", () => {
        recordBranchIfPostLock(`切换预设 ${el.dataset.preset}`);
        if (el.dataset.preset === "hero_a") {
          wb.timeCode = "175000"; wb.tier2_4h = 17; wb.askA = 15; wb.askB = 11;
        } else if (el.dataset.preset === "hero_b") {
          wb.timeCode = "175001"; wb.tier2_4h = 17; wb.askA = 15; wb.askB = 11;
        } else if (el.dataset.preset === "unmatched") {
          wb.timeCode = "180001"; wb.tier2_4h = 17; wb.askA = 15; wb.askB = 11;
        }
        renderWorkbench();
      });
    });
    const oorBtn = container.querySelector("#btn-test-oor");
    if (oorBtn) {
      oorBtn.addEventListener("click", () => {
        wb.outOfRangeMsg =
          "【越界拦截提示】例如输入 17:50:02 或 4h 限价 ¥16.50 不在当前公开预计算精确网格内：本界面严禁使用邻近值冒充或 JS 近似撮合。请选用下拉菜单内的精确组合，或在本地运行 make c2c-demo 进行任意时间/价格实操。";
        renderWorkbench();
      });
    }
    container.querySelectorAll("[data-next]").forEach(btn => {
      btn.onclick = () => {
        const dest = btn.dataset.next;
        if (dest === "calculator") return setMainTab(dest,true);
        container.querySelector(dest).click();
        container.querySelector("#guide-next").focus({preventScroll:true});
      };
    });
    const submitBtn = container.querySelector("#btn-submit-order");
    if (submitBtn && !["preview","submitted"].includes(wb.stage)) {
      submitBtn.disabled = true;
      submitBtn.textContent = "本单已提交";
    } else if (submitBtn) {
      submitBtn.addEventListener("click", () => {
        wb.submitClicks += 1;
        wb.stage = "submitted";
        wb.outOfRangeMsg = "";
        renderWorkbench();
      });
    }
    const resetBtn = container.querySelector("#btn-reset-wb");
    if (resetBtn) {
      resetBtn.addEventListener("click", () => {
        wb.timeCode = "175000";
        wb.tier2_4h = 17;
        wb.askA = 15;
        wb.askB = 11;
        wb.fixedBid = 9;
        wb.passiveLot = "2200";
        wb.passiveAsk = 15;
        wb.guess = null;
        wb.stage = "preview";
        wb.submitClicks = 0;
        wb.settleClicks = 0;
        wb.cancelClicks = 0;
        wb.outOfRangeMsg = "";
        wb.branchSeq = 1;
        wb.branchHistory = [];
        renderWorkbench();
      });
    }
    container.querySelectorAll("[data-stage]").forEach((el) => {
      el.addEventListener("click", () => {
        const st = el.dataset.stage;
        if (st === "settled") wb.settleClicks += 1;
        if (st === "canceled") wb.cancelClicks += 1;
        wb.stage = st;
        renderWorkbench();
      });
    });
    const dlBtn = container.querySelector("#btn-dl-case");
    if (dlBtn) {
      dlBtn.addEventListener("click", () => {
        const blob = new Blob([JSON.stringify(c, null, 2)], { type: "application/json;charset=utf-8" });
        const a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = `tokenx_v05_${c.case_id}.json`;
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 1000);
      });
    }
  }

  // ---------- Panel 2: "我能用完吗？" Local Expiry Decision Calculator (shared pure module) ----------
  const CalcAPI = window.TokenXCalculator;
  let calc = CalcAPI.getCalcDefault();

  function renderCalculator(updateOnly = false) {
    const r = CalcAPI.evaluateExpiryDecision(calc);
    const unit = r.unit;
    const tl = r.timeline;
    const fmtH = (v) => (v != null ? `${Number(v).toFixed(2)} h` : "待补充");
    const fmtU = (v) => (v != null ? `${Number(v).toFixed(2)} ${unit}` : "待补充");
    const badgeBool = (b) =>
      b === true
        ? `<span class="badge badge-teal">✓ 可完成</span>`
        : b === false
          ? `<span class="badge badge-warn">✕ 无法完成</span>`
          : `<span class="badge badge-muted">待补充</span>`;

    const tierRows = [
      { name: "慢档", data: r.slow },
      { name: "快档", data: r.fast },
    ]
      .map(({ name, data }) => {
        if (!data) {
          return `<tr><td><strong>${name}</strong></td><td colspan="6" style="color:var(--text-muted);">未填写${name}速度（独立计算，绝不代填或取均值）</td></tr>`;
        }
        return `
          <tr>
            <td><strong>${name}</strong>（<span class="mono">${data.speed} ${unit}/h</span>）</td>
            <td class="mono">${data.noBuyMaxDoable.toFixed(2)} ${unit}</td>
            <td>${badgeBool(data.noBuyCanFinish)}</td>
            <td class="mono">${data.noBuyIdle.toFixed(2)} ${unit}</td>
            <td class="mono">${data.withBuyMaxDoable.toFixed(2)} ${unit}</td>
            <td>${badgeBool(data.withBuyCanFinish)}</td>
            <td class="mono">${fmtU(data.withBuyTotalIdle)}</td>
          </tr>`;
      })
      .join("");

    const root = document.getElementById("calculator-root");
    const canQuote = ["BUY_SAVES", "BUY_BREAKEVEN", "NO_BUY_TOO_EXPENSIVE", "FEASIBLE_NEED_PRICE"].includes(r.code);
    const resultHtml = `
          <div class="card-title"><span>2. 两阶段试算结果：可行性先于成本比较</span></div>
          <div class="kpi-strip">
            <div class="kpi-box">
              <div class="kpi-label">自有有效任务时长</div>
              <div class="kpi-val mono" id="calc-nat-h">${tl ? fmtH(tl.ownTaskHours) : "参数异常"}</div>
              <div class="kpi-sub">${tl ? `工作 [${tl.workStartHours}, ${tl.workEndHours}]h ∩ 截止 ${tl.taskDeadlineHours}h` : "请修正红色提示"}</div>
            </div>
            <div class="kpi-box">
              <div class="kpi-label">买包交割后可用时长</div>
              <div class="kpi-val mono" id="calc-buy-h">${tl ? fmtH(tl.buyUsableHours) : "参数异常"}</div>
              <div class="kpi-sub">${tl ? `串行总有效 ${tl.totalUsableWithBuyHours.toFixed(2)}h（重叠不双计）` : "-"}</div>
            </div>
            <div class="kpi-box">
              <div class="kpi-label">用完自有最低速度</div>
              <div class="kpi-val mono" id="calc-min-speed">${r.minSpeedToFinishOwn != null ? `${r.minSpeedToFinishOwn.toFixed(2)} ${unit}/h` : "无有效窗口"}</div>
              <div class="kpi-sub">任务完成最低速度：${r.minSpeedToFinishTask != null ? `${r.minSpeedToFinishTask.toFixed(2)} ${unit}/h` : "-"}</div>
            </div>
            <div class="kpi-box">
              <div class="kpi-label">最高合理出价（仅可行时有效）</div>
              <div class="kpi-val mono" id="calc-max-bid">${canQuote && r.cost && r.cost.maxReasonableBid != null ? `¥${r.cost.maxReasonableBid.toFixed(2)}` : "—"}</div>
              <div class="kpi-sub">替代成本 − 摩擦（绝不双计损失）</div>
            </div>
          </div>

          <div class="table-wrap" style="margin:8px 0;">
            <table>
              <thead>
                <tr>
                  <th>速度档位（独立）</th>
                  <th>不买最多完成</th>
                  <th>不买可行？</th>
                  <th>不买自有闲置</th>
                  <th>买后串行最多</th>
                  <th>买后可行？</th><th>买后总闲置</th>
                </tr>
              </thead>
              <tbody>${tierRows}</tbody>
            </table>
          </div>

          <div class="alert ${r.tone}" id="calc-decision-box" data-calc-code="${esc(r.code)}">
            <strong>${esc(r.title)}</strong>
            <div style="margin-top:4px;">${esc(r.body)}</div>
          </div>`;
    // Preserve browser-managed caret, selection and partially entered decimal numbers.
    if (updateOnly === true) {
      root.querySelector("#calc-results").innerHTML = resultHtml;
      root.querySelector("#calc-seller-out").textContent = r.seller.text;
      root.querySelector("#calc-tag").textContent = calc.tagNote;
      return;
    }
    root.innerHTML = `
      <div class="section-header">
        <div>
          <h1>这包额度，买了来得及用吗？</h1>
          <p class="section-sub">
            先看两档速度能否按时完工，再比较买价和替代成本。试着把工作时长从 3 改成 2 小时。
          </p>
        </div>
        <div class="btn-group">
          <button type="button" class="pill-btn" data-calc-preset="positive">示例：买入可行省 ¥4</button>
          <button type="button" class="pill-btn" data-calc-preset="infeasible_old">示例：买也做不完（28&lt;35）</button>
          <button type="button" class="pill-btn" data-calc-preset="split">示例：慢快分歧（4 vs 10）</button>
          <button type="button" class="pill-btn" data-calc-preset="own_1pp">示例：唯一任务 1 pp（无需买）</button>
          <button type="button" class="pill-btn" data-calc-preset="blank">示例：缺速度/价值（看阈值）</button>
          <button type="button" class="btn btn-sm" id="btn-calc-reset">重置计算器</button>
        </div>
      </div>

      <div class="alert" style="margin-top:0;">
        <strong>隐私与口径声明：</strong>输入仅在当前页面计算。
        时间轴以「当前 t = 0」统一起算：工作时段 <code>[开始延迟, 开始延迟 + 可工作时长]</code>，交割等待与开始延迟允许重叠不重复扣减。
      </div>

      <div class="grid-2">
        <div class="card">
          <div class="card-title">
            <span>1. 输入自有额度、待购包与统一时间轴</span>
            <span id="calc-tag" class="badge badge-amber">${esc(calc.tagNote)}</span>
          </div>
          <div class="controls-grid">
            <div class="field">
              <label for="c-contract">额度计量类型（FIXED / WEEKLY 分开）</label>
              <select id="c-contract">
                <option value="WEEKLY" ${calc.contract === "WEEKLY" ? "selected" : ""}>WEEKLY 周订阅百分点（pp / %）</option>
                <option value="FIXED" ${calc.contract === "FIXED" ? "selected" : ""}>FIXED 明确点数包（点）</option>
              </select>
            </div>
            <div class="field">
              <label for="c-rem">自有剩余额度（${unit}）[必填]</label>
              <input id="c-rem" type="number" min="0" step="any" value="${esc(calc.ownRemaining)}" />
            </div>
            <div class="field">
              <label for="c-reset">自有距重置/到期时间（h）[必填]</label>
              <input id="c-reset" type="number" min="0" step="0.1" value="${esc(calc.ownResetHours)}" />
            </div>
            <div class="field">
              <label for="c-buyq">待购整包额度（${unit}）</label>
              <input id="c-buyq" type="number" min="0" step="any" value="${esc(calc.buyQuota)}" placeholder="如 15 或 30" />
            </div>
            <div class="field">
              <label for="c-buyexp">待购包原到期时间（h，留空默认同自有重置）</label>
              <input id="c-buyexp" type="number" min="0" step="0.1" value="${esc(calc.buyExpiryHours)}" placeholder="默认同自有重置" />
            </div>
            <div class="field">
              <label for="c-wait">交割等待上限（分钟，0=立即可交割）</label>
              <input id="c-wait" type="number" min="0" placeholder="默认 10 分钟" step="1" value="${esc(calc.deliveryWaitMin)}" />
            </div>
            <div class="field">
              <label for="c-delay">预计开始工作延迟（h，与等待可重叠）</label>
              <input id="c-delay" type="number" min="0" step="0.1" value="${esc(calc.startDelayHours)}" />
            </div>
            <div class="field">
              <label for="c-work">实际可连续工作时长（h）[必填]</label>
              <input id="c-work" type="number" min="0" step="0.1" value="${esc(calc.workHours)}" />
            </div>
            <div class="field">
              <label for="c-deadline">任务截止时间（h，留空默认取较晚包到期）</label>
              <input id="c-deadline" type="number" min="0" step="0.1" value="${esc(calc.taskDeadlineHours)}" placeholder="留空默认两包较晚到期" />
            </div>
            <div class="field">
              <label for="c-slow">慢档消耗速度（${unit}/h，独立计算）</label>
              <input id="c-slow" type="number" min="0" step="any" value="${esc(calc.slowSpeed)}" placeholder="留空查看阈值" />
            </div>
            <div class="field">
              <label for="c-fast">快档消耗速度（${unit}/h，独立计算）</label>
              <input id="c-fast" type="number" min="0" step="any" value="${esc(calc.fastSpeed)}" placeholder="留空查看阈值" />
            </div>
            <div class="field">
              <label for="c-need">本次唯一任务需求（${unit}，消耗≤需求）</label>
              <input id="c-need" type="number" min="0" step="any" value="${esc(calc.taskNeed)}" />
            </div>
            <div class="field">
              <label for="c-alt">若不购买，优先备选方案</label>
              <select id="c-alt">
                <option value="WAIT" ${calc.altChoice === "WAIT" ? "selected" : ""}>等待周期重置（无成本）</option>
                <option value="ALT_TOOL" ${calc.altChoice === "ALT_TOOL" ? "selected" : ""}>使用替代工具 / 官方加购</option>
                <option value="BUY" ${calc.altChoice === "BUY" ? "selected" : ""}>考虑追加购买（假设可交割）</option>
              </select>
            </div>
            <div class="field">
              <label for="c-avoid">单一替代成本或可避免损失（元，不双计）</label>
              <input id="c-avoid" type="number" min="0" step="0.5" value="${esc(calc.avoidableCost)}" placeholder="留空显示阈值" />
            </div>
            <div class="field">
              <label for="c-buyp">待购包售价（元，可留空）</label>
              <input id="c-buyp" type="number" min="0" step="0.5" value="${esc(calc.buyPrice)}" />
            </div>
            <div class="field">
              <label for="c-fric">交易/切换摩擦（元）</label>
              <input id="c-fric" type="number" min="0" step="0.5" value="${esc(calc.friction)}" />
            </div>
          </div>
        </div>

        <div class="card">
          <div id="calc-results" aria-live="polite">${resultHtml}</div>
          <div style="border-top:1px solid var(--border);margin-top:12px;padding-top:10px;">
            <div style="font-weight:700;margin-bottom:6px;">卖方净回收对照（扣除自用机会成本与假设费用）</div>
            <div class="controls-grid" style="margin-bottom:6px;">
              <div class="field">
                <label for="c-sellp">假设卖价（元）</label>
                <input id="c-sellp" type="number" min="0" step="0.5" value="${esc(calc.sellerPrice)}" />
              </div>
              <div class="field">
                <label for="c-sellself">留作自用的机会成本（元）</label>
                <input id="c-sellself" type="number" min="0" step="0.5" value="${esc(calc.sellerSelfValue)}" />
              </div>
              <div class="field">
                <label for="c-sellfee">假设平台费率（%）</label>
                <input id="c-sellfee" type="number" min="0" max="100" step="0.01" value="${esc(calc.sellerFeePct)}" />
              </div>
            </div>
            <div style="font-size:13px;background:var(--surface-alt);padding:8px 10px;border-radius:6px;border:1px solid var(--border);" id="calc-seller-out">
              ${esc(r.seller.text)}
            </div>
          </div>
        </div>
      </div>
    `;

    const bind = (id, key) => {
      const el = root.querySelector(`#${id}`);
      if (!el) return;
      const evt = el.tagName === "SELECT" ? "change" : "input";
      el.addEventListener(evt, () => {
        calc[key] = el.value;
        calc.tagNote = "用户自填";
        renderCalculator(key !== "contract");
      });
    };
    bind("c-contract", "contract");
    bind("c-rem", "ownRemaining");
    bind("c-reset", "ownResetHours");
    bind("c-buyq", "buyQuota");
    bind("c-buyexp", "buyExpiryHours");
    bind("c-wait", "deliveryWaitMin");
    bind("c-delay", "startDelayHours");
    bind("c-work", "workHours");
    bind("c-deadline", "taskDeadlineHours");
    bind("c-slow", "slowSpeed");
    bind("c-fast", "fastSpeed");
    bind("c-need", "taskNeed");
    bind("c-alt", "altChoice");
    bind("c-avoid", "avoidableCost");
    bind("c-buyp", "buyPrice");
    bind("c-fric", "friction");
    bind("c-sellp", "sellerPrice");
    bind("c-sellself", "sellerSelfValue");
    bind("c-sellfee", "sellerFeePct");

    root.querySelectorAll("[data-calc-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const p = btn.dataset.calcPreset;
        if (p === "positive") {
          calc = CalcAPI.getCalcDefault();
        } else if (p === "infeasible_old") {
          calc = {
            ...CalcAPI.getCalcDefault(),
            ownRemaining: "30", ownResetHours: "4", buyQuota: "30", buyExpiryHours: "4",
            deliveryWaitMin: "10", startDelayHours: "0.25", workHours: "3.5", taskDeadlineHours: "4",
            slowSpeed: "4", fastSpeed: "8", taskNeed: "35", altChoice: "ALT_TOOL",
            avoidableCost: "20", buyPrice: "15", friction: "1",
            tagNote: "示例：原默认反例（3.5h×8=28<35）",
          };
        } else if (p === "split") {
          calc = {
            ...CalcAPI.getCalcDefault(),
            slowSpeed: "4", fastSpeed: "10",
            tagNote: "示例：慢快分歧（仅快档可行）",
          };
        } else if (p === "own_1pp") {
          calc = {
            ...CalcAPI.getCalcDefault(),
            ownRemaining: "30", ownResetHours: "10", buyQuota: "30", buyExpiryHours: "10",
            deliveryWaitMin: "10", startDelayHours: "0", workHours: "8", taskDeadlineHours: "10",
            slowSpeed: "5", fastSpeed: "8", taskNeed: "1", altChoice: "ALT_TOOL",
            tagNote: "示例：唯一任务 1 pp（闲置 29 pp）",
          };
        } else if (p === "blank") {
          calc = {
            ...CalcAPI.getCalcDefault(),
            ownRemaining: "30", ownResetHours: "4", workHours: "3",
            slowSpeed: "", fastSpeed: "", taskNeed: "35", avoidableCost: "",
            tagNote: "示例：缺速度与价值",
          };
        }
        renderCalculator();
      });
    });
    const rbtn = root.querySelector("#btn-calc-reset");
    if (rbtn) {
      rbtn.addEventListener("click", () => {
        calc = CalcAPI.getCalcDefault();
        renderCalculator();
      });
    }
  }

  // ---------- Panel 3: Research & Commercial Sensitivity ----------
  function computeExactFeeMetrics(armId, scope, rateBps, cOk, cFail) {
    const pf = BUNDLE.price_freq;
    const armCounts = BUNDLE.arm_shock_counts[armId];
    const shocks = scope === "FIVE_SHOCK_EQ" ? Object.keys(armCounts) : [scope];
    let settled = 0;
    let failed = 0;
    let locked = 0;
    let paid = 0;
    let fee = 0;
    let welfareSum = 0;
    let worlds = 0;

    shocks.forEach((sh) => {
      const sc = armCounts[sh];
      settled += sc.settled;
      failed += sc.failed;
      locked += sc.locked;
      paid += sc.paid;
      welfareSum += sc.welfare_sum;
      worlds += sc.worlds;
      const rows = (pf[armId] && pf[armId][sh]) || [];
      for (let i = 0; i < rows.length; i += 1) {
        const price = rows[i][0];
        const cnt = rows[i][1];
        fee += Math.floor((price * rateBps) / 10000) * cnt;
      }
    });
    const costOk = settled * cOk;
    const costFail = failed * cFail;
    const cost = costOk + costFail;
    const contrib = fee - cost;
    return {
      worlds,
      locked,
      settled,
      failed,
      paid,
      fee,
      costOk,
      costFail,
      cost,
      contrib,
      contribPerWorld: worlds > 0 ? contrib / worlds : 0,
      welfarePerWorld: worlds > 0 ? welfareSum / worlds : 0,
      participantsNetPerWorld: worlds > 0 ? (welfareSum - fee) / worlds : 0,
      totalWithPlatformPerWorld: worlds > 0 ? (welfareSum - cost) / worlds : 0,
    };
  }

  function scanScopeLead0to500(scope, cOk, cFail) {
    let rBreakevenBps = null;
    let mBreakevenBps = null;
    let firstMgtRBps = null;
    let lastMleRBps = -1;
    let equalCount = 0;

    const rf = feeCurve("REF_B2_S2", scope);
    const mf = feeCurve("MW_B4_S4", scope);
    const rc = computeExactFeeMetrics("REF_B2_S2", scope, 0, cOk, cFail).cost;
    const mc = computeExactFeeMetrics("MW_B4_S4", scope, 0, cOk, cFail).cost;
    for (let bps = 0; bps <= 500; bps += 1) {
      const rm = {contrib: rf[bps] - rc};
      const mm = {contrib: mf[bps] - mc};
      if (rBreakevenBps === null && rm.contrib >= 0) rBreakevenBps = bps;
      if (mBreakevenBps === null && mm.contrib >= 0) mBreakevenBps = bps;
      if (mm.contrib > rm.contrib) {
        if (firstMgtRBps === null) firstMgtRBps = bps;
      } else {
        if (mm.contrib === rm.contrib) equalCount += 1;
        lastMleRBps = bps;
      }
    }
    const sustainedStartBps = lastMleRBps < 500 ? lastMleRBps + 1 : null;
    return {
      rBreakevenBps,
      mBreakevenBps,
      firstMgtRBps,
      sustainedStartBps,
      sustainedEndBps: sustainedStartBps !== null ? 500 : null,
      equalCount,
    };
  }

  const scopeNames = {
    FIVE_SHOCK_EQ: "五情景等权", BASE: "基准市场", SLOW_DELIVERY: "慢交割",
    DEADLINE_RUSH: "截止前抢购", SELLER_RETURN: "卖家回流", HEAVY_USE: "高强度使用",
  };
  const signed3 = v => (v > 0 ? "+" : "") + v.toFixed(3);
  const gridCache = new Map();

  // Trades are held fixed. Store the exact fee schedule separately from user costs.
  function feeCurve(arm, scope) {
    const key = arm + "/" + scope;
    if (!gridCache.has(key)) {
      const fees = Array.from({ length: 501 }, (_, i) => computeExactFeeMetrics(arm, scope, i, 0, 0).fee);
      gridCache.set(key, fees);
    }
    return gridCache.get(key);
  }

  function pairAttribution(scope, bps, cOk, cFail, groupBy) {
    const labels = {
      settlement: ["两边均成交", "仅 M 成交", "仅 R 成交", "均未成交"],
      hours: ["3 小时", "5 小时", "9 小时"],
      type: ["固定点数", "周订阅"],
    }[groupBy];
    const rows = labels.map(label => ({ label, lots: 0, r: 0, m: 0, welfare: 0, delta: 0 }));
    const net = (price, ok, fail) => Math.floor(price * bps / 10000) - ok * cOk - fail * cFail;
    for (const [shock, pairs] of Object.entries(BUNDLE.lot_pairs)) {
      if (scope !== "FIVE_SHOCK_EQ" && scope !== shock) continue;
      for (const [g, term, type, r, m, rf, mf, dw] of pairs) {
        const row = rows[groupBy === "settlement" ? g : groupBy === "hours" ? [3, 5, 9].indexOf(term) : type];
        const rOK = +(g === 0 || g === 2);
        const mOK = +(g === 0 || g === 1);
        row.lots++;
        row.r += rOK;
        row.m += mOK;
        row.welfare += dw;
        row.delta += net(m, mOK, mf) - net(r, rOK, rf);
      }
    }
    return rows;
  }

  function businessShell() {
    return `
      <div class="biz-grid">
        <section class="card biz-controls">
          <div class="card-title">模拟平台收费 <button class="btn btn-sm" id="btn-biz-reset">恢复默认</button></div>
          <div class="field">
            <label for="sel-shock-scope">市场情景</label>
            <select id="sel-shock-scope">${Object.entries(scopeNames).map(([id, name]) =>
              `<option value="${id}">${name} · ${id}</option>`).join("")}</select>
          </div>
          ${[["bps","卖方手续费率",500],["cok","每笔交割成本",30],["cfail","每次失败成本",50]].map(([id,label,max]) =>
           `<div class="fee-input"><label for="inp-${id}">${label}<output id="out-${id}" for="inp-${id}"></output></label>
            <input type="range" min="0" max="${max}" step="1" id="inp-${id}"></div>`).join("")}
          <div class="btn-group rate-pills">${[0,100,300,301,500].map(n =>
            `<button class="pill-btn" data-bps="${n}">${n / 100}%</button>`).join("")}</div>
          <div class="btn-group"><button class="btn btn-primary" id="btn-dyn-lead"></button>
            <button class="btn" id="btn-slow">反例 · 慢交割 3.01%</button></div>
          <p class="section-sub">逐笔收取，手续费向下取整到分。拖动滑块只改变账单，买家、卖家和成交结果保持不变。</p>
        </section>
        <section class="card curve">
          <div class="card-title"><span>平台贡献 · 每世界平均</span><span class="badge badge-blue" id="biz-caption"></span></div>
          <div class="biz-numbers">${[["r-contrib","基准策略 R"],["m-contrib","动态策略 M"],["mr-diff","贡献差 M − R"]].map(([id,name]) =>
            `<div><small>${name}</small><strong class="mono" id="biz-${id}"></strong></div>`).join("")}</div>
          <div id="biz-chart"></div>
          <div id="biz-cur-status" aria-live="polite"></div>
          <div class="section-sub" id="biz-lead-summary"></div>
          <div class="section-sub" id="biz-ci"></div>
        </section>
      </div>

      <div class="card">
        <div class="card-title">谁从交易中受益？ <span class="badge badge-muted">每世界平均 · 模拟分</span></div>
        <div class="table-wrap"><table><thead><tr>
          <th>交易机制</th><th>交割笔数</th><th>失败次数</th><th>交易福利 W</th><th>手续费 F</th><th>处理成本 C</th>
          <th>参与者 W − F</th><th>平台 F − C</th><th>系统 W − C</th>
        </tr></thead><tbody id="biz-market"></tbody></table></div>
        <p id="biz-impact"></p>
        <div class="section-sub">N 仅自用，R 使用基准策略 B2 + S2，M 全市场采用动态策略 B4 + S4。手续费在参与者与平台之间转移，只有处理成本会扣减系统净福利。</div>
      </div>
      <div class="card">
        <div class="card-title"><span>追溯到同一批额度</span>
          <div class="btn-group">${[["settlement","成交归属"],["hours","入场期限"],["type","合约类型"]].map(([key,name]) =>
            `<button class="pill-btn" data-grouping="${key}">${name}</button>`).join("")}</div>
        </div>
        <div class="table-wrap"><table><thead><tr>
          <th>分组</th><th>配对包数</th><th>R 交割</th><th>M 交割</th><th>福利差合计（分）</th><th>平台贡献差合计（分）</th><th>贡献差 / 世界（分）</th>
        </tr></thead><tbody id="biz-pairs"></tbody></table></div>
        <p id="biz-decomp"></p>
        <div class="section-sub">按相同的情景、种子和额度批次配对。失败也会产生处理成本。各组之和按整数分与上表平台贡献差核对。</div>
      </div>
      <div class="card">
        <div class="card-title">固定开支能否覆盖？<span class="badge badge-amber">假设开支 ¥1,000</span></div>
        <div class="table-wrap"><table><thead><tr>
          <th>机制</th><th>覆盖可变成本最低费率</th><th>覆盖固定开支所需世界数</th><th>对应成功笔数估算</th>
        </tr></thead><tbody id="biz-scale"></tbody></table></div>
        <p class="section-sub">按当前样本的平均贡献独立向上取整。一个世界包含 12 位买家与 12 位卖家。这里没有获客、税费、资金或需求弹性模型，不能由此预测真实利润或最优费率。</p>
      </div>`;
  }

  function drawCurve(node, series) {
    const lo = Math.min(-1, ...series);
    const hi = Math.max(1, ...series);
    const x = i => 58 + i * 1.24;
    const y = v => 24 + (hi - v) * 133 / (hi - lo);
    const path = series.map((v,i) => `${x(i).toFixed(2)},${y(v).toFixed(2)}`).join(" ");
    node.innerHTML = `<svg role="img" viewBox="0 0 698 194" aria-label="费率从 0 到 5% 时，M 相对 R 的每世界平台贡献差，横线为零">
      <rect x="58" y="24" width="620" height="${y(0)-24}" fill="#e6f6f1"/>
      <rect x="58" y="${y(0)}" width="620" height="${157-y(0)}" fill="#fcf1e8"/>
      ${[lo,hi,0].map(v=>`<line x1="58" x2="678" y1="${y(v)}" y2="${y(v)}" stroke="${v===0?'#8597a4':'#dae3e8'}"/>
        ${v===0 && (y(0)<40 || y(0)>141) ? "" : `<text x="51" y="${y(v)+4}" text-anchor="end">${v.toFixed(0)}</text>`}`).join("")}
      ${[0,1,2,3,4,5].map(i=>`<text x="${x(i*100)}" y="179" text-anchor="middle">${i}%</text>`).join("")}
      <polyline points="${path}" fill="none" stroke="#0d567c" stroke-width="2.3" stroke-linejoin="round"/>
      <line id="fee-line" y1="23" y2="158" stroke="#193754" stroke-width="1.5" stroke-dasharray="3 3"/>
      <circle id="fee-point" r="5.8" fill="#0d567c" stroke="white" stroke-width="2"/>
      <text id="fee-label" y="15" font-weight="700"></text></svg>`;
    return i => {
      const line = node.querySelector("#fee-line");
      const point = node.querySelector("#fee-point");
      const label = node.querySelector("#fee-label");
      line.setAttribute("x1", x(i)); line.setAttribute("x2", x(i));
      point.setAttribute("cx", x(i)); point.setAttribute("cy", y(series[i]));
      label.setAttribute("x", Math.max(115, Math.min(606, x(i))));
      label.setAttribute("text-anchor","middle");
      label.textContent = `${(i/100).toFixed(2)}%  ·  ${signed3(series[i])} 分`;
    };
  }

  function bindBusiness(root) {
    const get = id => root.querySelector("#" + id);
    const text = (id, value) => { get(id).textContent = value; };
    let cursor, lastKey, scan;
    const shortcuts = root.querySelectorAll("[data-bps]");
    const groups = root.querySelectorAll("[data-grouping]");
    const controls = { "inp-bps":"feeBps", "inp-cok":"cOk", "inp-cfail":"cFail", "sel-shock-scope":"shockScope" };
    const draw = () => {
      const { shockScope:scope, feeBps:bps, cOk, cFail, grouping = "settlement" } = resState;
      for (const [id,key] of Object.entries(controls)) {
        if (get(id).value !== String(resState[key])) get(id).value = resState[key];
      }
      text("out-bps", `${(bps/100).toFixed(2)}% · ${bps} bps`);
      text("out-cok", cOk + " 分"); text("out-cfail", cFail + " 分");
      shortcuts.forEach(el => el.classList.toggle("active", +el.dataset.bps === bps));
      groups.forEach(el => el.classList.toggle("active", el.dataset.grouping === grouping));
      const [n,r,m] = ["MW_B0_S0","REF_B2_S2","MW_B4_S4"].map(arm => computeExactFeeMetrics(arm, scope, bps, cOk, cFail));
      const per = v => v / r.worlds;
      const delta = m.contrib - r.contrib;
      const key = [scope,cOk,cFail].join("/");
      const jump = get("btn-dyn-lead");
      if (lastKey !== key) {
        scan = scanScopeLead0to500(scope,cOk,cFail);
        const rf = feeCurve("REF_B2_S2",scope);
        const mf = feeCurve("MW_B4_S4",scope);
        cursor = drawCurve(get("biz-chart"), mf.map((v,i)=>per(v - rf[i] - m.cost + r.cost)));
        const {firstMgtRBps:first,sustainedStartBps:sustain} = scan;
        jump.disabled = first == null;
        jump.textContent = sustain != null ? `跳到 ${sustain} bps · 此后领先` :
          first != null ? `跳到 ${first} bps · 曾领先后回落` : "全区间 M 均未领先";
        text("biz-lead-summary",first == null ? "在 0–500 bps 内 M 均未超过 R。" :
          `M 首次领先于 ${first} bps，` + (sustain == null ? "到 500 bps 时已回落。" : `自 ${sustain} 至 500 bps 逐点领先。`) +
          "逐笔取整会产生跳变。");
        lastKey = key;
      }
      cursor(bps);
      text("biz-caption",scopeNames[scope] + " · " + r.worlds + " 个世界");
      for (const [id,v] of [["biz-r-contrib",r.contrib],["biz-m-contrib",m.contrib],["biz-mr-diff",delta]]) {
        text(id,signed3(per(v))+" 分"); get(id).className = "mono " + (v < 0 ? "loss" : "gain");
      }
      text("biz-cur-status",`当前 M ${delta===0?"与 R 持平":delta>0?"领先 R":"落后 R"}，每世界贡献差 ${signed3(per(delta))} 分。`);
      const ci = scope === "FIVE_SHOCK_EQ" && cOk===10 && cFail===15 && BUNDLE.business.fee_stress_summary.m_minus_r_bootstrap_10k[bps];
      text("biz-ci", ci ? `种子配对 95% 区间 [${ci.ci95.join(", ")}] 分，${ci.ci95_crosses_zero?"跨零，领先方向不确定。":"不跨零。"}` :
        "曲线为样本均值，未对当前设置计算置信区间。");
      get("biz-market").innerHTML = [n,r,m].map((a,i) =>
        `<tr><td>${["N 仅自用","R 基准","M 动态"][i]}</td>${[per(a.settled),per(a.failed),a.welfarePerWorld,per(a.fee),per(a.cost),
          a.participantsNetPerWorld,a.contribPerWorld,a.totalWithPlatformPerWorld].map(v=>`<td class="mono">${v.toFixed(3)}</td>`).join("")}</tr>`).join("");
      text("biz-impact",`从 R 切换到 M，每世界交割笔数变化 ${signed3(per(m.settled-r.settled))}，系统净福利变化 ${signed3(m.totalWithPlatformPerWorld-r.totalWithPlatformPerWorld)} 分。`);
      const rows = pairAttribution(scope,bps,cOk,cFail,grouping);
      if (rows.reduce((sum,x)=>sum+x.delta,0) !== delta) throw Error("逐包贡献与成交表不一致");
      get("biz-pairs").innerHTML = rows.map(a => `<tr data-delta="${a.delta}"><td>${a.label}</td><td>${fmtInt(a.lots)}</td>
          <td>${fmtInt(a.r)}</td><td>${fmtInt(a.m)}</td><td>${fmtSignedFen(a.welfare)}</td>
          <td class="mono">${fmtSignedFen(a.delta)}</td><td class="mono">${signed3(per(a.delta))}</td></tr>`).join("");
      text("biz-decomp",`共 ${fmtInt(rows.reduce((s,x)=>s+x.lots,0))} 包。手续费变化 ${fmtSignedFen(m.fee-r.fee)} 分，成功成本变化 ${fmtSignedFen(m.costOk-r.costOk)} 分，失败成本变化 ${fmtSignedFen(m.costFail-r.costFail)} 分。平台合计变化 ${fmtSignedFen(delta)} 分。`);
      get("biz-scale").innerHTML = [r,m].map((a,i) => {
        const be = i ? scan.mBreakevenBps : scan.rBreakevenBps;
        const cover = units => a.contrib>0 ? fmtInt(Math.ceil(100000*units/a.contrib)) : "无法覆盖";
        return `<tr><td>${i?"M 动态":"R 基准"}</td><td>${be==null?"超过 500":be} bps</td><td>${cover(a.worlds)}</td><td>${cover(a.settled)}</td></tr>`;
      }).join("");
    };
    for (const [id,key] of Object.entries(controls)) {
      const el = get(id);
      el.addEventListener(el.tagName==="SELECT"?"change":"input",()=>{
        resState[key] = key==="shockScope" ? el.value : +el.value;
        draw();
      });
    }
    shortcuts.forEach(el=>el.addEventListener("click",()=>{ resState.feeBps = +el.dataset.bps; draw(); }));
    groups.forEach(el=>el.addEventListener("click",()=>{ resState.grouping = el.dataset.grouping; draw(); }));
    get("btn-dyn-lead").onclick = ()=>{ resState.feeBps = scan.sustainedStartBps ?? scan.firstMgtRBps; draw(); };
    get("btn-biz-reset").onclick = ()=>get("btn-res-reset").click();
    get("btn-slow").onclick = ()=>{
      Object.assign(resState,{feeBps:301,cOk:10,cFail:15,shockScope:"SLOW_DELIVERY",grouping:"settlement"}); draw();
    };
    draw();
  }

  function renderResearch() {
    const biz = BUNDLE.business;
    const pers = biz.group_c_personal;
    const d3 = biz.d3_grid_mechanism;
    const c4079 = BUNDLE.case_4079;
    const c5018 = BUNDLE.case_5018;
    const c3039 = BUNDLE.case_3039;

    const sub = resState.subtab;
    let bodyHtml = "";

    if (sub === "personal") {
      const shocks = ["BASE", "DEADLINE_RUSH", "SELLER_RETURN", "HEAVY_USE", "SLOW_DELIVERY"];
      const shockBars = shocks
        .map((sh) => {
          const st = pers.by_shock[sh];
          const pct = Math.min(100, Math.max(4, (st.mean / 550) * 100));
          return `
            <div class="bar-row">
              <div class="mono">${sh}</div>
              <div class="bar-track"><div class="bar-fill" style="width:${pct.toFixed(1)}%;background:var(--blue);"></div></div>
              <div class="mono" style="text-align:right;font-weight:700;">+${st.mean.toFixed(2)}</div>
            </div>`;
        })
        .join("");

      const c4079Rows = shocks
        .map((sh) => {
          const x = c4079.by_shock[sh];
          return `<tr><td class="mono">${sh}</td><td class="mono">+${x.sb_b4_u_fen}</td><td class="mono">+${x.ref_b2_u_fen}</td><td class="mono" style="color:var(--vermilion);font-weight:700;">${x.diff_fen}</td></tr>`;
        })
        .join("");

      bodyHtml = `
        <div class="card">
          <div class="card-title">
            <span>个人视角：仅切换 1 名目标买方（个性化期限估值 B4 − 静态基准 B2）</span>
            <span class="badge badge-blue">确认性样本外 · 不可与全市场切换混同</span>
          </div>
          <div class="chart-meta">
            <strong>问题：</strong>在相同外部市场中，仅将目标买方从固定阶梯（B2）换成个性化期限估值（B4），个人净效用是否改善、代价是什么？<br/>
            <strong>单位：</strong>模拟分（100 分 = 1 模拟元） · <strong>样本：</strong>C 组 120 个独立种子 × 5 情景（先种子内等权再配对 bootstrap；<strong>600 个观测 ≠ 600 名独立用户</strong>） ·
            <strong>比较对象：</strong>同世界 <code>REF_B2_S2</code>。<br/>
            <strong>一句结论：</strong>平均净效用显著提高 <strong>+394.88 模拟分</strong>（95% CI [+308.78, +483.41]），绝对亏损从 158/600 降至 9/600，但代价是已购周额度按量过期率从 10.31% 升至 19.39%。
          </div>

          <div class="kpi-strip">
            <div class="kpi-box">
              <div class="kpi-label">五情景等权个人增量（n=120 种子）</div>
              <div class="kpi-val mono" style="color:var(--blue);">+${pers.five_shock_equal_weight.mean.toFixed(2)} 分</div>
              <div class="kpi-sub">95% CI [+${pers.five_shock_equal_weight.ci95[0]}, +${pers.five_shock_equal_weight.ci95[1]}] · 胜/平/负 ${pers.five_shock_equal_weight.wtl.join("/")}</div>
            </div>
            <div class="kpi-box">
              <div class="kpi-label">买方绝对亏损（600 情景对）</div>
              <div class="kpi-val mono" style="color:var(--teal);">${pers.abs_loss_600.REF_B2_S2.num}/600 → ${pers.abs_loss_600.SB_B4.num}/600</div>
              <div class="kpi-sub">${pers.abs_loss_600.REF_B2_S2.rate_pct}% 降至 ${pers.abs_loss_600.SB_B4.rate_pct}%</div>
            </div>
            <div class="kpi-box">
              <div class="kpi-label">已购周额度按量过期率</div>
              <div class="kpi-val mono" style="color:var(--vermilion);">${pers.bought_expiry_bp_600.REF_B2_S2.rate_pct}% → ${pers.bought_expiry_bp_600.SB_B4.rate_pct}%</div>
              <div class="kpi-sub">118,100/1,146,000 → 256,500/1,323,000 bp</div>
            </div>
          </div>

          <div style="margin:10px 0;">
            <div style="font-weight:700;font-size:13px;margin-bottom:6px;">五个履约与需求情景下的个人增量（模拟分，全部 99% CI 严格大于零）</div>
            ${shockBars}
          </div>

          <div class="btn-group" style="margin-top:8px;">
            <button type="button" class="btn btn-sm" id="btn-toggle-pers-table">${resState.showPersonalTable ? "隐藏分情景明细表" : "查看分情景明细表"}</button>
          </div>
          ${resState.showPersonalTable ? `
            <div class="table-wrap" style="margin-top:8px;">
              <table>
                <thead><tr><th>情景</th><th>均值(分)</th><th>95% CI</th><th>99% CI</th><th>胜/平/负</th></tr></thead>
                <tbody>
                  ${shocks.map((sh) => {
                    const s = pers.by_shock[sh];
                    return `<tr><td class="mono">${sh}</td><td class="mono">+${s.mean.toFixed(2)}</td><td class="mono">[${s.ci95[0]}, ${s.ci95[1]}]</td><td class="mono">[${s.ci99[0]}, ${s.ci99[1]}]</td><td class="mono">${s.wtl.join("/")}</td></tr>`;
                  }).join("")}
                </tbody>
              </table>
            </div>` : ""}
        </div>

        <div class="card">
          <div class="card-title">
            <span>诚实反例：seed = 4079（wb_08）——「相对跑输」≠「绝对亏损」</span>
            <span class="badge badge-warn">最差相对负例：-805.20 分</span>
          </div>
          <p style="margin:0 0 8px;font-size:13px;color:var(--text-sec);">${esc(c4079.lesson)}</p>
          <div class="table-wrap">
            <table>
              <thead><tr><th>情景</th><th>SB_B4 个人净效用(分)</th><th>REF_B2 个人净效用(分)</th><th>差值 B4 − B2(分)</th></tr></thead>
              <tbody>${c4079Rows}</tbody>
            </table>
          </div>
        </div>
      `;
    } else if (sub === "d3") {
      const lv = d3.by_level;
      bodyHtml = `
        <div class="card">
          <div class="card-title">
            <span>探索性期限机制：D3 超短包环境（最短报价档 2h → 1h → 0.5h）</span>
            <span class="badge badge-amber">探索性实验 · n=64 独立种子</span>
          </div>
          <div class="chart-meta">
            <strong>问题：</strong>当市场出现 1h/1.5h 超短包时，把买方最低报价档从 2h 逐步压低到 1h、0.5h，是否越细越好？<br/>
            <strong>单位：</strong>模拟分 / 笔数 · <strong>样本：</strong>D3 64 个独立种子（与 A/B 组不同环境，属探索性机制发现） ·
            <strong>比较对象：</strong>全市场 <code>G2 (2h)</code> vs <code>G1 (1h, B4_1H)</code> vs <code>M (0.5h, B4)</code>。<br/>
            <strong>一句结论：</strong>2h→1h 带来 <strong>+781.69 分</strong>增益（1.5h 包成交 0→65），但继续压低至 0.5h 反而使 1.5h 包降至 52、福利回落 <strong>-137.44 分</strong>（95% CI [-254.66, -31.34]）；同时暴露了 1h 档在 1h 整包上的 <strong>0 秒交割窗口超时边界</strong>。
          </div>

          <div class="table-wrap">
            <table>
              <thead>
                <tr><th>最短报价档（臂）</th><th>平均总福利(分)</th><th>总锁定</th><th>总成功交割</th><th>总超时</th><th>1.5h 包成功</th><th>1h 包锁定/超时</th></tr>
              </thead>
              <tbody>
                <tr><td><strong>2h 起报</strong> (<code>G2 / B4_2H</code>)</td><td class="mono">${lv.G2.mean_welfare_fen.toFixed(2)}</td><td class="mono">${lv.G2.locked_total}</td><td class="mono">${lv.G2.settled_total}</td><td class="mono">${lv.G2.timeout_total}</td><td class="mono">${lv.G2.settled_5400}</td><td class="mono">${lv.G2.locked_3600} / ${lv.G2.timeout_3600}</td></tr>
                <tr class="row-selected"><td><strong>1h 起报</strong> (<code>G1 / B4_1H</code>)</td><td class="mono">${lv.G1.mean_welfare_fen.toFixed(2)}</td><td class="mono">${lv.G1.locked_total}</td><td class="mono">${lv.G1.settled_total}</td><td class="mono" style="color:var(--vermilion);font-weight:700;">${lv.G1.timeout_total}</td><td class="mono"><strong>${lv.G1.settled_5400}</strong></td><td class="mono" style="color:var(--vermilion);font-weight:700;">${lv.G1.locked_3600} / ${lv.G1.timeout_3600}</td></tr>
                <tr><td><strong>0.5h 起报</strong> (<code>M / B4</code>)</td><td class="mono">${lv.M.mean_welfare_fen.toFixed(2)}</td><td class="mono">${lv.M.locked_total}</td><td class="mono">${lv.M.settled_total}</td><td class="mono">${lv.M.timeout_total}</td><td class="mono">${lv.M.settled_5400}</td><td class="mono">${lv.M.locked_3600} / ${lv.M.timeout_3600}</td></tr>
              </tbody>
            </table>
          </div>

          <div class="alert alert-warn" style="margin-top:10px;">
            <strong>制度边界诚实披露（不暗改历史内核）：</strong>${esc(d3.zero_window_timeout_disclosure)}
          </div>
        </div>

        <div class="grid-2">
          <div class="card">
            <div class="card-title">
              <span>直接对照案例：D3 seed = 5018（G1 1h vs M 0.5h）</span>
              <span class="badge badge-blue">wb_06 & SIMLOT-WS_01</span>
            </div>
            <p style="font-size:12px;color:var(--text-sec);margin-top:0;">${esc(c5018.comparison_note)}</p>
            <div style="font-size:13px;">
              <p style="margin:6px 0;"><strong>1）固定卖价 500 分的局部反事实（18:17:33，剩余 3,897s）：</strong>G1 保证 <code>R = 3,600s</code> 命中 1h 档 500 分；M 因 <code>H=1,800s</code> 使 <code>D=t+600</code> 把 <code>R</code> 压低至 <code>3,297s</code>，跌入 0.5h 档 200 分无法成交。</p>
              <p style="margin:6px 0;"><strong>2）实际卖价演化下的整场结果：</strong>G1 中 <code>ws_01</code> 按 500 分售出，整场总福利 <strong>${c5018.arms.G1.welfare_fen}</strong> 分；M 中 <code>ws_01</code> 改挂 599 分未成并于 18:50:43 撤回自用，整场福利 <strong>${c5018.arms.M.welfare_fen}</strong> 分（差 <strong>-1,380</strong> 分）。</p>
              <p style="margin:6px 0;color:var(--vermilion);"><strong>同场反面边界：</strong>G1 下另一批次 <code>SIMLOT-WS_08</code> 恰逢剩余 3,600s 锁定，<code>D=t</code> 窗口为 0 秒而超时。</p>
            </div>
          </div>

          <div class="card">
            <div class="card-title">
              <span>另一组对照（严格区分）：BASE seed = 3039（2h vs 0.5h）</span>
              <span class="badge badge-muted">不可冒充 1h vs 0.5h 直接对照</span>
            </div>
            <p style="font-size:13px;margin-top:0;">
              在常规环境 <code>BASE</code>（<code>wb_08</code>，21:16:58，<code>SIMLOT-WS_07</code> 剩余 <code>${c3039.remaining_at_t_s}s</code>、卖价 <code>${c3039.ask_price_fen}</code> 分）中，
              <code>B4_2H</code> 与 <code>B4</code> 的 2h 档出价完全相同（<code>${c3039.shared_2h_limit_fen}</code> 分），
              但 <code>H=7,200s</code> 把 <code>D</code> 钉死在 <code>E−7,200</code> 保证满 2h 成交（<code>U = +${c3039.b4_2h_target_u_fen}</code>），
              而 <code>H=1,800s</code> 放宽 <code>D=t+600</code> 把保证时长拉低到 <code>${c3039.b4_guaranteed_R_s}s</code> 错失成交（<code>U = +${c3039.b4_target_u_fen}</code>）。
            </p>
          </div>
        </div>
      `;
    } else {
      bodyHtml = businessShell();
    }

    const root = document.getElementById("research-root");
    root.innerHTML = `
      <div class="section-header">
        <div>
          <h1>${sub === "business" ? "成交更多，平台就能赚得更多吗？" : "不同策略如何改变交易结果？"}</h1>
          <p class="section-sub">
            ${sub === "business" ? "比较基准策略 R 和动态策略 M。平台贡献等于实收手续费减去交割与失败成本。" : "先让一个买家换策略，再让全市场切换。对比收益、未用额度和失败案例。"}
          </p>
        </div>
        <div class="btn-group">
          <button type="button" class="pill-btn ${sub === "personal" ? "active" : ""}" data-res-sub="personal">1. 个人策略与反例</button>
          <button type="button" class="pill-btn ${sub === "d3" ? "active" : ""}" data-res-sub="d3">2. D3 期限边界</button>
          <button type="button" class="pill-btn ${sub === "business" ? "active" : ""}" data-res-sub="business">3. 商业费率压力测试</button>
          <button type="button" class="btn btn-sm" id="btn-res-reset">重置面板</button>
        </div>
      </div>
      ${bodyHtml}
    `;

    root.querySelectorAll("[data-res-sub]").forEach((el) => {
      el.addEventListener("click", () => {
        setMainTab(el.dataset.resSub === "personal" ? "research" : el.dataset.resSub, true);
      });
    });
    const resReset = root.querySelector("#btn-res-reset");
    if (resReset) {
      resReset.addEventListener("click", () => {
        resState.feeBps = 100;
        resState.cOk = 10;
        resState.cFail = 15;
        resState.shockScope = "FIVE_SHOCK_EQ";
        resState.showPersonalTable = false;
        resState.grouping = "settlement";
        renderResearch();
      });
    }
    const togPers = root.querySelector("#btn-toggle-pers-table");
    if (togPers) {
      togPers.addEventListener("click", () => {
        resState.showPersonalTable = !resState.showPersonalTable;
        renderResearch();
      });
    }
    if (sub === "business") bindBusiness(root);
  }

  // ---------- Bootstrap ----------
  async function boot() {
    if (window.__TOKENX_V05_BUNDLE__) {
      BUNDLE = window.__TOKENX_V05_BUNDLE__;
    } else {
      const resp = await fetch("./data/bundle.json");
      if (!resp.ok) throw new Error("Failed to load ./data/bundle.json: " + resp.status);
      BUNDLE = await resp.json();
    }

    document.querySelectorAll(".nav-btn[data-tab]").forEach((btn) => {
      btn.addEventListener("click", () => setMainTab(btn.dataset.tab, true));
    });

    const dialog = document.getElementById("survey-dialog");
    if (dialog) document.querySelector(".nav-link").addEventListener("click", e => {
      e.preventDefault();
      dialog.showModal();
    });
    const initialHash = (window.location.hash || "").replace(/^#/, "");
    setMainTab(initialHash || "workbench", false);
    window.addEventListener("hashchange", () => {
      setMainTab((window.location.hash || "").replace(/^#/, "") || "workbench", false);
    });

    window.__TOKENX_V05_API__ = {
      computeExactFeeMetrics,
      scanScopeLead0to500,
    };

    renderWorkbench();
    renderCalculator();
  }

  boot().catch((err) => {
    const el = document.getElementById("workbench-root");
    if (el) {
      el.innerHTML = `<div class="alert alert-warn"><strong>数据加载失败：</strong>${esc(err.message)}。若在本地直接双击打开，请使用自包含单文件版 <code>offline/tokenx_v05_offline.html</code>。</div>`;
    }
  });
})();
