"""Build site-ready marts from the store, as of a given date.

marts/
    current.json         latest week per state, for the map
    states/<XX>.json     weekly history per state, for the detail panel

Because marts are built from store.as_of_sql(as_of), the same function can
rebuild the site exactly as it would have looked on any past date.
"""

from __future__ import annotations

import csv
import io
import json
import shutil
from datetime import UTC, date, datetime
from pathlib import Path

import duckdb

from . import config, model, nowcast, store

DISCLAIMER = "Experimental. Not official guidance. Not for clinical or operational use without local judgement."

WIDE_SQL = """
    SELECT geo, target_week,
        max(value) FILTER (metric = 'inpatient_beds')                 AS beds,
        max(value) FILTER (metric = 'inpatient_beds_occupied')        AS beds_occ,
        max(value) FILTER (metric = 'icu_beds')                       AS icu,
        max(value) FILTER (metric = 'icu_beds_occupied')              AS icu_occ,
        max(value) FILTER (metric = 'covid_inpatients')               AS covid_pts,
        max(value) FILTER (metric = 'flu_inpatients')                 AS flu_pts,
        max(value) FILTER (metric = 'rsv_inpatients')                 AS rsv_pts,
        max(value) FILTER (metric = 'covid_admissions')               AS covid_adm,
        max(value) FILTER (metric = 'flu_admissions')                 AS flu_adm,
        max(value) FILTER (metric = 'rsv_admissions')                 AS rsv_adm,
        max(value) FILTER (metric = 'share_hospitals_reporting_beds') AS reporting
    FROM known GROUP BY geo, target_week
"""

DERIVED_SQL = f"""
    WITH w AS ({WIDE_SQL}),
    d AS (
        SELECT *,
            beds_occ / nullif(beds, 0)                                   AS occupancy,
            icu_occ / nullif(icu, 0)                                     AS icu_occupancy,
            -- RSV reporting is patchy before mandatory NHSN reporting (Nov 2024):
            -- treat missing as 0 in the sum, but flag it rather than hide it.
            coalesce(covid_pts, 0) + coalesce(flu_pts, 0) + coalesce(rsv_pts, 0) AS resp_pts,
            coalesce(covid_adm, 0) + coalesce(flu_adm, 0) + coalesce(rsv_adm, 0) AS resp_adm,
            rsv_pts IS NULL AS rsv_missing
        FROM w
    )
    SELECT *,
        resp_pts / nullif(beds_occ, 0) AS resp_share,
        resp_adm / nullif(lag(resp_adm) OVER (PARTITION BY geo ORDER BY target_week), 0) - 1 AS resp_adm_wow
    FROM d
"""


def _flags(row: dict) -> list[str]:
    flags = []
    lo, hi = config.VOLUNTARY_GAP
    if lo <= row["target_week"] <= hi:
        flags.append("voluntary_reporting_period")
    if row["reporting"] is not None and row["reporting"] < config.MIN_REPORTING_SHARE:
        flags.append("low_reporting_coverage")
    if row["rsv_missing"]:
        flags.append("rsv_not_reported")
    return flags


def _r(x, nd=4):
    return None if x is None else round(x, nd)


