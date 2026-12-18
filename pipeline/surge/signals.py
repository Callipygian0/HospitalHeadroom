"""Trigger Designer signals: for every state and decision week, what a
planner could have known at the time (pseudo-real-time), plus what then
happened. The browser replays users' rules on these files.

Pseudo-real-time (decision log, 2026-12-17): on decision date d (a Saturday),
hospital data is known up to d - 14 days and forecasts as published by d, but
values are today's settled figures, not the first-published ones. True vintages
(Delphi) replace this once the API key is in place.

data/signals/<XX>.json:
    decision_dates      Saturdays from SIGNALS_START
    known_week          newest hospital week known on each date (d - 14)
    occupancy           occupancy in that week
    growth.{flu,covid,rsv,resp}   admissions change on the week before (ratio - 1)
    chance              {"<threshold %>": {"1"|"2"|"3": [lower-bound % or null]}}
                        Headroom's "at least" chance of passing the threshold within
                        N weeks, as the site would have shown it; null when no
                        CDC flu forecast was published (before Oct 2023, summers)
    level.{flu,covid,rsv}   CDC admission level in the known week, 0 = Very Low ..
                        4 = Very High, from CDC's rate and CDC's cut-offs (levels.py)
    trend               {"0"|"1"|"2"|"3": [% or null]} CDC FluSight ensemble's chance that
                        the state's weekly flu admission rate rises ("increase" or
                        "large increase") from the last reported week to N weeks after
                        the decision date; from the round published that week
    actual.weeks / actual.occupancy   what happened, for scoring surges
Weeks in the voluntary-reporting gap (May-Nov 2024) are null throughout.
"""

from __future__ import annotations

import json
import logging
from datetime import date, timedelta
from pathlib import Path

import duckdb

from . import config, levels, model

log = logging.getLogger(__name__)

SIGNALS_START = date(2022, 10, 1)
DATA_LAG_DAYS = 14
CHANCE_THRESHOLDS = [round(0.70 + 0.01 * i, 2) for i in range(31)]  # 70%..100%, the site's slider
VIRUS_ADM = {"flu": "flu_admissions", "covid": "covid_admissions", "rsv": "rsv_admissions"}


def _in_gap(d: date) -> bool:
    return config.VOLUNTARY_GAP[0] <= d <= config.VOLUNTARY_GAP[1]


def _saturdays(start: date, end: date) -> list[date]:
    d = start + timedelta(days=(5 - start.weekday()) % 7)
    out = []
    while d <= end:
        out.append(d)
        d += timedelta(days=7)
    return out


def _weekly(con: duckdb.DuckDBPyConnection) -> dict[tuple[str, date], dict]:
    rows = con.execute("""
        SELECT geo, target_week,
            max(value) FILTER (metric = 'inpatient_beds_occupied') / nullif(max(value) FILTER (metric = 'inpatient_beds'), 0),
            max(value) FILTER (metric = 'flu_admissions'),
            max(value) FILTER (metric = 'covid_admissions'),
            max(value) FILTER (metric = 'rsv_admissions'),
            max(value) FILTER (metric = 'flu_admission_rate'),
            max(value) FILTER (metric = 'covid_admission_rate'),
            max(value) FILTER (metric = 'rsv_admission_rate')
        FROM obs_all GROUP BY ALL
    """).fetchall()
    # More beds occupied than staffed is a reporting error (e.g. DE, Dec 2022 at 114%): treat as unknown.
    return {(g, w): {"occ": o if o is None or o <= 1.0 else None, "flu": f, "covid": c, "rsv": r,
                     "rate": {"flu": rf, "covid": rc, "rsv": rr}}
            for g, w, o, f, c, r, rf, rc, rr in rows}


def _growth(now: dict | None, prev: dict | None, key: str) -> float | None:
    if not now or not prev:
        return None
    if key == "resp":
        a = sum(now.get(k) or 0 for k in VIRUS_ADM)
        b = sum(prev.get(k) or 0 for k in VIRUS_ADM)
    else:
        a, b = now.get(key), prev.get(key)
    if a is None or not b:
        return None
    return a / b - 1


def _chances(con: duckdb.DuckDBPyConnection, ref: date) -> dict[str, dict]:
    """Headroom's window chances per state for forecast round `ref`, from data up to ref - lag."""
    t0 = ref - timedelta(days=DATA_LAG_DAYS)
    con.execute(
        "CREATE OR REPLACE TEMP VIEW obs AS SELECT source, metric, geo, target_week, "
        f"DATE '1900-01-01' AS issue_date, value, snapshot_id FROM obs_all WHERE target_week <= DATE '{t0}'"
    )
    out = {}
    for geo, s in model.outlook(con, as_of=ref).items():
        if not s.weeks or s.occupancy_now is None:
            continue
        pe = {th: s.p_exceed(th) for th in CHANCE_THRESHOLDS}
        out[geo] = {}
        for n in model.WINDOWS:
            end = s.window_end(n)
            idx = [i for i, wk in enumerate(s.weeks) if wk <= end]
            if idx:
                out[geo][n] = {th: model.within_bounds([pe[th][i] for i in idx])[0] for th in CHANCE_THRESHOLDS}
    return out


