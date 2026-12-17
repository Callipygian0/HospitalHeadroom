"""Calibration backtest of the M1 flu outlook (decision log entry 11).

Question: when the outlook said "30%", did occupancy pass the threshold about
30% of the time? And does it beat a naive forecast that ignores CDC's flu
forecast?

Design: pseudo-real-time
------------------------
* Forecasts are real-time: every archived CDC FluSight ensemble round, exactly
  as published, used only from its reference date (decision log entry 8).
* Hospital data are today's final values, cut off at the newest week each
  round would have had: two weeks before the round's reference date (the lag
  seen live: on 2026-12-17 the round of 19 Dec had data to 5 Dec).
  Revisions after that week was first published are NOT replayed, because our
  versioned store only begins in December 2026. The default model uses a
  matured week for capacity, so this should matter little, but it is a known
  difference from a true as-of backtest.
* Truth: final occupancy (occupied / staffed beds) in each target week, for
  weeks old enough to have matured.

Scored
------
1. Per-week exceedance P(occupancy > θ) for θ in THRESHOLDS: reliability by
   probability bin, Brier score, and Brier skill against a naive baseline
   (today's occupancy plus the state's own historical k-week wobble in total
   occupancy, ignoring the flu forecast).
2. "Within N weeks": the headline (lower bound) and upper bound against
   "passed the threshold in any week of the window".
3. The 80% band (p10–p90): how often the truth fell inside, below and above.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import date, timedelta
from statistics import NormalDist

import duckdb

from . import config, model, seasonal

log = logging.getLogger(__name__)

DATA_LAG_DAYS = 14  # newest hospital week available to a round = reference_date - 14
MATURE_DAYS = 14  # truth only for target weeks this old relative to the newest data
THRESHOLDS = (0.75, 0.80, 0.85, 0.90, 0.95)
BINS = (0.0, 0.01, 0.05, 0.10, 0.20, 0.40, 0.60, 0.80, 0.95, 0.99, 1.0001)
_N = NormalDist()


def _in_gap(d: date) -> bool:
    return config.VOLUNTARY_GAP[0] <= d <= config.VOLUNTARY_GAP[1]


def _truth_sql() -> str:
    return """
    SELECT geo, target_week,
        max(value) FILTER (metric = 'inpatient_beds_occupied')
        / nullif(max(value) FILTER (metric = 'inpatient_beds'), 0) AS occ
    FROM obs_all GROUP BY ALL HAVING occ IS NOT NULL
    """


def _total_sigma_sql(t0: date) -> str:
    """Per-state sd of k-week changes in TOTAL occupancy (k = 1..4), from data
    up to t0 only: the naive baseline's own uncertainty."""
    return f"""
    WITH w AS (
        SELECT geo, target_week AS wk,
            max(value) FILTER (metric = 'inpatient_beds_occupied')
            / nullif(max(value) FILTER (metric = 'inpatient_beds'), 0) AS o
        FROM obs GROUP BY ALL
    ),
    d AS (
        SELECT geo, wk, max(wk) OVER (PARTITION BY geo) AS last_wk,
            lead(o, 1) OVER g - o AS d1, lead(o, 2) OVER g - o AS d2,
            lead(o, 3) OVER g - o AS d3, lead(o, 4) OVER g - o AS d4
        FROM w WINDOW g AS (PARTITION BY geo ORDER BY wk)
    )
    SELECT geo, stddev(d1), stddev(d2), stddev(d3), stddev(d4) FROM d
    WHERE wk > last_wk - INTERVAL {model.SIGMA_LOOKBACK_WEEKS * 7} DAY
      AND wk + INTERVAL 28 DAY <= last_wk
      AND NOT (wk BETWEEN DATE '{config.VOLUNTARY_GAP[0]}' - INTERVAL 28 DAY AND DATE '{config.VOLUNTARY_GAP[1]}')
    GROUP BY geo
    """


