"""Forecast ledger: every outlook we publish, frozen at the time, so it can be
marked later against what actually happened.

Rebuilding an old outlook from the versioned store is not the same thing: it
would use today's model. The ledger keeps what the site showed.

ledger.parquet columns (one row per published outlook x state x forecast week):
    recorded_at, snapshot_id, code_version, kind ('default' | 'experimental'),
    content_sha256 (of the outlook file, minus its generated_at stamp), model,
    forecast_reference_date, observed_week, geo, target_week, horizon_weeks,
    occupancy_now, p10, p50, p90, thresholds (DOUBLE[]), exceed (DOUBLE[])
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, date, datetime
from pathlib import Path

import duckdb

from . import config

LEDGER = config.STAGED / "ledger.parquet"
OUTLOOKS = {"default": "outlook.json", "experimental": "outlook_experimental.json"}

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


def record(con: duckdb.DuckDBPyConnection, marts: Path, snapshot_id: str,
           code_version: str | None = None, now: datetime | None = None) -> dict[str, int]:
    """Add the outlooks just published in `marts` to the ledger. An outlook that
    says exactly what the last recorded one of its kind said is skipped."""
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
            continue
        rows = rows_of(doc, kind, snapshot_id, code_version, now)
        if rows:
            con.executemany(f"INSERT INTO ledger VALUES ({', '.join('?' * 17)})", rows)
        added[kind] = len(rows)
    return added