def build(con: duckdb.DuckDBPyConnection, out: Path | None = None, as_of: date | None = None, meta: dict | None = None) -> Path:
    out = out or config.MARTS
    con.execute(f"CREATE OR REPLACE TEMP VIEW known AS {store.as_of_sql(as_of, source='nhsn')}")
    cur = con.execute(f"SELECT * FROM ({DERIVED_SQL}) ORDER BY geo, target_week")
    cols = [c[0] for c in cur.description]
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]

    tmp = out.with_name(out.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    (tmp / "states").mkdir(parents=True)

    by_geo: dict[str, list[dict]] = {}
    for r in rows:
        by_geo.setdefault(r["geo"], []).append(r)

    current = {}
    history_csv = []
    for geo, hist in by_geo.items():
        series = {
            "weeks": [h["target_week"].isoformat() for h in hist],
            "occupancy": [_r(h["occupancy"]) for h in hist],
            "icu_occupancy": [_r(h["icu_occupancy"]) for h in hist],
            "resp_share": [_r(h["resp_share"]) for h in hist],
            "covid_inpatients": [_r(h["covid_pts"], 1) for h in hist],
            "flu_inpatients": [_r(h["flu_pts"], 1) for h in hist],
            "rsv_inpatients": [_r(h["rsv_pts"], 1) for h in hist],
            "resp_admissions": [_r(h["resp_adm"], 0) for h in hist],
            "reporting_share": [_r(h["reporting"], 3) for h in hist],
            "flags": [_flags(h) for h in hist],
        }
        (tmp / "states" / f"{geo}.json").write_text(json.dumps({"geo": geo, **series}, separators=(",", ":")))
        history_csv += [[geo, *(series[c][i] for c in HISTORY_COLUMNS), ";".join(series["flags"][i])]
                        for i in range(len(hist))]
        last = hist[-1]
        current[geo] = {
            "week": last["target_week"].isoformat(),
            "occupancy": _r(last["occupancy"]),
            "icu_occupancy": _r(last["icu_occupancy"]),
            "resp_share": _r(last["resp_share"]),
            "resp_admissions": _r(last["resp_adm"], 0),
            "resp_admissions_wow": _r(last["resp_adm_wow"]),
            "reporting_share": _r(last["reporting"], 3),
            "flags": _flags(last),
        }

    doc = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "as_of": as_of.isoformat() if as_of else None,
        "latest_week": max((v["week"] for v in current.values()), default=None),
        "disclaimer": DISCLAIMER,
        **(meta or {}),
        "states": current,
    }
    (tmp / "current.json").write_text(json.dumps(doc, indent=1))
    (tmp / "csv").mkdir()
    _write_csv(tmp / "csv" / "history.csv", ["geo", "week", *HISTORY_COLUMNS[1:], "flags"], history_csv)
    if con.execute("SELECT count(*) FROM duckdb_tables() WHERE table_name = 'fc'").fetchone()[0]:
        doc = outlook_doc(con, as_of)
        (tmp / "outlook.json").write_text(json.dumps(doc, separators=(",", ":")))
        _write_csv(tmp / "csv" / "outlook.csv", *outlook_csv(doc))
        if con.execute("SELECT count(*) FROM obs WHERE source = 'nhsn_prelim'").fetchone()[0]:
            exp = outlook_doc(con, as_of, experimental=True)
            (tmp / "outlook_experimental.json").write_text(json.dumps(exp, separators=(",", ":")))
    hsa = hsa_trends(con, as_of)
    ed = hsa_ed(con, as_of)
    if hsa or ed:
        hsa = {**(hsa or {"weeks": [], "areas": {}}), **({"ed": ed} if ed else {})}
        (tmp / "hsa_trends.json").write_text(json.dumps(hsa, separators=(",", ":")))
    shutil.rmtree(out, ignore_errors=True)
    tmp.rename(out)
    return out


THRESHOLD_GRID = [round(0.60 + 0.01 * i, 2) for i in range(41)]  # 60%..100%

# CSV copies of the published data, for spreadsheets (documented on site/data.html)
HISTORY_COLUMNS = ["weeks", "occupancy", "icu_occupancy", "resp_share", "covid_inpatients", "flu_inpatients",
                   "rsv_inpatients", "resp_admissions", "reporting_share"]


def _write_csv(path: Path, header: list[str], rows: list[list]) -> None:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(["" if v is None else v for v in r] for r in rows)
    path.write_text(buf.getvalue())


def outlook_csv(doc: dict) -> tuple[list[str], list[list]]:
    """outlook.json flattened: one row per state and forecast week, the chance of
    being above each threshold in that week as columns p_above_60 .. p_above_100."""
    ths = doc["thresholds"]
    header = ["geo", "observed_week", "occupancy_now", "low_coverage", "forecast_reference_date", "target_week",
              "p10", "p50", "p90", *(f"p_above_{round(t * 100)}" for t in ths)]
    rows = []
    for geo, s in sorted(doc["states"].items()):
        for i, wk in enumerate(s.get("weeks") or []):
            rows.append([geo, s["observed_week"], s["occupancy_now"], s["low_coverage"], doc["forecast_reference_date"],
                         wk, s["p10"][i], s["p50"][i], s["p90"][i], *(s["exceed"][t][i] for t in range(len(ths)))])
    return header, rows


EXPERIMENTAL_WARNING = (
    "Experimental estimate from incomplete reporting: uses CDC's preliminary release and scales up "
    "the newest week's bed count for hospitals that have not reported yet. It may be inaccurate. "
    "See its track record."
)