def run(con: duckdb.DuckDBPyConnection, states: tuple[str, ...] = config.STATES, seasonal_calendar: bool = True,
        viruses: tuple[str, ...] = ("flu",), first_round: date | None = None, bias_correct: bool = False,
        stay_model: str = "dynamic") -> dict:
    """`con` holds `obs` (the store) and `fc` (forecasts). Returns the scored rows.

    viruses=model.VIRUSES scores M2. Rows then also carry the independent
    combination (p_ind, lo_ind, hi_ind, p10_ind, p90_ind); p/lo/hi stay the
    'moving together' figures. first_round skips earlier rounds."""
    con.execute("CREATE OR REPLACE TEMP TABLE obs_all AS SELECT * FROM obs WHERE source = 'nhsn'")
    con.execute("ALTER TABLE obs RENAME TO obs_store")
    try:
        truth = {(g, w): o for g, w, o in con.execute(_truth_sql()).fetchall()}
        newest = con.execute("SELECT max(target_week) FROM obs_all").fetchone()[0]
        last_truth = newest - timedelta(days=MATURE_DAYS)
        rounds = [r[0] for r in con.execute(
            "SELECT DISTINCT reference_date FROM fc WHERE source = 'flusight' ORDER BY 1").fetchall()]

        weekly, windows, bands, skipped = [], [], [], []
        for ref in rounds:
            t0 = ref - timedelta(days=DATA_LAG_DAYS)
            if _in_gap(t0) or _in_gap(t0 - timedelta(days=7 * model.CAPACITY_LAG_WEEKS)):
                skipped.append((ref.isoformat(), "inputs in voluntary-reporting gap"))
                continue
            if first_round and ref < first_round:
                continue
            if ref > last_truth:
                skipped.append((ref.isoformat(), "targets not yet matured"))
                continue
            con.execute(
                "CREATE OR REPLACE TEMP VIEW obs AS SELECT source, metric, geo, target_week, "
                f"DATE '1900-01-01' AS issue_date, value, snapshot_id FROM obs_all WHERE target_week <= DATE '{t0}'"
            )
            sig = {r[0]: r[1:] for r in con.execute(_total_sigma_sql(t0)).fetchall()}
            outlook = model.outlook(con, as_of=ref, seasonal_calendar=seasonal_calendar, viruses=viruses,
                                    bias_correct=bias_correct, stay_model=stay_model)
            for geo in states:
                s = outlook.get(geo)
                if not s or not s.weeks or s.occupancy_now is None or s.observed_week != t0:
                    continue
                season = f"{(ref.year if ref.month >= 8 else ref.year - 1)}-{str((ref.year + 1 if ref.month >= 8 else ref.year))[2:]}"
                low_cov = s.reporting_share_matured is not None and s.reporting_share_matured < config.MIN_REPORTING_SHARE
                p10, p50, p90 = s.band(0.1), s.band(0.5), s.band(0.9)
                pe = {th: s.p_exceed(th) for th in THRESHOLDS}
                pi = {th: s.p_exceed(th, independent=True) for th in THRESHOLDS}
                p10i, p90i = s.band(0.1, independent=True), s.band(0.9, independent=True)
                for i, wk in enumerate(s.weeks):
                    y = truth.get((geo, wk))
                    if y is None or wk > last_truth or _in_gap(wk):
                        continue  # gap weeks: e.g. WV "100% full" from 5 of 58 hospitals
                    k = (wk - t0).days // 7
                    sd = (sig.get(geo) or (None,) * 4)[min(k, 4) - 1] or 0.02
                    horizon = (wk - ref).days // 7
                    bands.append({"geo": geo, "ref": ref, "season": season, "horizon": horizon, "month": wk.month,
                                  "y": y, "p10": p10[i], "p50": p50[i], "p90": p90[i], "k": k,
                                  "sigma": s.sigmas[i],
                                  "shift": s.seasonal_shift[i] if s.seasonal_shift else 0.0,
                                  "spread": s.seasonal_spread[i] if s.seasonal_spread else 0.0,
                                  "pos0": seasonal.key(t0)[0], "pos": seasonal.key(wk)[0],
                                  "p10_ind": p10i[i], "p90_ind": p90i[i], "flags": tuple(s.flags)})
                    for th in THRESHOLDS:
                        base = 1 - _N.cdf((th - s.occupancy_now) / max(sd, model.SIGMA_FLOOR))
                        weekly.append({"geo": geo, "ref": ref, "season": season, "horizon": horizon, "thr": th,
                                       "p": pe[th][i], "p_ind": pi[th][i], "base": min(model.P_CEIL, max(model.P_FLOOR, base)),
                                       "y": y > th, "low_coverage": low_cov})
                for n in model.WINDOWS:
                    end = s.window_end(n)
                    idx = [i for i, wk in enumerate(s.weeks) if wk <= end]
                    ys = [truth.get((geo, s.weeks[i])) for i in idx]
                    if not idx or any(v is None for v in ys) or s.weeks[idx[-1]] > last_truth \
                            or any(_in_gap(s.weeks[i]) for i in idx):
                        continue
                    for th in THRESHOLDS:
                        lo, hi = model.within_bounds([pe[th][i] for i in idx])
                        lo_i, hi_i = model.within_bounds([pi[th][i] for i in idx])
                        windows.append({"geo": geo, "ref": ref, "season": season, "n": n, "thr": th,
                                        "lo": lo, "hi": hi, "lo_ind": lo_i, "hi_ind": hi_i,
                                        "y": any(v > th for v in ys)})
            log.info("backtest round %s: t0 %s, %d states", ref, t0, len(outlook))
    finally:
        con.execute("DROP VIEW IF EXISTS obs")
        con.execute("ALTER TABLE obs_store RENAME TO obs")
    return {"weekly": weekly, "windows": windows, "bands": bands, "skipped": skipped,
            "rounds_scored": sorted({r["ref"].isoformat() for r in bands}), "truth_through": last_truth.isoformat()}


