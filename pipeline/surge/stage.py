"""Harmonise raw snapshots into the bitemporal store."""

from __future__ import annotations

import json
import logging
from datetime import date, datetime
from pathlib import Path

import duckdb

from . import config, store
from .metrics import NHSN_GEO_COLUMN, NHSN_METRICS, NHSN_REQUIRED_COLUMNS, NHSN_WEEK_COLUMN

log = logging.getLogger(__name__)

STAGED_SOURCES = ("nhsn", "nhsn_prelim", "cdc_rt")  # census is snapshotted, staged later


class SchemaError(RuntimeError):
    pass


def issue_date_for(entry: dict) -> date:
    """When a snapshot's data became known: the source's own update time if it
    reported one, else when we fetched it."""
    stamp = entry.get("source_updated_at") or entry["fetched_at"]
    return datetime.fromisoformat(stamp).date()


def load_nhsn(
    con: duckdb.DuckDBPyConnection,
    csv_path: Path,
    issue_date: date,
    snapshot_id: str,
    source: str = "nhsn",
    table: str = "incoming",
) -> int:
    """Parse an NHSN HRD CSV into long format as table `table`. Returns row count."""
    con.execute(
        "CREATE OR REPLACE TEMP TABLE _raw AS SELECT * FROM read_csv(?, all_varchar = true, header = true)",
        [str(csv_path)],
    )
    cols = {r[0] for r in con.execute("DESCRIBE _raw").fetchall()}
    missing = [c for c in NHSN_REQUIRED_COLUMNS if c not in cols]
    if missing:
        raise SchemaError(f"{csv_path.name}: missing expected columns {missing}")

    selects = []
    for m in NHSN_METRICS:
        value = f"TRY_CAST(\"{m.column}\" AS DOUBLE)"
        if m.scale == "auto_fraction":
            value = f"CASE WHEN {value} > 1.5 THEN {value} / 100 ELSE {value} END"
        selects.append(f"SELECT geo, target_week, '{m.name}' AS metric, {value} AS value FROM _norm")

    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE _norm AS
        SELECT *,
            CASE upper(trim({NHSN_GEO_COLUMN})) WHEN 'USA' THEN 'US' ELSE upper(trim({NHSN_GEO_COLUMN})) END AS geo,
            CAST(TRY_CAST({NHSN_WEEK_COLUMN} AS TIMESTAMP) AS DATE) AS target_week
        FROM _raw
        -- keep states/DC/territories and the national total; drop HHS regions
        WHERE regexp_matches(trim({NHSN_GEO_COLUMN}), '^[A-Za-z]{{2}}$') OR upper(trim({NHSN_GEO_COLUMN})) = 'USA'
        """
    )
    bad_weeks = con.execute("SELECT count(*) FROM _norm WHERE target_week IS NULL").fetchone()[0]
    if bad_weeks:
        raise SchemaError(f"{csv_path.name}: {bad_weeks} rows with unparseable {NHSN_WEEK_COLUMN}")

    con.execute(
        f"""
        CREATE OR REPLACE TEMP TABLE {table} AS
        SELECT '{source}' AS source, metric, geo, target_week,
               DATE '{issue_date.isoformat()}' AS issue_date, value, '{snapshot_id}' AS snapshot_id
        FROM ({" UNION ALL ".join(selects)})
        -- blank cell = not reported. Not stored as a value; if the key was known
        -- before, store.append records its disappearance as a tombstone.
        WHERE value IS NOT NULL
        """
    )
    dupes = con.execute(
        f"SELECT count(*) FROM (SELECT 1 FROM {table} GROUP BY metric, geo, target_week HAVING count(*) > 1)"
    ).fetchone()[0]
    if dupes:
        raise SchemaError(f"{csv_path.name}: {dupes} duplicate (metric, geo, week) keys")
    return con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


# CDC's own Rt categories, stored as codes so the store stays numeric.
RT_CATEGORIES = {
    "Declining": -2, "Likely Declining": -1, "Not Changing": 0, "Likely Growing": 1, "Growing": 2,
}  # "Not Estimated" / "Data Unavailable": no row
RT_DISEASES = {"Influenza": "flu", "COVID-19": "covid", "RSV": "rsv"}


def load_rt(con: duckdb.DuckDBPyConnection, csv_path: Path, issue_date: date, snapshot_id: str,
            table: str = "incoming") -> int:
    """CDC Rt state nowcasts -> rt_category_<d>, rt_p_growing_<d>, rt_median_<d>,
    keyed by origin_date (stored in target_week)."""
    con.execute(
        "CREATE OR REPLACE TEMP TABLE _raw AS SELECT * FROM read_csv(?, all_varchar = true, header = true)",
        [str(csv_path)],
    )
    cols = {r[0] for r in con.execute("DESCRIBE _raw").fetchall()}
    missing = [c for c in ("origin_date", "state_code", "disease", "category", "p_growing", "median") if c not in cols]
    if missing:
        raise SchemaError(f"{csv_path.name}: missing expected columns {missing}")
    fips = " ".join(f"WHEN '{k}' THEN '{v}'" for k, v in config.FIPS_TO_ABBR.items())
    cats = " ".join(f"WHEN '{k.lower()}' THEN {v}" for k, v in RT_CATEGORIES.items())
    dis = " ".join(f"WHEN '{k}' THEN '{v}'" for k, v in RT_DISEASES.items())
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE _rt AS
        SELECT CASE lpad(trim(state_code), 2, '0') {fips} END AS geo,
               CAST(TRY_CAST(origin_date AS TIMESTAMP) AS DATE) AS target_week,
               CASE trim(disease) {dis} END AS d,
               CASE lower(trim(category)) {cats} END AS cat,
               TRY_CAST(p_growing AS DOUBLE) AS pg, TRY_CAST(median AS DOUBLE) AS med
        FROM _raw
    """)
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE {table} AS
        SELECT 'cdc_rt' AS source, metric, geo, target_week,
               DATE '{issue_date.isoformat()}' AS issue_date, value, '{snapshot_id}' AS snapshot_id
        FROM (
            SELECT geo, target_week, 'rt_category_' || d AS metric, CAST(cat AS DOUBLE) AS value FROM _rt
            UNION ALL SELECT geo, target_week, 'rt_p_growing_' || d, pg FROM _rt
            UNION ALL SELECT geo, target_week, 'rt_median_' || d, med FROM _rt
        )
        WHERE geo IS NOT NULL AND target_week IS NOT NULL AND metric IS NOT NULL AND value IS NOT NULL
    """)
    dupes = con.execute(
        f"SELECT count(*) FROM (SELECT 1 FROM {table} GROUP BY metric, geo, target_week HAVING count(*) > 1)"
    ).fetchone()[0]
    if dupes:
        raise SchemaError(f"{csv_path.name}: {dupes} duplicate (metric, geo, date) keys")
    return con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def apply_snapshot(con: duckdb.DuckDBPyConnection, folder: Path) -> dict[str, int]:
    """Stage one raw snapshot folder into `obs`. Returns rows added per source."""
    manifest = json.loads((folder / "manifest.json").read_text())
    added: dict[str, int] = {}
    for name in STAGED_SOURCES:
        entry = manifest["files"].get(name)
        if not entry or entry.get("error"):
            continue
        if name == "cdc_rt":
            load_rt(con, folder / entry["filename"], issue_date_for(entry), manifest["snapshot_id"])
        else:
            load_nhsn(con, folder / entry["filename"], issue_date_for(entry), manifest["snapshot_id"], source=name)
        added[name] = store.append(con)
        log.info("%s %s: %d rows added", manifest["snapshot_id"], name, added[name])
    return added


def rebuild(raw_root: Path | None = None) -> duckdb.DuckDBPyConnection:
    """Replay every raw snapshot in order into an empty store (reproducibility check)."""
    raw_root = raw_root or config.RAW
    con = store.connect(empty=True)
    for folder in sorted(p for p in raw_root.iterdir() if (p / "manifest.json").exists()):
        apply_snapshot(con, folder)
    return con
