#!/usr/bin/env node
/**
 * TokenX v0.5.1 "我能用完吗？" Calculator Pure-Function Unit Tests.
 * Covers all mandatory positive, negative, boundary, serial-timeline, and split-speed cases.
 */

import assert from "node:assert/strict";
import calcMod from "../../web/v05_src/calculator.js";

const { evaluateExpiryDecision, evaluateSellerNetRecovery } = calcMod;

let passed = 0;
function test(name, fn) {
  fn();
  passed += 1;
  console.log(`[PASS] ${name}`);
}

// 1. Original v0.5 default bug (MUST NOT promise ¥4 saving!):
// own=30 pp, need=35 pp, work=3.5h, fast=8 pp/h -> max serial output is 28 pp < 35 pp.
test("1. original default bug: own=30, need=35, work=3.5h, fast=8 -> max 28 < 35 (infeasible, NO saving)", () => {
  const r = evaluateExpiryDecision({
    contract: "WEEKLY",
    ownRemaining: "30",
    ownResetHours: "4",
    buyQuota: "30",
    buyExpiryHours: "4",
    deliveryWaitMin: "10",
    startDelayHours: "0.25",
    workHours: "3.5",
    taskDeadlineHours: "4",
    slowSpeed: "4",
    fastSpeed: "8",
    taskNeed: "35",
    altChoice: "ALT_TOOL",
    avoidableCost: "20",
    buyPrice: "15",
    friction: "1",
  });
  assert.equal(r.code, "INFEASIBLE_EVEN_WITH_BUY");
  assert.equal(r.canPromiseSaving, false);
  assert.equal(r.fast.withBuyMaxDoable, 28);
  assert.equal(r.slow.withBuyMaxDoable, 14);
  assert.equal(r.fast.withBuyCanFinish, false);
  assert.ok(!r.title.includes("节省"));
});

// 2a. Zero work hours -> infeasible, never promise saving
test("2a. workHours=0 -> cannot promise saving", () => {
  const r = evaluateExpiryDecision({
    contract: "WEEKLY",
    ownRemaining: "10",
    ownResetHours: "4",
    buyQuota: "30",
    buyExpiryHours: "4",
    deliveryWaitMin: "0",
    startDelayHours: "0",
    workHours: "0",
    taskDeadlineHours: "4",
    slowSpeed: "8",
    fastSpeed: "10",
    taskNeed: "20",
    altChoice: "BUY",
    avoidableCost: "20",
    buyPrice: "10",
    friction: "1",
  });
  assert.equal(r.code, "INFEASIBLE_EVEN_WITH_BUY");
  assert.equal(r.canPromiseSaving, false);
  assert.equal(r.fast.withBuyMaxDoable, 0);
});

// 2b. Both packs have zero usable time (startDelay >= expiry) -> infeasible
test("2b. both packs expired before startDelay -> cannot promise saving", () => {
  const r = evaluateExpiryDecision({
    contract: "WEEKLY",
    ownRemaining: "10",
    ownResetHours: "1",
    buyQuota: "30",
    buyExpiryHours: "1",
    deliveryWaitMin: "0",
    startDelayHours: "1.5",
    workHours: "3",
    taskDeadlineHours: "5",
    slowSpeed: "8",
    fastSpeed: "10",
    taskNeed: "20",
    altChoice: "BUY",
    avoidableCost: "20",
    buyPrice: "10",
    friction: "1",
  });
  assert.equal(r.code, "INFEASIBLE_EVEN_WITH_BUY");
  assert.equal(r.canPromiseSaving, false);
  assert.equal(r.timeline.totalUsableWithBuyHours, 0);
});

// 2c. Task deadline 6 min (0.1h), delivery wait 10 min, own insufficient -> bought pack arrives AFTER deadline!
test("2c. task deadline 6 min < delivery wait 10 min, own insufficient -> infeasible, no saving", () => {
  const r = evaluateExpiryDecision({
    contract: "WEEKLY",
    ownRemaining: "0.5",
    ownResetHours: "4",
    buyQuota: "30",
    buyExpiryHours: "4",
    deliveryWaitMin: "10",
    startDelayHours: "0",
    workHours: "2",
    taskDeadlineHours: "0.1",
    slowSpeed: "10",
    fastSpeed: "10",
    taskNeed: "2",
    altChoice: "BUY",
    avoidableCost: "20",
    buyPrice: "5",
    friction: "1",
  });
  assert.equal(r.code, "INFEASIBLE_EVEN_WITH_BUY");
  assert.equal(r.canPromiseSaving, false);
  assert.equal(r.timeline.buyUsableHours, 0);
  assert.ok(r.fast.withBuyMaxDoable <= 0.5 + 1e-9);
});

