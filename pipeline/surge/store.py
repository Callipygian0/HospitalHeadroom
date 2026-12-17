"""The bitemporal observation store and the one as-of query.

observations.parquet columns:
    source       text     e.g. 'nhsn'
    metric       text     canonical name from metrics.py
    geo          text     two-letter state/DC/territory code, or 'US'
    target_week  date     week-ending date the value is *about*
    issue_date   date     date the value became *known* (source publication date)
    value        double   NULL = tombstone (row disappeared from the source)
    snapshot_id  text     raw snapshot the row came from (provenance)

The store is append-only and delta-encoded: a row is written only when a key's
value differs from what was already known. "Data as of t" is therefore the
latest row per key with issue_date <= t, and a full replay of every raw
snapshot rebuilds the store exactly.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import duckdb

from . import config

SCHEMA = """
    source VARCHAR, metric VARCHAR, geo VARCHAR, target_week DATE,
    issue_date DATE, value DOUBLE, snapshot_id VARCHAR
"""
KEY = "source, metric, geo, target_week"


def connect(path: Path | None = None, empty: bool = False) -> duckdb.DuckDBPyConnection:
    """In-memory connection with the store loaded as table `obs` (or empty)."""
    path = path or config.OBSERVATIONS
    con = duckdb.connect()
    con.execute(f"CREATE TABLE obs ({SCHEMA})")
    if not empty and path.exists():
        con.execute("INSERT INTO obs SELECT * FROM read_parquet(?)", [str(path)])
    return con


def save(con: duckdb.DuckDBPyConnection, path: Path | None = None) -> None:
    path = path or config.OBSERVATIONS
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".parquet.tmp")
    con.execute(
        f"COPY (SELECT * FROM obs ORDER BY {KEY}, issue_date, snapshot_id) "
        f"TO '{tmp}' (FORMAT PARQUET, COMPRESSION ZSTD)"
    )
    tmp.replace(path)  # atomic: a crash never leaves a half-written store


def append(con: duckdb.DuckDBPyConnection, incoming: str = "incoming") -> int:
    """Append the rows of table `incoming` that change what is known. Returns rows added.

    Handles three cases per key, scoped to the sources present in `incoming`:
      new key            -> insert
      changed value      -> insert (a revision)
      key gone from feed -> insert tombstone (value NULL)
    """
    before = con.execute("SELECT count(*) FROM obs").fetchone()[0]
    con.execute(
        f"""
        INSERT INTO obs
        WITH latest AS (
            SELECT * FROM obs
            WHERE source IN (SELECT DISTINCT source FROM {incoming})
            QUALIFY row_number() OVER (PARTITION BY {KEY} ORDER BY issue_date DESC, snapshot_id DESC) = 1
        ),
        batch AS (SELECT DISTINCT source, issue_date, snapshot_id FROM {incoming})
        SELECT i.* FROM {incoming} i
        LEFT JOIN latest l USING (source, metric, geo, target_week)
        WHERE l.value IS DISTINCT FROM i.value OR l.source IS NULL
        UNION ALL
        SELECT l.source, l.metric, l.geo, l.target_week, b.issue_date, NULL, b.snapshot_id
        FROM latest l
        JOIN batch b USING (source)
        ANTI JOIN {incoming} i USING (source, metric, geo, target_week)
        WHERE l.value IS NOT NULL
        """
    )
    return con.execute("SELECT count(*) FROM obs").fetchone()[0] - before


def as_of_sql(as_of: date | None = None, source: str | None = None) -> str:
    """SQL for the store as it was known at end of day `as_of` (None = everything known)."""
    where = []
    if as_of is not None:
        where.append(f"issue_date <= DATE '{as_of.isoformat()}'")
    if source is not None:
        where.append(f"source = '{source}'")
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    return f"""
        SELECT source, metric, geo, target_week, issue_date, value FROM (
            SELECT * FROM obs {clause}
            QUALIFY row_number() OVER (PARTITION BY {KEY} ORDER BY issue_date DESC, snapshot_id DESC) = 1
        ) WHERE value IS NOT NULL
    """
