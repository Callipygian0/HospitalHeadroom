"""Forecast ledger: every outlook we publish, frozen at the time, so it can be
marked later against what actually happened.

Rebuilding an old outlook from the versioned store is not the same thing: it
would use today's model. The ledger keeps what the site showed.

Naive baseline (kind 'naive'): each time a default outlook is recorded, a
"nothing changes" forecast is frozen beside it, so the live record can show
skill against it. Same as the backtest's baseline: beds stay at the outlook's
last observed occupancy, with Normal uncertainty from the state's own k-week
changes in total occupancy over the past two years (floor half a point). It
shares the default outlook's snapshot, recorded_at and content hash.

ledger.parquet columns (one row per published outlook x state x forecast week):
    recorded_at, snapshot_id, code_version, kind ('default' | 'experimental' | 'naive'),
    content_sha256 (of the outlook file, minus its generated_at stamp), model,
    forecast_reference_date, observed_week, geo, target_week, horizon_weeks,
    occupancy_now, p10, p50, p90, thresholds (DOUBLE[]), exceed (DOUBLE[])
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, date, datetime
from statistics import NormalDist
from pathlib import Path

import duckdb

from . import config, model, store

LEDGER = config.STAGED / "ledger.parquet"
OUTLOOKS = {"default": "outlook.json", "experimental": "outlook_experimental.json"}
NAIVE_MODEL = "naive-persistence"
NAIVE_MAX_K = 6  # weeks from the last observed week to the furthest forecast week
_N = NormalDist()

SCHEMA = """
    recorded_at TIMESTAMP, snapshot_id VARCHAR, code_version VARCHAR, kind VARCHAR,
    content_sha256 VARCHAR, model VARCHAR, forecast_reference_date DATE, observed_week DATE,
    geo VARCHAR, target_week DATE, horizon_weeks INTEGER, occupancy_now DOUBLE,
    p10 DOUBLE, p50 DOUBLE, p90 DOUBLE, thresholds DOUBLE[], exceed DOUBLE[]
