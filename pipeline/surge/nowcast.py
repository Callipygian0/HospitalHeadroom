"""Track record of the experimental latest-data capacity estimate (decision log 6a).

Each CDC preliminary release gives a newest week whose bed count is
incomplete: hospitals keep reporting for weeks afterwards. The experimental
switch scales that count up (model.scaled_capacity). Because the store keeps
every version of the data, we can replay each release *as it was known then*,
take the estimate it would have produced, and compare it with what the final
release says about that week once the week has matured.

Three guesses of the same quantity, the newest week's matured bed count, are
scored side by side so the experimental one has something to beat:

    scaled   newest week's beds, scaled for hospitals not yet reporting (experimental)
    raw      newest week's beds as first reported (what a naive tool would use)
    lagged   beds from the week two weeks earlier (the default map's choice)

Each (state, week) is scored once, from the first release that showed that
week, because that is the estimate visitors saw first.
"""

from __future__ import annotations

from datetime import date
from statistics import median

import duckdb

from . import model, store

METHODS = ("scaled", "raw", "lagged")
MATURE_DAYS = 7 * model.CAPACITY_LAG_WEEKS


def _release_sql(issue: date) -> str:
    lag = model.CAPACITY_LAG_WEEKS * 7
    return f"""
    WITH known AS ({store.as_of_sql(issue, source='nhsn_prelim')}),
    w AS (
        SELECT geo, target_week,
            max(value) FILTER (metric = 'inpatient_beds')                 AS beds,
            max(value) FILTER (metric = 'share_hospitals_reporting_beds') AS reporting
        FROM known GROUP BY ALL
    ),
    t0 AS (SELECT geo, max(target_week) AS t0 FROM w WHERE beds > 0 GROUP BY geo)
    SELECT t0.geo, t0.t0, now.beds, now.reporting, cap.beds, cap.reporting
    FROM t0
    JOIN w now ON now.geo = t0.geo AND now.target_week = t0.t0
    LEFT JOIN w cap ON cap.geo = t0.geo AND cap.target_week = t0.t0 - INTERVAL {lag} DAY
    """


def _matured_sql() -> str:
    """Beds per (geo, week) from the final release as known now, for weeks at
    least two weeks older than that state's newest final week."""
    return f"""
    WITH known AS ({store.as_of_sql(None, source='nhsn')}),
    w AS (SELECT geo, target_week, value AS beds FROM known WHERE metric = 'inpatient_beds' AND value > 0),
    newest AS (SELECT geo, max(target_week) AS t FROM w GROUP BY geo)
    SELECT w.geo, w.target_week, w.beds FROM w JOIN newest USING (geo)
    WHERE w.target_week <= newest.t - INTERVAL {MATURE_DAYS} DAY
    """


def scored_rows(con: duckdb.DuckDBPyConnection) -> list[dict]:
    """One row per (geo, week) that has both a first estimate and a matured value."""
    issues = [
        r[0]
        for r in con.execute(
            "SELECT DISTINCT issue_date FROM obs WHERE source = 'nhsn_prelim' ORDER BY 1"
        ).fetchall()
    ]
    actual = {(g, w): b for g, w, b in con.execute(_matured_sql()).fetchall()}
    seen: set[tuple[str, date]] = set()
    rows = []
    for issue in issues:
        for geo, t0, beds, rep, cap_beds, cap_rep in con.execute(_release_sql(issue)).fetchall():
            if (geo, t0) in seen:
                continue
            seen.add((geo, t0))
            truth = actual.get((geo, t0))
            if truth is None:
                continue  # not matured yet: scored on a later run
            rows.append({
                "geo": geo, "week": t0, "issue_date": issue, "actual": truth,
                "scaled": model.scaled_capacity(beds, rep, cap_rep) or beds,
                "raw": beds,
                "lagged": cap_beds or beds,
            })
    return rows


def _summary(errors: list[float]) -> dict:
    if not errors:
        return {"n": 0}
    return {
        "n": len(errors),
        "median_abs_error": round(median(abs(e) for e in errors), 4),
        "bias": round(sum(errors) / len(errors), 4),  # + = estimate too high
        "worst": round(max(errors, key=abs), 4),
    }


def track_record(con: duckdb.DuckDBPyConnection, states: tuple[str, ...] | None = None) -> dict:
    """Relative errors (estimate / matured − 1) of each method, overall and by state."""
    rows = [r for r in scored_rows(con) if states is None or r["geo"] in states]
    out: dict = {
        "methods": {m: _summary([r[m] / r["actual"] - 1 for r in rows]) for m in METHODS},
        "weeks_scored": sorted({r["week"].isoformat() for r in rows}),
        "by_state": {},
    }
    for geo in sorted({r["geo"] for r in rows}):
        mine = [r for r in rows if r["geo"] == geo]
        out["by_state"][geo] = {m: _summary([r[m] / r["actual"] - 1 for r in mine]) for m in METHODS}
    return out
