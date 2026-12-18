// Run: node --test site/tests/*.test.js
const test = require("node:test");
const assert = require("node:assert/strict");
const E = require("../trigger-engine.js");

// 20 Saturdays from 2023-10-07; decision date i knows week i-2.
function sig(occ, chance) {
  const d0 = Date.UTC(2023, 9, 7), wk = (i) => new Date(d0 + i * 7 * 864e5).toISOString().slice(0, 10);
  const n = occ.length;
  const dates = [...Array(n).keys()].map(wk);
  const known = dates.map((_, i) => (i >= 2 ? occ[i - 2] : null));
  return {
    newest_data_week: dates[n - 1],
    decision_dates: dates,
    occupancy: known,
    growth: { flu: known.map(() => 0), covid: known.map(() => 0), rsv: known.map(() => 0), resp: known.map(() => 0) },
    chance: { "90": { "2": chance || dates.map(() => null) } },
    actual: { weeks: dates, occupancy: occ },
  };
}
const plan = (over) => ({ join: "all", minWeeks: 1, surgeMode: "fixed", surgeLine: 90, surgeTop: 10, standDown: { gap: 5, weeks: 2 },
  conditions: [{ signal: "occupancy", op: ">=", value: 86 }], ...over });

//            0   1   2   3   4   5   6   7   8   9  10  11  12  13  14  15
const OCC = [80, 82, 86, 87, 88, 91, 92, 90, 86, 84, 83, 80, 80, 87, 86, 80];

test("fires on lagged data, catches the surge with lead time", () => {
  const r = E.score(sig(OCC), plan());
  // occupancy 86 (week 2) is known at decision 4 -> fires week 4; surge starts week 5
  assert.equal(r.replay.firings[0], 4);
  assert.equal(r.summary.surges, 1);
  assert.equal(r.summary.caught, 1);
  assert.equal(r.surges[0].lead, 1);
});

test("stand-down after N calm weeks, then a later firing is a false alarm", () => {
  const r = E.score(sig(OCC), plan());
  // known 84 at 11, 83 at 12 -> stands down at 12; known 87 at 15 -> fires again
  assert.deepEqual(r.replay.standdowns, [12]);
  assert.deepEqual(r.replay.firings, [4, 15]);
  assert.equal(r.firings[1].pending, true);  // too recent to judge
});

test("minimum duration delays firing; a too-strict rule misses", () => {
  assert.deepEqual(E.score(sig(OCC), plan({ minWeeks: 3 })).replay.firings, [6]);
  const strict = E.score(sig(OCC), plan({ conditions: [{ signal: "occupancy", op: ">=", value: 95 }] }));
  assert.equal(strict.summary.missed, 1);
  assert.equal(strict.summary.firings, 0);
});

test("unknown values never fire; any-of joins", () => {
  const ch = OCC.map((_, i) => (i === 3 ? 70 : null));
  const p = plan({ join: "any", conditions: [{ signal: "chance", threshold: 90, window: 2, op: ">=", value: 50 },
                                             { signal: "occupancy", op: ">=", value: 99 }] });
  const r = E.score(sig(OCC, ch), p);
  assert.deepEqual(r.replay.firings, [3]);
  assert.equal(r.from, E.CHANCE_FROM);
});

test("plans survive the URL", () => {
  const p = plan({ name: "Plan B — élective" });
  assert.deepEqual(E.decode(E.encode(p)), p);
});

test("relative surge line: the state's busiest weeks", () => {
  // 16 weeks; top 10% = the 2 busiest (92, 91) -> line 91
  const s = sig(OCC);
  s.decision_dates = s.decision_dates.map((d) => d);  // dates start 2023-10-07, after HISTORY_FROM
  assert.equal(E.surgeLine(s, plan({ surgeMode: "relative", surgeTop: 10 })), 91);
  const r = E.score(s, plan({ surgeMode: "relative", surgeTop: 10 }));
  assert.equal(r.line, 91);
  assert.equal(r.summary.surges, 1);
  assert.equal(r.surges[0].start, s.actual.weeks[5]);
  // stand-down is relative to the line: below 86 for 2 weeks
  assert.deepEqual(r.replay.standdowns, [12]);  // known 84, 83 at weeks 11-12: below 91 - 5
});