TREND_HORIZONS = (0, 1, 2, 3)


def _trends(con: duckdb.DuckDBPyConnection) -> dict[tuple[str, date, int], float]:
    """P(rate rises) per (geo, FluSight round, horizon). Empty if fct is absent."""
    if not con.execute("SELECT count(*) FROM duckdb_tables() WHERE table_name = 'fct'").fetchone()[0]:
        return {}
    rows = con.execute("""
        SELECT geo, reference_date, horizon, sum(value) FILTER (category IN ('increase', 'large_increase'))
        FROM fct WHERE source = 'flusight' GROUP BY ALL
    """).fetchall()
    return {(g, r, h): min(1.0, max(0.0, p)) for g, r, h, p in rows if p is not None}


def build(con: duckdb.DuckDBPyConnection, out: Path, today: date, states: tuple[str, ...] | None = None) -> int:
    """Write data/signals/<XX>.json for every state (and US). `con` holds obs and fc."""
    states = states or (*config.STATES, "US")
    con.execute("CREATE OR REPLACE TEMP TABLE obs_all AS SELECT * FROM obs WHERE source = 'nhsn'")
    con.execute("ALTER TABLE obs RENAME TO obs_store")
    try:
        weekly = _weekly(con)
        newest = max(w for _, w in weekly)
        dates = _saturdays(SIGNALS_START, today)
        rounds = {r[0] for r in con.execute(
            "SELECT DISTINCT reference_date FROM fc WHERE source = 'flusight'").fetchall()}
        chance = {}
        for d in dates:
            t0 = d - timedelta(days=DATA_LAG_DAYS)
            if d in rounds and not _in_gap(t0) and not _in_gap(t0 - timedelta(days=7 * model.CAPACITY_LAG_WEEKS)):
                chance[d] = _chances(con, d)
        trend = _trends(con)
        log.info("signals: %d decision dates, %d with forecasts, %d trend values", len(dates), len(chance), len(trend))
    finally:
        con.execute("DROP VIEW IF EXISTS obs")
        con.execute("ALTER TABLE obs_store RENAME TO obs")

    def pct(x):
        return None if x is None else round(100 * x, 1)

    cuts = levels.thresholds()
    out.mkdir(parents=True, exist_ok=True)
    actual_weeks = [w for w in sorted({w for _, w in weekly}) if w >= SIGNALS_START - timedelta(days=28)]
    for geo in states:
        known = [d - timedelta(days=DATA_LAG_DAYS) for d in dates]
        rows = [None if _in_gap(k) else weekly.get((geo, k)) for k in known]
        prev = [None if _in_gap(k - timedelta(days=7)) else weekly.get((geo, k - timedelta(days=7))) for k in known]
        doc = {
            "geo": geo,
            "replay": "pseudo-real-time: data as it would have been available (hospital data 14 days behind, "
                      "forecasts as published), using later-corrected figures",
            "newest_data_week": newest.isoformat(),
            "decision_dates": [d.isoformat() for d in dates],
            "known_week": [k.isoformat() for k in known],
            "occupancy": [pct(r and r["occ"]) for r in rows],
            "growth": {v: [pct(_growth(r, p, v)) for r, p in zip(rows, prev, strict=True)] for v in (*VIRUS_ADM, "resp")},
            "chance": {
                str(round(100 * th)): {
                    str(n): [pct(chance[d][geo][n][th]) if d in chance and n in chance[d].get(geo, {}) else None
                             for d in dates]
                    for n in model.WINDOWS
                }
                for th in CHANCE_THRESHOLDS
            },
            "level": {v: [levels.level(((r or {}).get("rate") or {}).get(v), cuts.get((v, geo))) for r in rows]
                      for v in levels.VIRUSES},
            "trend": {str(h): [pct(trend.get((geo, d, h))) for d in dates] for h in TREND_HORIZONS},
            "actual": {
                "weeks": [w.isoformat() for w in actual_weeks],
                "occupancy": [None if _in_gap(w) else pct((weekly.get((geo, w)) or {}).get("occ")) for w in actual_weeks],
            },
        }
        (out / f"{geo}.json").write_text(json.dumps(doc, separators=(",", ":")))
    return len(states)
