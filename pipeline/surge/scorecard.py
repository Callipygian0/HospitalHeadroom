"""Marking the live record: what the site said (the forecast ledger) against
what happened (CDC's figures, once they have settled).

Which forecasts are marked: for each forecast round (the CDC reference date),
the last outlook we published in that round, per kind (default / experimental).
That is what a reader saw by the end of the week, and it stops weeks with more
data updates from counting more.

A target week is marked only once it is MATURE_DAYS older than the newest week
of hospital data, the same rule as the backtest, so late reports have arrived.

Skill: each outlook's Brier score against the naive "nothing changes" forecast
frozen beside it (ledger kind 'naive'), on the forecasts both made
(`vs_naive.skill` = 1 - ours / naive; above 0 means we beat it).

Writes marts/track_record.json. Nothing here changes the model.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import duckdb

from . import backtest, store

MATURE_DAYS = backtest.MATURE_DAYS
WINDOWS = (1, 2, 3)
MARK_COLUMNS = ["geo", "reference_date", "target_week", "horizon_weeks", "p10", "p50", "p90", "actual"]


def _truth(con: duckdb.DuckDBPyConnection) -> tuple[dict[tuple[str, date], float], date | None]:
    rows = con.execute(f"""
        WITH k AS ({store.as_of_sql(None, source='nhsn')})
        SELECT geo, target_week,
            max(value) FILTER (metric = 'inpatient_beds_occupied')
            / nullif(max(value) FILTER (metric = 'inpatient_beds'), 0) AS occ
        FROM k GROUP BY ALL HAVING occ IS NOT NULL
    """).fetchall()
    truth = {(g, w): o for g, w, o in rows}
    return truth, max((w for _, w in truth), default=None)


def _latest_per_round(led: duckdb.DuckDBPyConnection) -> list[tuple]:
    return led.execute("""
        SELECT kind, forecast_reference_date, geo, target_week, horizon_weeks,
               p10, p50, p90, thresholds, exceed, recorded_at
        FROM ledger
        WHERE forecast_reference_date IS NOT NULL
        QUALIFY recorded_at = max(recorded_at) OVER (PARTITION BY kind, forecast_reference_date)
        ORDER BY kind, forecast_reference_date, geo, target_week
    """).fetchall()


def mark(con: duckdb.DuckDBPyConnection, led: duckdb.DuckDBPyConnection) -> dict:
    """Score every matured forecast in the ledger. Returns the track_record document."""
    truth, newest = _truth(con)
    marked_through = newest - timedelta(days=MATURE_DAYS) if newest else None
    first = led.execute("SELECT min(target_week) FROM ledger").fetchone()[0]
    by_kind: dict[str, dict] = {}
    keyed: dict[str, dict[tuple, tuple[float, int]]] = {}  # kind -> (ref, geo, week, threshold) -> (p, y)
    rows = _latest_per_round(led)
    groups: dict[tuple, list] = {}
    for r in rows:
        groups.setdefault((r[0], r[1], r[2]), []).append(r)

    for kind in sorted({r[0] for r in rows}):
        weekly, bands, windows, marks, rounds = [], [], {n: [] for n in WINDOWS}, [], set()
        for (k, ref, geo), wks in groups.items():
            if k != kind:
                continue
            ok = {}
            for _, _, _, tw, h, p10, p50, p90, thr, exc, _ in wks:
                y = truth.get((geo, tw))
                if y is None or marked_through is None or tw > marked_through:
                    continue
                ok[h] = (thr, exc, y)
                rounds.add(ref)
                bands.append({"p10": p10, "p50": p50, "p90": p90, "y": y})
                marks.append([geo, ref.isoformat(), tw.isoformat(), h, round(p10, 4), round(p50, 4), round(p90, 4), round(y, 4)])
                weekly += [{"p": p, "y": int(y > t)} for t, p in zip(thr, exc, strict=True)]
                keyed.setdefault(kind, {}).update({(ref, geo, tw, t): (p, int(y > t)) for t, p in zip(thr, exc, strict=True)})
            # "within N weeks": bounds from the weekly chances, marked only when every week is in
            for n in WINDOWS:
                if not all(h in ok for h in range(n)):
                    continue
                thr = ok[0][0]
                for i, t in enumerate(thr):
                    ps = [ok[h][1][i] for h in range(n)]
                    windows[n].append({"lo": max(ps), "hi": min(1.0, sum(ps)),
                                       "y": int(any(ok[h][2] > t for h in range(n)))})
        by_kind[kind] = {
            "rounds_marked": len(rounds),
            "range_80": backtest.band_coverage(bands),
            "weekly_chances": {"n": len(weekly), "events": sum(r["y"] for r in weekly),
                               "brier": backtest.brier(weekly, "p"), "reliability": backtest.reliability(weekly)},
            "within_weeks": {str(n): backtest.window_summary(w) for n, w in windows.items()},
        }
        if kind == "default":  # per-forecast rows for the page's charts; compact, default outlook only
            by_kind[kind]["marks_columns"] = MARK_COLUMNS
            by_kind[kind]["marks"] = marks
    # Skill against the naive forecast frozen at the same time, on the forecasts both made.
    naive = keyed.get("naive", {})
    for kind, d in by_kind.items():
        if kind == "naive":
            continue
        common = [k for k in keyed.get(kind, {}) if k in naive]
        if not common:
            d["vs_naive"] = None
            continue
        ours = [{"p": keyed[kind][k][0], "y": keyed[kind][k][1]} for k in common]
        base = [{"p": naive[k][0], "y": naive[k][1]} for k in common]
        b, b0 = backtest.brier(ours, "p"), backtest.brier(base, "p")
        d["vs_naive"] = {"n": len(common), "brier": b, "brier_naive": b0,
                         "skill": round(1 - b / b0, 3) if b0 else None}
    return {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "newest_data_week": newest.isoformat() if newest else None,
        "marked_through_week": marked_through.isoformat() if marked_through else None,
        "first_forecast_week": first.isoformat() if first else None,
        "rule": f"Last outlook published in each forecast round, marked once its week is {MATURE_DAYS} days "
                "older than the newest hospital data. Live record only: no backtest rows.",
        "kinds": by_kind,
    }