// 3. Single-task assumption: own=30 pp, taskNeed=1 pp, ample time -> consumed 1, idle 29, no buy
test("3. own=30 pp, single task=1 pp -> idle 29 pp, no buy", () => {
  const r = evaluateExpiryDecision({
    contract: "WEEKLY",
    ownRemaining: "30",
    ownResetHours: "10",
    buyQuota: "30",
    buyExpiryHours: "10",
    deliveryWaitMin: "10",
    startDelayHours: "0",
    workHours: "8",
    taskDeadlineHours: "10",
    slowSpeed: "5",
    fastSpeed: "8",
    taskNeed: "1",
    altChoice: "ALT_TOOL",
    avoidableCost: "20",
    buyPrice: "15",
    friction: "1",
  });
  assert.equal(r.code, "NO_BUY_OWN_SUFFICIENT");
  assert.equal(r.canPromiseSaving, false);
  assert.equal(r.slow.noBuyConsumed, 1);
  assert.equal(r.slow.noBuyIdle, 29);
  assert.equal(r.fast.noBuyConsumed, 1);
  assert.equal(r.fast.noBuyIdle, 29);
});

// 4. Positive case: own=10, need=20, buy=15, wait=0, work=3h, reset=buyExp=4h, speeds 8/10, buyPrice=15, fric=1, avoid=20
// Both tiers feasible after buy -> net saving 4 CNY, max reasonable bid 19 CNY
test("4. positive case: both slow(8) & fast(10) feasible after buy -> save ¥4, max bid ¥19", () => {
  const r = evaluateExpiryDecision({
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
  });
  assert.equal(r.code, "BUY_SAVES");
  assert.equal(r.canPromiseSaving, true);
  assert.equal(r.slow.noBuyCanFinish, false);
  assert.equal(r.slow.withBuyCanFinish, true);
  assert.equal(r.fast.noBuyCanFinish, false);
  assert.equal(r.fast.withBuyCanFinish, true);
  assert.equal(r.cost.netSaving, 4);
  assert.equal(r.cost.maxReasonableBid, 19);
});

// 5. Same positive case with slow=4 -> ONLY fast tier can finish (never average slow+fast!)
test("5. split-speed case: slow=4 infeasible (12 < 20), fast=10 feasible -> conditional split", () => {
  const r = evaluateExpiryDecision({
    contract: "WEEKLY",
    ownRemaining: "10",
    ownResetHours: "4",
    buyQuota: "15",
    buyExpiryHours: "4",
    deliveryWaitMin: "0",
    startDelayHours: "0",
    workHours: "3",
    taskDeadlineHours: "4",
    slowSpeed: "4",
    fastSpeed: "10",
    taskNeed: "20",
    altChoice: "BUY",
    avoidableCost: "20",
    buyPrice: "15",
    friction: "1",
  });
  assert.equal(r.code, "CONDITIONAL_SPEED_SPLIT");
  assert.equal(r.canPromiseSaving, false);
  assert.equal(r.slow.withBuyMaxDoable, 12);
  assert.equal(r.slow.withBuyCanFinish, false);
  assert.equal(r.fast.withBuyCanFinish, true);
  assert.equal(r.cost.maxReasonableBid, 19);
});