RT_LABELS = {-2: "Declining", -1: "Likely declining", 0: "Not changing", 1: "Likely growing", 2: "Growing"}
RT_MAX_AGE_DAYS = 21  # older than this, CDC has stopped estimating (e.g. off-season): show nothing


def rt_latest(con: duckdb.DuckDBPyConnection, as_of: date | None = None) -> tuple[date | None, dict[str, dict]]:
    """CDC's newest Rt nowcast per state and virus, as known at `as_of`."""
    rows = con.execute(f"""
        WITH k AS ({store.as_of_sql(as_of, source='cdc_rt')}),
        latest AS (SELECT max(target_week) AS d FROM k)
        SELECT geo, metric, value, (SELECT d FROM latest) FROM k WHERE target_week = (SELECT d FROM latest)
    """).fetchall()
    if not rows or rows[0][3] is None:
        return None, {}
    d = rows[0][3]
    ref = as_of or datetime.now(UTC).date()
    if (ref - d).days > RT_MAX_AGE_DAYS:
        return d, {}
    out: dict[str, dict] = {}
    for geo, metric, value, _ in rows:
        kind, virus = metric.removeprefix("rt_").rsplit("_", 1)
        e = out.setdefault(geo, {}).setdefault(virus, {})
        if kind == "category":
            e["trend"] = RT_LABELS.get(int(value))
        elif kind == "p_growing":
            e["p_growing"] = _r(value, 3)
        elif kind == "median":
            e["rt"] = _r(value, 2)
    return d, out


HSA_WEEKS = 12  # weeks of area-level history shown in the popup


def hsa_trends(con: duckdb.DuckDBPyConnection, as_of: date | None = None) -> dict | None:
    """CDC Rt categories by health service area for the newest HSA_WEEKS estimate
    dates, as known at `as_of`: {weeks, areas: {code: {virus: [category or null]}}}.
    Categories use the state panel's labels; null means no estimate that week."""
    rows = con.execute(f"""
        WITH k AS ({store.as_of_sql(as_of, source='cdc_rt_hsa')}),
        w AS (SELECT DISTINCT target_week FROM k ORDER BY target_week DESC LIMIT {HSA_WEEKS})
        SELECT geo, metric, target_week, value FROM k WHERE target_week IN (SELECT target_week FROM w)
    """).fetchall()
    if not rows:
        return None
    weeks = sorted({r[2] for r in rows})
    idx = {w: i for i, w in enumerate(weeks)}
    areas: dict[str, dict] = {}
    for geo, metric, week, value in rows:
        series = areas.setdefault(geo.removeprefix("hsa:"), {}).setdefault(
            metric.removeprefix("rt_category_"), [None] * len(weeks))
        series[idx[week]] = RT_LABELS.get(int(value))
    return {"weeks": [w.isoformat() for w in weeks], "areas": dict(sorted(areas.items()))}


def hsa_ed(con: duckdb.DuckDBPyConnection, as_of: date | None = None) -> dict | None:
    """CDC NSSP ED activity for the newest HSA_WEEKS weeks, as known at `as_of`:
    {weeks, areas: {code: {virus: {level: [0-4 or null], pct: [% or null]}}},
    states: {ST: same}}. States are the fallback for states with no area data."""
    rows = con.execute(f"""
        WITH k AS (SELECT * FROM ({store.as_of_sql(as_of, source='nssp_ed')})
                   UNION ALL SELECT * FROM ({store.as_of_sql(as_of, source='nssp_ed_state')})),
        w AS (SELECT DISTINCT target_week FROM k WHERE source = 'nssp_ed' ORDER BY target_week DESC LIMIT {HSA_WEEKS})
        SELECT geo, metric, target_week, value FROM k WHERE target_week IN (SELECT target_week FROM w)
    """).fetchall()
    if not rows:
        return None
    weeks = sorted({r[2] for r in rows})
    idx = {w: i for i, w in enumerate(weeks)}
    areas: dict[str, dict] = {}
    states: dict[str, dict] = {}
    for geo, metric, week, value in rows:
        kind, virus = metric.removeprefix("ed_").split("_", 1)
        into, key = (areas, geo.removeprefix("hsa:")) if geo.startswith("hsa:") else (states, geo)
        series = into.setdefault(key, {}).setdefault(virus, {}).setdefault(kind, [None] * len(weeks))
        series[idx[week]] = int(value) if kind == "level" else _r(value, 2)
    return {"weeks": [w.isoformat() for w in weeks], "areas": dict(sorted(areas.items())),
            "states": dict(sorted(states.items()))}