test("a short dip doesn't split a surge", () => {
  const occ = [80, 80, 91, 92, 85, 86, 93, 80, 80, 80, 80, 92, 80, 80];
  const S = E.surges(sig(occ), 90, "2000-01-01");
  assert.equal(S.length, 2);  // weeks 2-6 (dip of 2 weeks), then week 11 after a 4-week gap
  assert.equal(S[0].peak, 93);
});

test("a plan that was on long before a surge is 'already on', not long warning", () => {
  const occ = [86, 86, 86, 86, 86, 86, 86, 86, 86, 86, 86, 86, 86, 86, 91, 80];
  const r = E.score(sig(occ), plan({ conditions: [{ signal: "occupancy", op: ">=", value: 85 }] }));
  assert.equal(r.surges[0].caught, true);
  assert.equal(r.surges[0].alreadyOn, true);
  assert.equal(r.summary.medianLead, null);
});

test("trend condition reads the FluSight horizon and starts scoring with the forecast archive", () => {
  const dates = ["2023-09-23", "2023-09-30", "2023-10-07", "2023-10-14"];
  const sig = { decision_dates: dates, occupancy: [80, 80, 80, 80], growth: {}, chance: {},
    trend: { "1": [null, null, 70, 40], "0": [90, 90, 90, 90] } };
  const plan = { join: "all", minWeeks: 1, standDown: { gap: 0, weeks: 1 },
    conditions: [{ signal: "trend", horizon: 1, op: ">=", value: 60 }] };
  assert.equal(E.scoreStart(plan), E.CHANCE_FROM);
  assert.deepEqual(E.replay(sig, plan, 85).firings, [2]);  // horizon 1 only; before the archive it can't fire
  const sigNoTrend = { ...sig, trend: undefined };
  assert.doesNotThrow(() => E.replay(sigNoTrend, plan, 85));
});

test("level condition compares CDC level codes for the chosen virus", () => {
  const sig = { decision_dates: ["2022-10-01", "2022-10-08", "2022-10-15"], occupancy: [80, 80, 80], growth: {}, chance: {},
    level: { flu: [1, 3, 4], covid: [4, 4, 4] } };
  const plan = { join: "all", minWeeks: 1, standDown: { gap: 0, weeks: 1 },
    conditions: [{ signal: "level", virus: "flu", op: ">=", value: 3 }] };
  assert.equal(E.scoreStart(plan), null);  // levels replay from the start
  assert.deepEqual(E.replay(sig, plan, 85).firings, [1]);
});

test("plans compared over a common period: a forecast plan pushes everyone's start to the archive", () => {
  const beds = { join: "all", minWeeks: 1, standDown: { gap: 0, weeks: 1 }, conditions: [{ signal: "occupancy", op: ">=", value: 85 }] };
  const fc = { ...beds, conditions: [{ signal: "trend", horizon: 1, op: ">=", value: 60 }] };
  assert.equal(E.commonStart([beds]), null);
  assert.equal(E.commonStart([beds, fc]), E.CHANCE_FROM);
  const sig = { decision_dates: ["2023-09-23", "2023-09-30", "2023-10-07"], occupancy: [90, 90, 90], growth: {}, chance: {},
    actual: { weeks: ["2023-09-23", "2023-09-30", "2023-10-07"], occupancy: [90, 90, 90] }, newest_data_week: "2023-10-07" };
  assert.deepEqual(E.replay(sig, beds, 85).firings, [0]);
  assert.deepEqual(E.replay(sig, beds, 85, E.commonStart([beds, fc])).firings, [2]);
  assert.equal(E.score(sig, { ...beds, surgeMode: "fixed", surgeLine: 85 }, "2023-10-01").from, "2023-10-01");
});