# ---------------------------------------------------------------- scoring


def _bin(p: float) -> int:
    for i in range(len(BINS) - 1):
        if BINS[i] <= p < BINS[i + 1]:
            return i
    return len(BINS) - 2


def reliability(rows: list[dict], pkey: str = "p") -> list[dict]:
    acc = defaultdict(lambda: [0, 0.0, 0])
    for r in rows:
        a = acc[_bin(r[pkey])]
        a[0] += 1
        a[1] += r[pkey]
        a[2] += r["y"]
    return [
        {"bin": f"{BINS[i]:.0%}–{min(BINS[i + 1], 1):.0%}", "n": n, "forecast": round(sp / n, 4), "observed": round(sy / n, 4)}
        for i, (n, sp, sy) in sorted(acc.items())
    ]


def brier(rows: list[dict], pkey: str) -> float | None:
    return round(sum((r[pkey] - r["y"]) ** 2 for r in rows) / len(rows), 5) if rows else None


def skill(rows: list[dict]) -> dict:
    b, b0 = brier(rows, "p"), brier(rows, "base")
    return {"n": len(rows), "events": sum(r["y"] for r in rows), "brier": b, "brier_baseline": b0,
            "skill_vs_baseline": round(1 - b / b0, 3) if b0 else None}


def band_coverage(rows: list[dict]) -> dict:
    n = len(rows)
    if not n:
        return {"n": 0}
    return {
        "n": n,
        "inside_80": round(sum(r["p10"] <= r["y"] <= r["p90"] for r in rows) / n, 3),
        "below_p10": round(sum(r["y"] < r["p10"] for r in rows) / n, 3),
        "above_p90": round(sum(r["y"] > r["p90"] for r in rows) / n, 3),
        "median_error_pt": round(100 * sorted(r["y"] - r["p50"] for r in rows)[n // 2], 2),
    }


def window_summary(rows: list[dict]) -> dict:
    n = len(rows)
    if not n:
        return {"n": 0}
    return {"n": n, "events": sum(r["y"] for r in rows),
            "mean_lower": round(sum(r["lo"] for r in rows) / n, 4),
            "mean_upper": round(sum(r["hi"] for r in rows) / n, 4),
            "observed": round(sum(r["y"] for r in rows) / n, 4),
            "brier_lower": brier(rows, "lo"), "brier_upper": brier(rows, "hi")}


def summarise(res: dict) -> dict:
    W, X, B = res["weekly"], res["windows"], res["bands"]
    by = lambda rows, key: {str(k): [r for r in rows if r[key] == k] for k in sorted({r[key] for r in rows})}  # noqa: E731
    return {
        "design": "pseudo-real-time: archived FluSight rounds; final NHSN data cut off 14 days before each reference date",
        "rounds_scored": len(res["rounds_scored"]),
        "first_round": res["rounds_scored"][0] if res["rounds_scored"] else None,
        "last_round": res["rounds_scored"][-1] if res["rounds_scored"] else None,
        "truth_through": res["truth_through"],
        "rounds_skipped": res["skipped"],
        "weekly": {
            "all": skill(W),
            "reliability": reliability(W),
            "reliability_baseline": reliability(W, "base"),
            "by_threshold": {k: skill(v) for k, v in by(W, "thr").items()},
            "by_horizon": {k: skill(v) for k, v in by(W, "horizon").items()},
            "by_season": {k: skill(v) for k, v in by(W, "season").items()},
            "low_coverage": skill([r for r in W if r["low_coverage"]]),
        },
        "windows": {
            "by_n": {k: window_summary(v) for k, v in by(X, "n").items()},
            "reliability_lower_2wk": reliability([r for r in X if r["n"] == 2], "lo"),
            "reliability_upper_2wk": reliability([r for r in X if r["n"] == 2], "hi"),
        },
        "band": {
            "all": band_coverage(B),
            "by_horizon": {k: band_coverage(v) for k, v in by(B, "horizon").items()},
            "by_month": {k: band_coverage(v) for k, v in by(B, "month").items()},
            "by_season": {k: band_coverage(v) for k, v in by(B, "season").items()},
        },
    }