STRAIN_MAX_AGE_DAYS = 35  # FluView runs ~2 weeks behind; older than this, treat as stale
STRAIN_KINDS = ("h1n1pdm09", "h3", "b", "h5", "a_unsubtyped")


def strains_latest(con: duckdb.DuckDBPyConnection, as_of: date | None = None) -> dict | None:
    """Season-to-date flu strain counts from CDC FluView public health labs,
    per state and 'US', for the newest week known at `as_of`. Context only:
    nothing here feeds the model (see docs/findings/strains.md)."""
    rows = con.execute(f"""
        WITH k AS ({store.as_of_sql(as_of, source='fluview_strains')}),
        latest AS (SELECT max(target_week) AS d FROM k)
        SELECT geo, metric, value, (SELECT d FROM latest) FROM k WHERE target_week = (SELECT d FROM latest)
    """).fetchall()
    if not rows or rows[0][3] is None:
        return None
    d = rows[0][3]
    ref = as_of or datetime.now(UTC).date()
    if (ref - d).days > STRAIN_MAX_AGE_DAYS:
        return None
    by_geo: dict[str, dict] = {}
    for geo, metric, value, _ in rows:
        kind = metric.removeprefix("strain_")
        if kind in STRAIN_KINDS:
            by_geo.setdefault(geo, dict.fromkeys(STRAIN_KINDS, 0))[kind] = int(value)
    return {
        "week": d.isoformat(),
        "source": "CDC FluView, public health laboratories, season to date",
        "counts": by_geo,
    }


def outlook_doc(con: duckdb.DuckDBPyConnection, as_of: date | None = None, experimental: bool = False) -> dict:
    """Flu-only outlook (M1). Per-week exceedance on a threshold grid, so the
    browser can apply any user threshold and the within-N-weeks bounds
    (max of per-week P .. min(1, sum)) without re-running the model."""
    states = {}
    ref = None
    rt_date, rt = rt_latest(con, as_of)
    for geo, s in model.outlook(con, as_of, experimental=experimental).items():
        ref = ref or s.reference_date
        entry = {
            "observed_week": s.observed_week.isoformat(),
            "occupancy_now": _r(s.occupancy_now),
            "flu_share_now": _r(s.flu_share_now),
            # observed, not forecast: what's filling the beds this week (flu, covid, rsv)
            "virus_shares_now": {v: _r(x) for v, x in s.virus_share_now.items()},
            "los_days": _r(s.los_weeks * 7, 2),
            "capacity_beds": _r(s.capacity_beds, 0),
            "reporting_share": _r(s.reporting_share, 3),
            "reporting_share_matured": _r(s.reporting_share_matured, 3),
            "low_coverage": s.reporting_share_matured is not None
            and s.reporting_share_matured < config.MIN_REPORTING_SHARE,
            "flags": s.flags,
        }
        if geo in rt:
            entry["cdc_rt"] = rt[geo]
        if s.weeks:
            entry |= {
                "weeks": [w.isoformat() for w in s.weeks],
                "p10": [_r(x) for x in s.band(0.1)],
                "p50": [_r(x) for x in s.band(0.5)],
                "p90": [_r(x) for x in s.band(0.9)],
                "exceed": [[_r(p, 3) for p in s.p_exceed(t)] for t in THRESHOLD_GRID],  # [threshold][week]
            }
        states[geo] = entry
    extra = {}
    if experimental:
        extra = {
            "experimental": True,
            "data_source": "CDC NHSN preliminary release",
            "capacity": "newest week, scaled for hospitals not yet reporting",
            "warning": EXPERIMENTAL_WARNING,
            "track_record": nowcast.track_record(con, config.STATES),
        }
    return {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "as_of": as_of.isoformat() if as_of else None,
        "model": "flu-only M1" + (" (experimental latest data)" if experimental else ""),
        **extra,
        "calibrated": False,
        "forecast_source": "CDC FluSight ensemble",
        "forecast_reference_date": ref.isoformat() if ref else None,
        "cdc_rt_date": rt_date.isoformat() if rt_date and rt else None,
        "strains": strains_latest(con, as_of),
        "thresholds": THRESHOLD_GRID,
        "probability_floor_ceiling": [model.P_FLOOR, model.P_CEIL],
        "disclaimer": DISCLAIMER,
        "states": states,
    }
