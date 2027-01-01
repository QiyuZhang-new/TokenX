/* TokenX v0.5.2 Pure-Function Expiry Decision Calculator (shared by site/, offline/, and Node unit tests). */
(function (root, factory) {
  "use strict";
  const api = factory();
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.TokenXCalculator = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const EPS = 1e-9;

  function parseField(raw, label, { required = false, allowZero = true } = {}) {
    if (raw === "" || raw === null || raw === undefined) {
      if (required) return { ok: false, value: null, error: `缺少必填项：${label}` };
      return { ok: true, value: null, error: null };
    }
    const str = String(raw).trim();
    if (str === "") {
      if (required) return { ok: false, value: null, error: `缺少必填项：${label}` };
      return { ok: true, value: null, error: null };
    }
    const num = Number(str);
    if (!Number.isFinite(num)) {
      return { ok: false, value: null, error: `${label}必须为有限数字（收到：${str}）` };
    }
    if (num < 0 || (!allowZero && num === 0)) {
      return { ok: false, value: null, error: `${label}不能为负数${allowZero ? "" : "或零"}` };
    }
    return { ok: true, value: num, error: null };
  }

  function roundTo(n, digits = 6) {
    const p = Math.pow(10, digits);
    return Math.round((n + Number.EPSILON) * p) / p;
  }

  function computeSerialTimeline({ ownResetHours, buyExpiryHours, deliveryWaitMin, startDelayHours, workHours, taskDeadlineHours }) {
    const w0 = startDelayHours;
    const w1 = startDelayHours + workHours;
    const dl = taskDeadlineHours != null ? taskDeadlineHours : Math.max(ownResetHours, buyExpiryHours);
    const t0 = w0;
    const t1 = Math.max(t0, Math.min(w1, dl));
    const taskWorkHours = Math.max(0, t1 - t0);

    const ownNaturalHours = Math.max(0, Math.min(w1, ownResetHours) - w0);
    const ownTaskHours = Math.max(0, Math.min(t1, ownResetHours) - t0);

    const deliveryHours = deliveryWaitMin / 60;
    // Partition [t0, t1] into disjoint sub-intervals by boundary points {t0, t1, D, ownReset, buyExpiry}.
    const rawPts = [t0, t1, deliveryHours, ownResetHours, buyExpiryHours]
      .filter((x) => Number.isFinite(x))
      .map((x) => Math.max(t0, Math.min(t1, x)))
      .sort((a, b) => a - b);

    const pts = [];
    for (let i = 0; i < rawPts.length; i += 1) {
      if (pts.length === 0 || rawPts[i] - pts[pts.length - 1] > 1e-12) {
        pts.push(rawPts[i]);
      }
    }

    let ownOnlyHours = 0;
    let buyOnlyHours = 0;
    let bothHours = 0;
    for (let i = 0; i + 1 < pts.length; i += 1) {
      const a = pts[i];
      const b = pts[i + 1];
      const dt = b - a;
      if (dt <= 1e-12) continue;
      const ownOk = b <= ownResetHours + 1e-12;
      const buyOk = a >= deliveryHours - 1e-12 && b <= buyExpiryHours + 1e-12;
      if (ownOk && buyOk) bothHours += dt;
      else if (ownOk) ownOnlyHours += dt;
      else if (buyOk) buyOnlyHours += dt;
    }

    const buyUsableHours = buyOnlyHours + bothHours;
    const totalUsableWithBuyHours = ownOnlyHours + buyOnlyHours + bothHours;
    // Keep the full timeline until AFTER feasibility checks (e.g. 50 min at 6 pp/h = 5 pp).
    return {
      workStartHours: w0,
      workEndHours: w1,
      taskDeadlineHours: dl,
      taskWorkHours: taskWorkHours,
      deliveryHours: deliveryHours,
      ownNaturalHours: ownNaturalHours,
      ownTaskHours: ownTaskHours,
      ownOnlyHours: ownOnlyHours,
      buyOnlyHours: buyOnlyHours,
      bothHours: bothHours,
      buyUsableHours: buyUsableHours,
      totalUsableWithBuyHours: totalUsableWithBuyHours,
    };
  }

  function evaluateSingleSpeed(speed, { ownRemaining, buyQuotaEff, taskNeed, timeline }) {
    if (speed == null) return null;
    // Stage 1A: Without buying
    const noBuyTaskCap = Math.min(ownRemaining, speed * timeline.ownTaskHours);
    const noBuyNatCap = Math.min(ownRemaining, speed * timeline.ownNaturalHours);
    const noBuyCanFinish = taskNeed != null ? noBuyTaskCap + EPS >= taskNeed : null;
    // Under single-task assumption, consumption never exceeds taskNeed
    const noBuyConsumed = taskNeed != null ? Math.min(noBuyTaskCap, taskNeed) : noBuyNatCap;
    const noBuyIdle = Math.max(0, ownRemaining - noBuyConsumed);

    // Stage 1B: With buying (single-person serial timeline; overlapping minutes NEVER used twice)
    const uOwnOnly = Math.min(ownRemaining, speed * timeline.ownOnlyHours);
    const ownLeft = Math.max(0, ownRemaining - uOwnOnly);
    const uBuyOnly = Math.min(buyQuotaEff, speed * timeline.buyOnlyHours);
    const buyLeft = Math.max(0, buyQuotaEff - uBuyOnly);
    const uBoth = Math.min(speed * timeline.bothHours, ownLeft + buyLeft);
    const withBuyMaxDoable = uOwnOnly + uBuyOnly + uBoth;
    const withBuyCanFinish = taskNeed != null ? withBuyMaxDoable + EPS >= taskNeed : null;
    const withBuyConsumed = taskNeed != null ? Math.min(withBuyMaxDoable, taskNeed) : withBuyMaxDoable;
    const withBuyTotalIdle = Math.max(0, ownRemaining + buyQuotaEff - withBuyConsumed);

    return {
      speed: roundTo(speed),
      noBuyMaxDoable: roundTo(noBuyTaskCap),
      noBuyCanFinish,
      noBuyConsumed: roundTo(noBuyConsumed),
      noBuyIdle: roundTo(noBuyIdle),
      withBuyMaxDoable: roundTo(withBuyMaxDoable),
      withBuyCanFinish,
      withBuyConsumed: roundTo(withBuyConsumed),
      withBuyTotalIdle: roundTo(withBuyTotalIdle),
    };
  }

  function evaluateSellerNetRecovery(input) {
    const pSell = parseField(input.sellerPrice, "假设卖价");
    const pSelf = parseField(input.sellerSelfValue, "留作自用机会成本");
    const pFee = parseField(input.sellerFeePct, "假设平台费率");
    const pFric = parseField(input.friction, "交易摩擦");
    const errors = [pSell, pSelf, pFee, pFric].filter((x) => !x.ok).map((x) => x.error);
    if (errors.length > 0) {
      return { ok: false, text: `卖方参数无效：${errors.join("；")}` };
    }
    if (pSell.value == null || pSelf.value == null) {
      return { ok: true, pending: true, text: "待补充卖方假设售价或自用机会成本。" };
    }
    const feePct = pFee.value || 0;
    const fric = pFric.value || 0;
    if (feePct > 100) return { ok: false, text: "费率不能超过 100%。" };
    const priceFen = Math.round(pSell.value * 100);
    const feeBps = Math.round(feePct * 100);
    const feeAmt = Math.floor(priceFen * feeBps / 10000) / 100;
    const netRecovery = priceFen / 100 - feeAmt - fric;
    const netGain = netRecovery - pSelf.value;
    return {
      ok: true,
      pending: false,
      feeAmt: roundTo(feeAmt, 4),
      netRecovery: roundTo(netRecovery, 4),
      netGain: roundTo(netGain, 4),
      shouldSell: netGain > EPS,
      text:
        netGain > EPS
          ? `假设以 ¥${pSell.value.toFixed(2)} 售出，扣假设手续费 ¥${feeAmt.toFixed(2)}（${feePct}%）与摩擦 ¥${fric.toFixed(2)} 后净回收 ¥${netRecovery.toFixed(2)}，高于留作自用价值 ¥${pSelf.value.toFixed(2)}（净增 +¥${netGain.toFixed(2)}）。`
          : `假设以 ¥${pSell.value.toFixed(2)} 售出，扣假设费用与摩擦后净回收 ¥${netRecovery.toFixed(2)}，不高于留作自用价值 ¥${pSelf.value.toFixed(2)}（差 ${netGain >= 0 ? "+" : ""}¥${netGain.toFixed(2)}），此时卖方不应出售。`,
    };
  }

  function evaluateExpiryDecision(input) {
    const contract = input.contract === "FIXED" ? "FIXED" : "WEEKLY";
    const unit = contract === "FIXED" ? "点" : "pp";

    const pOwn = parseField(input.ownRemaining, "自有剩余额度", { required: true });
    const pOwnReset = parseField(input.ownResetHours, "自有距重置时间", { required: true });
    const pBuyQ = parseField(input.buyQuota, "待购包额度");
    const pBuyExp = parseField(input.buyExpiryHours, "待购包到期时间");
    const pWait = parseField(input.deliveryWaitMin, "交割等待上限");
    const pDelay = parseField(input.startDelayHours, "预计开始延迟");
    const pWork = parseField(input.workHours, "实际可工作时长", { required: true });
    const pDeadline = parseField(input.taskDeadlineHours, "任务截止时间");
    const pSlow = parseField(input.slowSpeed, "慢档消耗速度");
    const pFast = parseField(input.fastSpeed, "快档消耗速度");
    const pNeed = parseField(input.taskNeed, "本次唯一任务需求");
    const pAvoid = parseField(input.avoidableCost, "单一替代成本或可避免损失");
    const pBuyPrice = parseField(input.buyPrice, "待购包价格");
    const pFric = parseField(input.friction, "交易/切换摩擦");

    const allParsed = [
      pOwn, pOwnReset, pBuyQ, pBuyExp, pWait, pDelay, pWork, pDeadline, pSlow, pFast, pNeed, pAvoid, pBuyPrice, pFric,
    ];
    const errors = allParsed.filter((x) => !x.ok).map((x) => x.error);

    if (pSlow.ok && pFast.ok && pSlow.value != null && pFast.value != null && pSlow.value > pFast.value + EPS) {
      errors.push(`慢档消耗速度（${pSlow.value} ${unit}/h）不能大于快档消耗速度（${pFast.value} ${unit}/h）`);
    }

    if (errors.length > 0) {
      return {
        contract,
        unit,
        code: "INVALID_INPUT",
        tone: "alert-warn",
        canPromiseSaving: false,
        errors,
        title: "输入参数有误或缺失（未给出购买建议）",
        body: errors.join("；") + "。系统不代填厂商换算率，也不在参数异常时给出节省承诺。",
        timeline: null,
        slow: null,
        fast: null,
        cost: null,
        minSpeedToFinishOwn: null,
        minSpeedToFinishTask: null,
        seller: evaluateSellerNetRecovery(input),
      };
    }

    const ownRemaining = pOwn.value;
    const ownResetHours = pOwnReset.value;
    const buyQuota = pBuyQ.value;
    const buyQuotaEff = buyQuota != null ? buyQuota : 0;
    const buyExpiryHours = pBuyExp.value != null ? pBuyExp.value : ownResetHours;
    const buyExpiryDefaulted = pBuyExp.value == null;
    const deliveryWaitMin = pWait.value != null ? pWait.value : 10;
    const startDelayHours = pDelay.value != null ? pDelay.value : 0;
    const workHours = pWork.value;
    const taskDeadlineHours = pDeadline.value;
    const taskDeadlineDefaulted = pDeadline.value == null;
    const slowSpeed = pSlow.value;
    const fastSpeed = pFast.value;
    const taskNeed = pNeed.value;
    const altChoice = input.altChoice || "ALT_TOOL";
    const avoidableCost = pAvoid.value;
    const buyPrice = pBuyPrice.value;
    const friction = pFric.value != null ? pFric.value : 0;

    const timeline = computeSerialTimeline({
      ownResetHours,
      buyExpiryHours,
      deliveryWaitMin,
      startDelayHours,
      workHours,
      taskDeadlineHours,
    });
    timeline.buyExpiryDefaulted = buyExpiryDefaulted;
    timeline.taskDeadlineDefaulted = taskDeadlineDefaulted;

    const minSpeedToFinishOwn =
      timeline.ownNaturalHours > EPS ? roundTo(ownRemaining / timeline.ownNaturalHours, 4) : null;
    // Capacity is bounded by both quotas, both time windows and their union.
    // A long own window with an empty quota cannot compensate for late delivery.
    const requiredRate = (qty, hours) => qty <= EPS ? 0 : hours > 0 ? qty / hours : Infinity;
    const rate = taskNeed == null || taskNeed > ownRemaining + buyQuotaEff + EPS ? Infinity :
      Math.max(requiredRate(taskNeed, timeline.totalUsableWithBuyHours),
        requiredRate(taskNeed - buyQuotaEff, timeline.ownTaskHours),
        requiredRate(taskNeed - ownRemaining, timeline.buyUsableHours));
    const minSpeedToFinishTask = Number.isFinite(rate) ? rate : null;

    const slow = evaluateSingleSpeed(slowSpeed, { ownRemaining, buyQuotaEff, taskNeed, timeline });
    const fast = evaluateSingleSpeed(fastSpeed, { ownRemaining, buyQuotaEff, taskNeed, timeline });
    const seller = evaluateSellerNetRecovery(input);

    const maxReasonableBid = avoidableCost != null ? roundTo(Math.max(0, avoidableCost - friction), 4) : null;
    const netSaving =
      avoidableCost != null && buyPrice != null ? roundTo(avoidableCost - (buyPrice + friction), 4) : null;
    const cost = {
      avoidableCost,
      buyPrice,
      friction,
      maxReasonableBid,
      netSaving,
    };

    const baseResult = {
      contract,
      unit,
      errors: [],
      timeline,
      slow,
      fast,
      cost,
      minSpeedToFinishOwn,
      minSpeedToFinishTask,
      seller,
    };

    // Priority rules — Stage 1 Feasibility BEFORE Stage 2 Cost!
    if (taskNeed !== null && taskNeed <= EPS) {
      return {
        ...baseResult,
        code: "NO_BUY_ZERO_NEED",
        tone: "alert-ok",
        canPromiseSaving: false,
        title: "无需购买（本次任务需求为 0）",
        body: `当前唯一任务需求为 0 ${unit}，不需要任何额外采购；自有 ${ownRemaining} ${unit} 如无其他用途将在重置时闲置。`,
      };
    }

    if (slow == null && fast == null) {
      const ownThr =
        minSpeedToFinishOwn != null
          ? `用完自有 ${ownRemaining} ${unit} 至少需要 ${minSpeedToFinishOwn.toFixed(2)} ${unit}/小时`
          : "当前自有可用时长为 0，自有额度无法在重置前消耗";
      const taskThr =
        minSpeedToFinishTask != null
          ? `；完成本次 ${taskNeed} ${unit} 任务在总有效时段（${timeline.totalUsableWithBuyHours.toFixed(2)}h）内至少需要 ${minSpeedToFinishTask.toFixed(2)} ${unit}/小时`
          : "";
      return {
        ...baseResult,
        code: "MISSING_SPEED",
        tone: "alert-amber",
        canPromiseSaving: false,
        title: "待补充消耗速度（仅给出临界速度阈值，不承诺购买收益）",
        body: `${ownThr}${taskThr}。系统不代填厂商换算率；请填入你的慢/快两档消耗速度以判断任务可行性。`,
      };
    }

    if (taskNeed == null) {
      return {
        ...baseResult,
        code: "MISSING_TASK_NEED",
        tone: "alert-amber",
        canPromiseSaving: false,
        title: "待补充本次任务需求量（已算出自有可用区间）",
        body: "未填写本次任务需求量，因此仅展示自有额度可用/闲置区间，无法判断是否需要追加购买。",
      };
    }

    if (!slow || !fast) {
      return {
        ...baseResult, code: "SINGLE_SPEED", tone: "alert-amber", canPromiseSaving: false,
        title: "仅能判断已填写的速度档位",
        body: "请补充另一档速度，才能比较两种情形。若速度固定，两档可填写相同的数值。",
      };
    }

    const tiers = [
      slow ? { label: "慢档", res: slow } : null,
      fast ? { label: "快档", res: fast } : null,
    ].filter(Boolean);

    const allOwnFinish = tiers.every((t) => t.res.noBuyCanFinish === true);
    if (allOwnFinish) {
      const idleDesc = tiers.map((t) => `${t.label}预计闲置 ${t.res.noBuyIdle.toFixed(2)} ${unit}`).join("，");
      return {
        ...baseResult,
        code: "NO_BUY_OWN_SUFFICIENT",
        tone: "alert-ok",
        canPromiseSaving: false,
        title: "无需购买（自有额度足以完成本次唯一任务）",
        body: `不购买时各档均可完成 ${taskNeed} ${unit} 任务（唯一任务口径下消耗不超需求；${idleDesc}）。继续自用即可，无需承担额外花费与交割风险。`,
      };
    }

    if (altChoice === "WAIT") {
      const afterReset = Math.max(0, Math.min(timeline.workEndHours, timeline.taskDeadlineHours)
        - Math.max(timeline.workStartHours, ownResetHours));
      const possible = contract === "WEEKLY" && afterReset > EPS &&
        tiers.every(({ res }) => res.noBuyMaxDoable + afterReset * res.speed + EPS >= taskNeed);
      return {
        ...baseResult, code: possible ? "NO_BUY_WAIT" : "WAIT_UNAVAILABLE",
        tone: possible ? "alert-ok" : "alert-amber", canPromiseSaving: false,
        title: possible ? "可考虑等待重置，需确认下周期额度" : "无法保证等待重置后按时完成",
        body: contract === "FIXED" ? "固定点数包到期不会自动补充。请选择其他备选方案。" :
          `重置后还可工作 ${afterReset.toFixed(2)} 小时。` + (possible ?
            "仅当新周期额度足够且持续到任务结束时，两档速度均可完成。请核对重置规则。" :
            "至少一档没有足够时间。请调整工作窗口或比较其他备选方案。"),
      };
    }

    const anyWithBuyFinish = tiers.some((t) => t.res.withBuyCanFinish === true);
    if (!anyWithBuyFinish) {
      const reasons = [];
      if (timeline.taskWorkHours <= EPS) {
        reasons.push("可投入工作时长为 0 或任务截止早于开始时间");
      } else if (timeline.totalUsableWithBuyHours <= EPS) {
        reasons.push("自有与待购包在有效工作时段内均已过期或无可用交集");
      } else {
        if (timeline.buyUsableHours <= EPS && deliveryWaitMin > 0) {
          reasons.push(`交割等待上限（${deliveryWaitMin} 分钟）已超过任务截止/工作窗口，待购包来不及到账使用`);
        }
        if (ownRemaining + buyQuotaEff + EPS < taskNeed) {
          reasons.push(`自有与待购总额度（${roundTo(ownRemaining + buyQuotaEff, 2)} ${unit}）仍低于任务需求（${taskNeed} ${unit}）`);
        }
        const bestCap = Math.max(...tiers.map((t) => t.res.withBuyMaxDoable));
        if (bestCap + EPS < taskNeed) {
          reasons.push(
            `单人串行上限不足：即使按最快档在 ${timeline.totalUsableWithBuyHours.toFixed(2)}h 内也最多完成 ${bestCap.toFixed(2)} ${unit} < 需求 ${taskNeed} ${unit}`
          );
        }
      }
      const needSpeedHint =
        minSpeedToFinishTask != null ? `（若要完成需至少 ${minSpeedToFinishTask.toFixed(2)} ${unit}/h 且总额度充足）` : "";
      return {
        ...baseResult,
        code: "INFEASIBLE_EVEN_WITH_BUY",
        tone: "alert-warn",
        canPromiseSaving: false,
        title: "任务不可完成：即使买入也无法完成本次任务（禁止承诺省钱）",
        body: `${reasons.join("；")}${needSpeedHint}。买入本身不能加快处理速度，也不能使用已过期额度或双计重叠时间，因此不应仅凭价格差购买。`,
      };
    }

    // Check if slow and fast tiers DISAGREE (either on no-buy or on with-buy feasibility!)
    const allBuyFlipsFeasible = tiers.every((t) => t.res.noBuyCanFinish === false && t.res.withBuyCanFinish === true);
    if (!allBuyFlipsFeasible) {
      const splitLines = tiers.map((t) => {
        if (t.res.noBuyCanFinish) {
          return `${t.label}（${t.res.speed} ${unit}/h）：不买即可完成（最多 ${t.res.noBuyMaxDoable.toFixed(2)} ≥ ${taskNeed}，无需买）`;
        }
        if (t.res.withBuyCanFinish) {
          return `${t.label}（${t.res.speed} ${unit}/h）：不买不够（${t.res.noBuyMaxDoable.toFixed(2)}），买入后可完成（最多 ${t.res.withBuyMaxDoable.toFixed(2)} ≥ ${taskNeed}）`;
        }
        return `${t.label}（${t.res.speed} ${unit}/h）：即使买入也无法完成（最多 ${t.res.withBuyMaxDoable.toFixed(2)} < ${taskNeed}）`;
      });
      const costHint =
        maxReasonableBid != null
          ? `仅在「买入后确可完成」的速度情景下，最高合理出价才为 ¥${maxReasonableBid.toFixed(2)}${
              netSaving != null ? `（当前买价+摩擦相对替代方案差 ${netSaving >= 0 ? "+" : ""}¥${netSaving.toFixed(2)}）` : ""
            }。`
          : "若仅在可行档位考虑买入，需先补充单一替代成本才能计算最高合理出价。";
      return {
        ...baseResult,
        code: "CONDITIONAL_SPEED_SPLIT",
        tone: "alert-amber",
        canPromiseSaving: false,
        title: "结论分歧：慢/快两档可行性不同（禁止取平均速度给出无条件购买建议）",
        body: `${splitLines.join("；")}。${costHint}`,
      };
    }

    // Stage 2: ONLY reached when ALL provided speeds flip from infeasible(no-buy) -> feasible(with-buy)!
    if (avoidableCost == null) {
      const thr = buyPrice != null ? `¥${(buyPrice + friction).toFixed(2)}` : "待购包售价 + 交易摩擦";
      return {
        ...baseResult,
        code: "MISSING_VALUE_THRESHOLD",
        tone: "alert-amber",
        canPromiseSaving: false,
        title: "任务买入后可行，但待补充替代成本（给出盈亏平衡阈值）",
        body: `买入后两档均可完成 ${taskNeed} ${unit} 任务；因未填写「单一替代成本或可避免损失」，仅当你确认不买时的可避免成本高于 ${thr} 时才值得考虑购买。`,
      };
    }

    if (buyPrice == null) {
      return {
        ...baseResult,
        code: "FEASIBLE_NEED_PRICE",
        tone: "alert",
        canPromiseSaving: false,
        title: `任务买入后可行 · 最高合理出价 ¥${maxReasonableBid.toFixed(2)}`,
        body: `不重复计入任务损失口径下：不买的单一替代/可避免成本为 ¥${avoidableCost.toFixed(2)}，扣除摩擦 ¥${friction.toFixed(2)} 后，最高合理出价为 ¥${maxReasonableBid.toFixed(2)}（请填入待购包售价进一步比较）。`,
      };
    }

    if (netSaving > EPS) {
      return {
        ...baseResult,
        code: "BUY_SAVES",
        tone: "alert-ok",
        canPromiseSaving: true,
        title: `假设条件下买入可行且净省 ¥${netSaving.toFixed(2)}（最高合理出价 ¥${maxReasonableBid.toFixed(2)}）`,
        body: `两阶段均通过：① 可行性：买入后各档均可完成 ${taskNeed} ${unit}（按所填等待时间估计，买包可用 ${timeline.buyUsableHours.toFixed(2)}h）；② 成本比较（不双计任务损失）：不买成本 ¥${avoidableCost.toFixed(2)} vs 买入总支出 ¥${(buyPrice + friction).toFixed(2)}（售价 ¥${buyPrice.toFixed(2)} + 摩擦 ¥${friction.toFixed(2)}）。前提：现实中存在合规可交割渠道。`,
      };
    }

    if (Math.abs(netSaving) <= EPS) {
      return {
        ...baseResult,
        code: "BUY_BREAKEVEN",
        tone: "alert-amber",
        canPromiseSaving: false,
        title: `刚好持平阈值（买价 ¥${buyPrice.toFixed(2)} = 最高合理出价 ¥${maxReasonableBid.toFixed(2)}，无净节省）`,
        body: `买入总支出（¥${(buyPrice + friction).toFixed(2)}）恰好等于单一替代成本（¥${avoidableCost.toFixed(2)}），无净价格优势；考虑交割不确定性，通常优先选替代工具或官方加购。`,
      };
    }

    return {
      ...baseResult,
      code: "NO_BUY_TOO_EXPENSIVE",
      tone: "alert-warn",
      canPromiseSaving: false,
      title: `无需购买（买入总支出 ¥${(buyPrice + friction).toFixed(2)} 高于替代成本 ¥${avoidableCost.toFixed(2)}）`,
      body: `虽买入后任务可行，但售价高于最高合理出价 ¥${maxReasonableBid.toFixed(2)}（多花 ¥${Math.abs(netSaving).toFixed(2)}），建议直接使用替代工具、官方加购或等待重置。`,
    };
  }

  function getCalcDefault() {
    // Explicit positive default example (feasible on both slow=8 & fast=10 -> net saving ¥4, max bid ¥19)
    return {
      contract: "WEEKLY",
      ownRemaining: "10",
      ownResetHours: "4",
      buyQuota: "15",
      buyExpiryHours: "4",
      deliveryWaitMin: "0",
      startDelayHours: "0",
      workHours: "3",
      taskDeadlineHours: "4",
      slowSpeed: "8",
      fastSpeed: "10",
      taskNeed: "20",
      altChoice: "BUY",
      avoidableCost: "20",
      buyPrice: "15",
      friction: "1",
      sellerPrice: "14",
      sellerSelfValue: "6",
      sellerFeePct: "1",
      tagNote: "示例：买入可行且省 ¥4",
    };
  }

  return {
    evaluateExpiryDecision,
    evaluateSellerNetRecovery,
    computeSerialTimeline,
    getCalcDefault,
  };
});