// 6. Pre-delivery own use + different pack expiries + overlapping minutes NOT double-counted
test("6. serial timeline: pre-delivery own use + staggered expiries (own 2h, buy 4h, wait 30m, work 3h)", () => {
  // Work [0, 3], D=0.5h, ownReset=2h, buyExp=4h:
  // [0, 0.5]: own only (0.5h -> 5 pp)
  // [0.5, 2.0]: both (1.5h -> 15 pp serial max)
  // [2.0, 3.0]: buy only (1.0h -> 10 pp)
  // With own=10, buy=15, v=10:
  //   own_only uses 5 (own left 5), buy_only uses 10 (buy left 5), both window cap 15 absorbs 5+5=10 -> total 25!
  //   With own=20, buy=20, v=10: serial cap over 3h is STILL 30 (NOT 40!).
  const r1 = evaluateExpiryDecision({
    contract: "WEEKLY",
    ownRemaining: "10",
    ownResetHours: "2",
    buyQuota: "15",
    buyExpiryHours: "4",
    deliveryWaitMin: "30",
    startDelayHours: "0",
    workHours: "3",
    taskDeadlineHours: "4",
    slowSpeed: "10",
    fastSpeed: "10",
    taskNeed: "25",
    altChoice: "BUY",
    avoidableCost: "30",
    buyPrice: "15",
    friction: "1",
  });
  assert.equal(r1.timeline.ownOnlyHours, 0.5);
  assert.equal(r1.timeline.bothHours, 1.5);
  assert.equal(r1.timeline.buyOnlyHours, 1.0);
  assert.equal(r1.fast.withBuyMaxDoable, 25);
  assert.equal(r1.code, "BUY_SAVES");

  const r2 = evaluateExpiryDecision({
    contract: "WEEKLY",
    ownRemaining: "20",
    ownResetHours: "2",
    buyQuota: "20",
    buyExpiryHours: "4",
    deliveryWaitMin: "30",
    startDelayHours: "0",
    workHours: "3",
    taskDeadlineHours: "4",
    slowSpeed: "10",
    fastSpeed: "10",
    taskNeed: "35",
    altChoice: "BUY",
    avoidableCost: "30",
    buyPrice: "15",
    friction: "1",
  });
  assert.equal(r2.fast.withBuyMaxDoable, 30);
  assert.equal(r2.code, "INFEASIBLE_EVEN_WITH_BUY");
});

// 7. Boundary equality: buyPrice == maxReasonableBid (19 == 19), zero need, missing speeds, FIXED contract, invalid inputs
test("7. exact threshold equality, zero need, missing speed, FIXED contract, and invalid inputs", () => {
  const eq = evaluateExpiryDecision({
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
    buyPrice: "19",
    friction: "1",
  });
  assert.equal(eq.code, "BUY_BREAKEVEN");
  assert.equal(eq.canPromiseSaving, false);
  assert.equal(eq.cost.netSaving, 0);

  const zeroNeed = evaluateExpiryDecision({
    contract: "FIXED",
    ownRemaining: "6000",
    ownResetHours: "6",
    buyQuota: "6000",
    buyExpiryHours: "6",
    deliveryWaitMin: "10",
    startDelayHours: "0",
    workHours: "4",
    taskDeadlineHours: "6",
    slowSpeed: "1000",
    fastSpeed: "1500",
    taskNeed: "0",
    altChoice: "BUY",
    avoidableCost: "15",
    buyPrice: "9",
    friction: "1",
  });
  assert.equal(zeroNeed.code, "NO_BUY_ZERO_NEED");
  assert.equal(zeroNeed.unit, "点");
  assert.equal(zeroNeed.slow.noBuyIdle, 6000);

  const noSpeed = evaluateExpiryDecision({
    contract: "WEEKLY",
    ownRemaining: "30",
    ownResetHours: "4",
    buyQuota: "30",
    buyExpiryHours: "4",
    deliveryWaitMin: "10",
    startDelayHours: "0",
    workHours: "3",
    taskDeadlineHours: "4",
    slowSpeed: "",
    fastSpeed: "",
    taskNeed: "35",
    altChoice: "BUY",
    avoidableCost: "",
    buyPrice: "15",
    friction: "1",
  });
  assert.equal(noSpeed.code, "MISSING_SPEED");
  assert.equal(noSpeed.canPromiseSaving, false);
  assert.ok(noSpeed.minSpeedToFinishOwn > 9.9 && noSpeed.minSpeedToFinishOwn < 10.1);

  const reversed = evaluateExpiryDecision({
    contract: "WEEKLY",
    ownRemaining: "10",
    ownResetHours: "4",
    buyQuota: "15",
    buyExpiryHours: "4",
    deliveryWaitMin: "0",
    startDelayHours: "0",
    workHours: "3",
    taskDeadlineHours: "4",
    slowSpeed: "12",
    fastSpeed: "8",
    taskNeed: "20",
    altChoice: "BUY",
    avoidableCost: "20",
    buyPrice: "15",
    friction: "1",
  });
  assert.equal(reversed.code, "INVALID_INPUT");
  assert.equal(reversed.canPromiseSaving, false);

  const neg = evaluateExpiryDecision({
    contract: "WEEKLY",
    ownRemaining: "-5",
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
  });
  assert.equal(neg.code, "INVALID_INPUT");
  assert.equal(neg.canPromiseSaving, false);
});

console.log(`All ${passed} v0.5.1 calculator tests passed!`);