"""


def connect(con: duckdb.DuckDBPyConnection | None = None, path: Path | None = None) -> duckdb.DuckDBPyConnection:
    con = con or duckdb.connect()
    path = path or LEDGER
    con.execute(f"CREATE TABLE IF NOT EXISTS ledger ({SCHEMA})")
    if path.exists():
        con.execute("INSERT INTO ledger SELECT * FROM read_parquet(?)", [str(path)])
    return con


def save(con: duckdb.DuckDBPyConnection, path: Path | None = None) -> None:
    path = path or LEDGER
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".parquet.tmp")
    con.execute(f"COPY (SELECT * FROM ledger ORDER BY recorded_at, kind, geo, target_week) TO '{tmp}' (FORMAT PARQUET, COMPRESSION ZSTD)")
    tmp.replace(path)


def content_hash(doc: dict) -> str:
    """Hash of what the outlook says, ignoring when it was generated."""
    body = {k: v for k, v in doc.items() if k != "generated_at"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _d(x: str | None) -> date | None:
    return date.fromisoformat(x) if x else None


def rows_of(doc: dict, kind: str, snapshot_id: str, code_version: str, recorded_at: datetime) -> list[tuple]:
    sha = content_hash(doc)
    ref = _d(doc.get("forecast_reference_date"))
    thresholds = [float(t) for t in doc["thresholds"]]
    rows = []
    for geo, s in doc["states"].items():
        for i, wk in enumerate(s.get("weeks") or []):
            target = date.fromisoformat(wk)
            rows.append((
                recorded_at, snapshot_id, code_version, kind, sha, doc.get("model"), ref,
                _d(s.get("observed_week")), geo, target,
                (target - ref).days // 7 if ref else None, s.get("occupancy_now"),
                s["p10"][i], s["p50"][i], s["p90"][i], thresholds, [row[i] for row in s["exceed"]],
            ))
    return rows


def naive_sigmas(store_con: duckdb.DuckDBPyConnection) -> dict[str, list[float]]:
    """Per-state sd of k-week changes in total occupancy, k = 1..NAIVE_MAX_K
    (the backtest baseline's uncertainty, from everything known now)."""
    rows = store_con.execute(f"""
        WITH known AS ({store.as_of_sql(None, source='nhsn')}),
        w AS (
            SELECT geo, target_week AS wk,
                max(value) FILTER (metric = 'inpatient_beds_occupied')
                / nullif(max(value) FILTER (metric = 'inpatient_beds'), 0) AS o
            FROM known GROUP BY ALL
        ),
        d AS (
            SELECT geo, wk, o, max(wk) OVER (PARTITION BY geo) AS last_wk FROM w
        )
        SELECT geo, {", ".join(f"stddev(d{k})" for k in range(1, NAIVE_MAX_K + 1))} FROM (
            SELECT geo, wk, last_wk, {", ".join(f"lead(o, {k}) OVER g - o AS d{k}" for k in range(1, NAIVE_MAX_K + 1))}
            FROM d WINDOW g AS (PARTITION BY geo ORDER BY wk)
        )
        WHERE wk > last_wk - INTERVAL {model.SIGMA_LOOKBACK_WEEKS * 7} DAY
          AND wk + INTERVAL {NAIVE_MAX_K * 7} DAY <= last_wk
          AND NOT (wk BETWEEN DATE '{config.VOLUNTARY_GAP[0]}' - INTERVAL {NAIVE_MAX_K * 7} DAY
                   AND DATE '{config.VOLUNTARY_GAP[1]}')
        GROUP BY geo
    """).fetchall()
    return {r[0]: [x if x is not None else 0.02 for x in r[1:]] for r in rows}


def naive_rows(doc: dict, sigmas: dict[str, list[float]], snapshot_id: str, code_version: str,
               recorded_at: datetime) -> list[tuple]:
    """The naive forecast for the same states, weeks and thresholds as `doc`."""
    sha = content_hash(doc)
    ref = _d(doc.get("forecast_reference_date"))
    thresholds = [float(t) for t in doc["thresholds"]]
    rows = []
    for geo, s in doc["states"].items():
        occ, seen = s.get("occupancy_now"), _d(s.get("observed_week"))
        if occ is None or seen is None:
            continue
        for wk in s.get("weeks") or []:
            target = date.fromisoformat(wk)
            k = min(max((target - seen).days // 7, 1), NAIVE_MAX_K)
            sd = max((sigmas.get(geo) or [0.02] * NAIVE_MAX_K)[k - 1], model.SIGMA_FLOOR)
            z = _N.inv_cdf(0.9) * sd
            exceed = [min(model.P_CEIL, max(model.P_FLOOR, 1 - _N.cdf((t - occ) / sd))) for t in thresholds]
            rows.append((
                recorded_at, snapshot_id, code_version, "naive", sha, NAIVE_MODEL, ref, seen, geo, target,
                (target - ref).days // 7 if ref else None, occ, occ - z, occ, occ + z, thresholds, exceed,
            ))
    return rows


def record(con: duckdb.DuckDBPyConnection, marts: Path, snapshot_id: str,
           code_version: str | None = None, now: datetime | None = None,
           store_con: duckdb.DuckDBPyConnection | None = None) -> dict[str, int]:
    """Add the outlooks just published in `marts` to the ledger. An outlook that
    says exactly what the last recorded one of its kind said is skipped. With
    `store_con` (the observation store), a naive forecast is frozen beside each
    default outlook recorded."""
    code_version = code_version or os.environ.get("GITHUB_SHA", "local")[:12]
    now = (now or datetime.now(UTC)).replace(tzinfo=None)
    added = {}
    for kind, name in OUTLOOKS.items():
        f = marts / name
        if not f.exists():
            continue
        doc = json.loads(f.read_text())
        last = con.execute(
            "SELECT content_sha256 FROM ledger WHERE kind = ? ORDER BY recorded_at DESC LIMIT 1", [kind]
        ).fetchone()
        if last and last[0] == content_hash(doc):
            added[kind] = 0
        else:
            rows = rows_of(doc, kind, snapshot_id, code_version, now)
            if rows:
                con.executemany(f"INSERT INTO ledger VALUES ({', '.join('?' * 17)})", rows)
            added[kind] = len(rows)
        if kind == "default" and store_con is not None:
            added["naive"] = _record_naive(con, doc, store_con, snapshot_id, code_version, now)
    return added


def _record_naive(con, doc, store_con, snapshot_id, code_version, now) -> int:
    """Freeze a naive forecast beside the newest default outlook, unless one is
    already there (also fills the gap for an outlook recorded before this existed)."""
    sha = content_hash(doc)
    have = con.execute("SELECT count(*) FROM ledger WHERE kind = 'naive' AND content_sha256 = ?", [sha]).fetchone()[0]
    if have:
        return 0
    pair = con.execute("SELECT recorded_at, snapshot_id FROM ledger WHERE kind = 'default' AND content_sha256 = ? "
                       "ORDER BY recorded_at DESC LIMIT 1", [sha]).fetchone()
    if pair:  # stamp it as the default outlook it sits beside
        now, snapshot_id = pair
    rows = naive_rows(doc, naive_sigmas(store_con), snapshot_id, code_version, now)
    if rows:
        con.executemany(f"INSERT INTO ledger VALUES ({', '.join('?' * 17)})", rows)
    return len(rows)


# ---------------------------------------------------------------- what changed

PREVIOUS = "outlook_previous.json"


def previous_outlook(con: duckdb.DuckDBPyConnection, current: dict, kind: str = "default") -> dict | None:
    """The last outlook the site published from different inputs (an older
    forecast round or older hospital week), rebuilt from the ledger in the
    outlook file's own shape, so the site can show what changed for any
    threshold and window. Re-runs on the same inputs don't count as a change.
    None if there is no such outlook yet."""
    cur = (_d(current.get("forecast_reference_date")),
           max((_d(s.get("observed_week")) for s in current["states"].values() if s.get("observed_week")), default=None))
    pick = con.execute("""
        SELECT recorded_at, content_sha256 FROM (
            SELECT recorded_at, content_sha256, forecast_reference_date AS ref, max(observed_week) AS obs
            FROM ledger WHERE kind = ? GROUP BY ALL)
        WHERE ref IS DISTINCT FROM ? OR obs IS DISTINCT FROM ?
        ORDER BY recorded_at DESC LIMIT 1""", [kind, cur[0], cur[1]]).fetchone()
    if not pick:
        return None
    rows = con.execute("""
        SELECT geo, observed_week, occupancy_now, target_week, thresholds, exceed, forecast_reference_date
        FROM ledger WHERE kind = ? AND recorded_at = ? AND content_sha256 = ?
        ORDER BY geo, target_week""", [kind, pick[0], pick[1]]).fetchall()
    states: dict[str, dict] = {}
    thresholds, ref = None, None
    for geo, obs, occ, wk, ths, ex, r in rows:
        thresholds, ref = ths, r
        s = states.setdefault(geo, {"observed_week": obs.isoformat() if obs else None, "occupancy_now": occ,
                                    "weeks": [], "exceed": [[] for _ in ths]})
        s["weeks"].append(wk.isoformat())
        for i, p in enumerate(ex):
            s["exceed"][i].append(p)
    return {
        "recorded_at": pick[0].isoformat(timespec="seconds"),
        "forecast_reference_date": ref.isoformat() if ref else None,
        "observed_week": max((s["observed_week"] for s in states.values() if s["observed_week"]), default=None),
        "thresholds": thresholds,
        "states": states,
    }


def write_previous(con: duckdb.DuckDBPyConnection, marts: Path) -> bool:
    """Write marts/outlook_previous.json beside outlook.json (removed if there is nothing to compare)."""
    out = marts / PREVIOUS
    cur_path = marts / OUTLOOKS["default"]
    prev = previous_outlook(con, json.loads(cur_path.read_text())) if cur_path.exists() else None
    if prev is None:
        out.unlink(missing_ok=True)
        return False
    out.write_text(json.dumps(prev, separators=(",", ":")))
    return True
