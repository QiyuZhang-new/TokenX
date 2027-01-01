/* Compare timeline output to an integer min-cut bound in unit-minutes.
   In these tests, one hour times one pp/h is 60 unit-minutes. */
import assert from "node:assert/strict";
import api from "../../web/v05_src/calculator.js";
const def=api.getCalcDefault();
let state=20270102;
function draw(k){state=(Math.imul(1664525,state)+1013904223)>>>0;return Math.floor(state*k/4294967296)}
const one=(own,quantity,reset,expiry,delay,work,deadline,wait,speed,need)=>{
 const end=Math.min(delay+work,deadline);
 const a=Math.max(0,Math.min(end,reset)-delay);
 const b=Math.max(0,Math.min(end,expiry)-Math.max(delay,wait));
 const both=Math.max(0,Math.min(reset,end,expiry)-Math.max(delay,wait));
 const cap=Math.min((own+quantity)*60,own*60+speed*b,quantity*60+speed*a,speed*(a+b-both));
 const hit=cap>=60*need,alone=Math.min(60*own,speed*a)>=60*need;
 const x=api.evaluateExpiryDecision({...def,ownRemaining:own,buyQuota:quantity,ownResetHours:reset/60,buyExpiryHours:expiry/60,startDelayHours:delay/60,workHours:work/60,taskDeadlineHours:deadline/60,deliveryWaitMin:wait,slowSpeed:speed,fastSpeed:speed,taskNeed:need});
 const gap=x.fast.withBuyMaxDoable-cap/60;
 return {mismatch:hit!==x.fast.withBuyCanFinish||alone!==x.fast.noBuyCanFinish,cap:cap/60,reported:x.fast.withBuyMaxDoable,err:gap,exactEqual:cap===need*60,flag:x.code};
};
const c={n:0,disagreement:0,awayFromEquality:0,worst:0};
for(let i=0;i<50000;i++){
 const r=one(draw(31),1+draw(35),draw(61)*6,draw(61)*6,draw(11)*6,draw(51)*6,draw(61)*6,draw(121),draw(30)+1,draw(40)+1);
 c.n++; c.worst=Math.max(c.worst,Math.abs(r.err));if(r.mismatch){c.disagreement++;if(!r.exactEqual)c.awayFromEquality++}
}
const eq={n:0,wrong:0};
for(let wait=0;wait<60;wait++)for(let speed=1;speed<=60;speed++){
 if(((60-wait)*speed)%60!==0)continue;
 const r=one(0,60,60,60,0,60,60,wait,speed,(60-wait)*speed/60);
 eq.n++;if(r.mismatch)eq.wrong++;
}
assert.equal(c.disagreement,0);
assert.ok(c.worst<0.000001);
assert.equal(eq.wrong,0);
const check = extra => api.evaluateExpiryDecision({...def,...extra});
const edge = check({ownRemaining:0,workHours:1,deliveryWaitMin:10,slowSpeed:6,fastSpeed:6,taskNeed:5});
assert.equal(edge.code,"BUY_SAVES");
assert.equal(edge.minSpeedToFinishTask,6);
assert.equal(check({taskNeed:30}).minSpeedToFinishTask,null);
assert.equal(check({ownRemaining:0,workHours:1,deliveryWaitMin:60}).minSpeedToFinishTask,null);
assert.equal(check({taskDeadlineHours:1,altChoice:"WAIT"}).code,"WAIT_UNAVAILABLE");
assert.equal(check({contract:"FIXED",altChoice:"WAIT"}).code,"WAIT_UNAVAILABLE");
assert.equal(check({workHours:6,taskDeadlineHours:6,altChoice:"WAIT"}).code,"NO_BUY_WAIT");
assert.equal(check({slowSpeed:""}).canPromiseSaving,false);
assert.equal(check({fastSpeed:""}).code,"SINGLE_SPEED");
assert.equal(check({sellerPrice:9.19,sellerFeePct:1}).seller.feeAmt,0.09);
console.log("PASS 50,000 serial windows, 360 exact boundaries, wait, single tier, fees and thresholds");
