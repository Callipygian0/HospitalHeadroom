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
const plan = (over) => ({ join: "all", minWeeks: 1, surgeLine: 90, standDown: { below: 85, weeks: 2 },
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
