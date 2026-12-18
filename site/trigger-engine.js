// Trigger Designer engine: replays a plan over a state's signals and scores it
// against surges. Pure functions, no DOM: shared by the page and its tests.
// Rules (decision log, 2026-12-17, docs/design/trigger-designer.md):
//   conditions (<= 4) joined by "all" or "any"; fires after N weeks in a row;
//   separate stand-down rule; scored against a surge line. The surge line is,
//   by default, each state's own busiest weeks (decision log, 2026-12-17: a
//   fixed 90% line almost never happens statewide); a fixed line is an option.
(function (root) {
  const DAY = 864e5;
  const WINDOW_WEEKS = 4;  // missed surge: no firing in the 4 weeks before; false alarm: no surge within 4 weeks after
  const CHANCE_FROM = "2023-10-01";  // first season with archived CDC flu forecasts
  const HISTORY_FROM = "2022-10-01";
  const MERGE_GAP_WEEKS = 2;
  const FRESH_WEEKS = 8;  // a start more than this before a surge wasn't "for" it: the plan was simply already on  // weeks below the line that still count as the same surge  // the period surges are defined over

  // The occupancy that marks a surge in this state. "relative": the level of the
  // state's busiest top% of weeks since HISTORY_FROM. This uses the whole history,
  // which is fine: it only defines what counted as a surge. Plans never see it.
  function surgeLine(sig, plan) {
    if (plan.surgeMode === "fixed") return plan.surgeLine;
    const v = sig.actual.occupancy.filter((x, i) => x != null && sig.actual.weeks[i] >= HISTORY_FROM).sort((a, b) => b - a);
    if (!v.length) return null;
    return v[Math.max(0, Math.ceil(v.length * plan.surgeTop / 100) - 1)];
  }

  const ts = (iso) => new Date(iso + "T00:00:00Z").getTime();

  // One condition's value on each decision date (null when not known then).
  function series(sig, c) {
    if (c.signal === "occupancy") return sig.occupancy;
    if (c.signal === "growth") return sig.growth[c.virus || "resp"];
    if (c.signal === "chance") return ((sig.chance[String(c.threshold)] || {})[String(c.window)]) || sig.decision_dates.map(() => null);
    if (c.signal === "level") return ((sig.level || {})[c.virus || "flu"]) || sig.decision_dates.map(() => null);
    if (c.signal === "trend") return ((sig.trend || {})[String(c.horizon)]) || sig.decision_dates.map(() => null);
    throw new Error("unknown signal " + c.signal);
  }

  function test(v, c) {
    if (v == null) return false;  // can't act on what wasn't known
    return c.op === "<=" ? v <= c.value : v >= c.value;
  }

  // Scoring starts when every signal the plan uses existed.
  function scoreStart(plan) {
    return plan.conditions.some((c) => c.signal === "chance" || c.signal === "trend") ? CHANCE_FROM : null;
  }

  // `from` (optional, ISO date): start later than the plan's own signals need,
  // so several plans can be compared over the same weeks.
  function startOf(plan, from) {
    const own = scoreStart(plan);
    return from && (!own || from > own) ? from : own;
  }

  function replay(sig, plan, line, from) {
    const dates = sig.decision_dates, n = dates.length;
    const vals = plan.conditions.map((c) => series(sig, c));
    const start = startOf(plan, from);
    const active = new Array(n).fill(false), firings = [], standdowns = [];
    let on = false, streak = 0, calm = 0;
    for (let i = 0; i < n; i++) {
      if (start && dates[i] < start) continue;
      const results = plan.conditions.map((c, k) => test(vals[k][i], c));
      const hit = results.length && (plan.join === "any" ? results.some(Boolean) : results.every(Boolean));
      if (!on) {
        streak = hit ? streak + 1 : 0;
        if (streak >= plan.minWeeks) { on = true; firings.push(i); calm = 0; }
      } else {
        const occ = sig.occupancy[i];
        if (occ != null) calm = occ < line - plan.standDown.gap ? calm + 1 : 0;  // missing data: hold
        if (calm >= plan.standDown.weeks) { on = false; standdowns.push(i); streak = 0; }
      }
      active[i] = on;
    }
    return { active, firings, standdowns };
  }

  // Runs of weeks at or above the surge line in what actually happened.
  function surges(sig, line, from) {
    const w = sig.actual.weeks, o = sig.actual.occupancy, out = [];
    let cur = null;
    for (let i = 0; i < w.length; i++) {
      const up = o[i] != null && o[i] >= line;
      if (up && !cur) cur = { start: w[i], end: w[i], peak: o[i] };
      else if (up) { cur.end = w[i]; cur.peak = Math.max(cur.peak, o[i]); }
      if (!up && cur) { out.push(cur); cur = null; }
    }
    if (cur) out.push(cur);
    // A dip of 1-2 weeks (e.g. the Christmas lull) doesn't end a surge: merge runs that close together.
    const merged = [];
    for (const s of out) {
      const last = merged[merged.length - 1];
      if (last && ts(s.start) - ts(last.end) <= (MERGE_GAP_WEEKS + 1) * 7 * DAY) { last.end = s.end; last.peak = Math.max(last.peak, s.peak); }
      else merged.push({ ...s });
    }
    return merged.filter((s) => s.start >= from);
  }

  function score(sig, plan, commonFrom) {
    const line = surgeLine(sig, plan);
    const r = replay(sig, plan, line, commonFrom);
    const dates = sig.decision_dates;
    const from = startOf(plan, commonFrom) || dates[0];
    // Only surges that start after scoring begins, and whose run-up could be judged.
    const S = line == null ? [] : surges(sig, line, from);
    const lastDate = ts(dates[dates.length - 1]);
    const fireT = r.firings.map((i) => ts(dates[i]));
    const activeAt = (t) => { const i = dates.findIndex((d) => ts(d) === t); return i >= 0 && r.active[i]; };
    const events = S.map((s) => {
      const t = ts(s.start);
      const before = fireT.filter((f) => f <= t && f >= t - WINDOW_WEEKS * 7 * DAY);
      const caught = before.length > 0 || activeAt(t);
      const firedFor = fireT.filter((f) => f <= t).pop();
      const lead = caught && firedFor != null ? Math.round((t - firedFor) / (7 * DAY)) : null;
      const late = !caught ? fireT.find((f) => f > t && f <= ts(s.end)) : null;
      const alreadyOn = caught && lead != null && lead > FRESH_WEEKS;
      return { ...s, caught, lead, alreadyOn, since: alreadyOn ? new Date(firedFor).toISOString().slice(0, 10) : null,
               lateBy: late != null ? Math.round((late - t) / (7 * DAY)) : null };
    });
    const upWeek = new Set(sig.actual.weeks.filter((w, i) => sig.actual.occupancy[i] != null && sig.actual.occupancy[i] >= line));
    const firings = r.firings.map((i) => {
      const t = ts(dates[i]);
      let surge = false, judged = t + WINDOW_WEEKS * 7 * DAY <= ts(sig.newest_data_week);
      for (let k = 0; k <= WINDOW_WEEKS; k++) {
        if (upWeek.has(new Date(t + k * 7 * DAY).toISOString().slice(0, 10))) { surge = true; break; }
      }
      return { date: dates[i], falseAlarm: judged && !surge, pending: !judged && !surge };
    });
    const leads = events.filter((e) => e.lead != null && !e.alreadyOn).map((e) => e.lead).sort((a, b) => a - b);
    let scored = 0, on = 0;
    dates.forEach((d, i) => { if (d >= from && ts(d) <= lastDate) { scored++; if (r.active[i]) on++; } });
    return {
      from, line, replay: r, surges: events, firings,
      summary: {
        surges: events.length,
        caught: events.filter((e) => e.caught).length,
        alreadyOn: events.filter((e) => e.alreadyOn).length,
        missed: events.filter((e) => !e.caught).length,
        falseAlarms: firings.filter((f) => f.falseAlarm).length,
        firings: firings.length,
        medianLead: leads.length ? leads[Math.floor((leads.length - 1) / 2)] : null,
        weeksInEffect: on, weeksScored: scored,
      },
    };
  }

  // Plans travel in the URL: short keys, base64url JSON.
  function encode(plan) {
    const json = JSON.stringify(plan);
    const b64 = typeof btoa === "function" ? btoa(unescape(encodeURIComponent(json))) : Buffer.from(json).toString("base64");
    return b64.replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }
  function decode(s) {
    const b64 = s.replace(/-/g, "+").replace(/_/g, "/");
    const json = typeof atob === "function" ? decodeURIComponent(escape(atob(b64))) : Buffer.from(b64, "base64").toString();
    return JSON.parse(json);
  }

  // Where a set of plans can all be scored from: the latest start any of them needs.
  function commonStart(plans) {
    return plans.map(scoreStart).reduce((a, b) => (b && (!a || b > a) ? b : a), null);
  }

  const api = { commonStart, replay, surges, surgeLine, score, encode, decode, scoreStart, WINDOW_WEEKS, FRESH_WEEKS, CHANCE_FROM, HISTORY_FROM };
  if (typeof module !== "undefined") module.exports = api; else root.TriggerEngine = api;
})(this);
