"""Harmonise raw snapshots into the bitemporal store."""

from __future__ import annotations

import json
import logging
from datetime import date, datetime
from pathlib import Path

import duckdb

from . import config, levels, store
from .metrics import (
    NHSN_GEO_COLUMN,
    NHSN_METRICS,
    NHSN_REQUIRED_COLUMNS,
    NHSN_WEEK_COLUMN,
)

log = logging.getLogger(__name__)

STAGED_SOURCES = ("nhsn", "nhsn_prelim", "cdc_rt", "cdc_rt_hsa", "nssp_ed", "nssp_ed_state", "fluview_strains", "cdc_levels")  # census is snapshotted, staged later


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


def load_rt_hsa(con: duckdb.DuckDBPyConnection, csv_path: Path, issue_date: date, snapshot_id: str,
                table: str = "incoming") -> int:
    """CDC Rt by health service area -> rt_category_<d> for geo 'hsa:<code>',
    keyed by origin_date. 'Not Estimated' and 'Data Unavailable' give no row.
    An area with two different categories on one date (its counties disagree,
    which CDC's method should not produce) is dropped, not guessed."""
    con.execute(
        "CREATE OR REPLACE TEMP TABLE _raw AS SELECT * FROM read_csv(?, all_varchar = true, header = true)",
        [str(csv_path)],
    )
    cols = {r[0] for r in con.execute("DESCRIBE _raw").fetchall()}
    missing = [c for c in ("hsa_code", "disease", "category", "origin_date") if c not in cols]
    if missing:
        raise SchemaError(f"{csv_path.name}: missing expected columns {missing}")
    cats = " ".join(f"WHEN '{k.lower()}' THEN {v}" for k, v in RT_CATEGORIES.items())
    dis = " ".join(f"WHEN '{k}' THEN '{v}'" for k, v in RT_DISEASES.items())
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE _h AS
        SELECT 'hsa:' || lpad(trim(hsa_code), 3, '0') AS geo,
               CAST(TRY_CAST(origin_date AS TIMESTAMP) AS DATE) AS target_week,
               'rt_category_' || CASE trim(disease) {dis} END AS metric,
               CAST(CASE lower(trim(category)) {cats} END AS DOUBLE) AS value
        FROM _raw
        WHERE nullif(trim(hsa_code), '') IS NOT NULL
    """)
    conflicts = con.execute("""
        SELECT count(*) FROM (SELECT 1 FROM _h WHERE value IS NOT NULL
                              GROUP BY metric, geo, target_week HAVING count(DISTINCT value) > 1)
    """).fetchone()[0]
    if conflicts:
        log.warning("%s: %d area-dates with conflicting categories dropped", csv_path.name, conflicts)
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE {table} AS
        SELECT 'cdc_rt_hsa' AS source, metric, geo, target_week,
               DATE '{issue_date.isoformat()}' AS issue_date, any_value(value) AS value, '{snapshot_id}' AS snapshot_id
        FROM _h
        WHERE target_week IS NOT NULL AND metric IS NOT NULL AND value IS NOT NULL
        GROUP BY metric, geo, target_week
        HAVING count(DISTINCT value) = 1
    """)
    return con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


# our virus name -> (NSSP percent column, NSSP level column); CDC spells flu two ways
NSSP_VIRUS = {"covid": ("percent_visits_covid", "ed_covid_level"),
              "flu": ("percent_visits_influenza", "ed_flu_level"),
              "rsv": ("percent_visits_rsv", "ed_rsv_level")}


def load_nssp_ed(con: duckdb.DuckDBPyConnection, csv_path: Path, issue_date: date, snapshot_id: str,
                 table: str = "incoming", source: str = "nssp_ed") -> int:
    """CDC NSSP ED visits -> ed_level_<v> (0 = Very Low .. 4 = Very High) and
    ed_pct_<v> (% of ED visits), keyed by week_end. Area rows get geo
    'hsa:<code>'; statewide rows (hsa_nci_id 'All', fips = state FIPS x 1000)
    get the state's abbreviation. 'Limited Data' / 'Data Unavailable' levels
    give no row. A place with two different values for one week is dropped."""
    con.execute(
        "CREATE OR REPLACE TEMP TABLE _raw AS SELECT * FROM read_csv(?, all_varchar = true, header = true)",
        [str(csv_path)],
    )
    cols = {r[0] for r in con.execute("DESCRIBE _raw").fetchall()}
    need = ["hsa_nci_id", "week_end"] + [c for pair in NSSP_VIRUS.values() for c in pair]
    missing = [c for c in need if c not in cols]
    if missing:
        raise SchemaError(f"{csv_path.name}: missing expected columns {missing}")
    codes = " ".join(f"WHEN '{n.lower()}' THEN {i}" for i, n in enumerate(levels.NAMES))
    parts = []
    for v, (pct, lvl) in NSSP_VIRUS.items():
        parts.append(f"SELECT geo, target_week, 'ed_level_{v}' AS metric, "
                     f"CAST(CASE lower(trim({lvl})) {codes} END AS DOUBLE) AS value FROM _e")
        parts.append(f"SELECT geo, target_week, 'ed_pct_{v}', TRY_CAST({pct} AS DOUBLE) FROM _e")
    fips = " ".join(f"WHEN '{k}' THEN '{v}'" for k, v in config.FIPS_TO_ABBR.items())
    state_geo = (f"CASE lpad(CAST(TRY_CAST(fips AS INTEGER) // 1000 AS VARCHAR), 2, '0') {fips} END"
                 if "fips" in cols else "NULL")
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE _e AS
        SELECT *, CASE WHEN lower(trim(hsa_nci_id)) = 'all' THEN {state_geo}
                       ELSE 'hsa:' || lpad(trim(hsa_nci_id), 3, '0') END AS geo,
               CAST(TRY_CAST(week_end AS TIMESTAMP) AS DATE) AS target_week
        FROM _raw WHERE nullif(trim(hsa_nci_id), '') IS NOT NULL
    """)
    con.execute(f"CREATE OR REPLACE TEMP TABLE _el AS {' UNION ALL '.join(parts)}")
    conflicts = con.execute("""
        SELECT count(*) FROM (SELECT 1 FROM _el WHERE value IS NOT NULL
                              GROUP BY metric, geo, target_week HAVING count(DISTINCT value) > 1)
    """).fetchone()[0]
    if conflicts:
        log.warning("%s: %d area-weeks with conflicting values dropped", csv_path.name, conflicts)
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE {table} AS
        SELECT '{source}' AS source, metric, geo, target_week,
               DATE '{issue_date.isoformat()}' AS issue_date, any_value(value) AS value, '{snapshot_id}' AS snapshot_id
        FROM _el
        WHERE geo IS NOT NULL AND target_week IS NOT NULL AND value IS NOT NULL
        GROUP BY metric, geo, target_week
        HAVING count(DISTINCT value) = 1
    """)
    return con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


# FluView virus ids (public health labs) -> our metrics. Unsubtyped A and
# "subtyping not performed" are pooled; B lineages are pooled.
STRAIN_OF_VIRUS = {
    "AH1SWINE": "strain_h1n1pdm09", "AH3N2": "strain_h3", "AH5": "strain_h5",
    "B": "strain_b", "BVic": "strain_b", "BYam": "strain_b",
    "AUNSUB": "strain_a_unsubtyped", "A-Unk": "strain_a_unsubtyped",
}


# FluView reports two cities apart from their states; fold them back in.
FLUVIEW_CITY_TO_STATE = {"57": "36", "91": "06"}  # New York City -> NY, Los Angeles -> CA


def load_fluview(con: duckdb.DuckDBPyConnection, json_path: Path, issue_date: date, snapshot_id: str,
                 table: str = "incoming") -> int:
    """FluView public health lab counts, season to date, by state ->
    strain_<kind> metrics keyed by the newest week of the season (target_week).
    'US' is the sum of states."""
    raw = json.loads(json_path.read_text())
    try:
        virus = {v["virusid"]: v["description"] for v in raw["viruslist"] if v.get("labtypeid") == 1}
        fips = {x["stateid"]: str(x["statefips"]).strip() for x in raw["states"]}
        weeks = {m["mmwrid"]: m["weekend"] for m in raw["mmwr"]}
        last = raw["data"]["data"][-1]
        week = date.fromisoformat(weeks[last[0]][:10])
        lab = next(x for x in last[1] if x[0] == 1)  # public health labs
        regions = next(x for x in lab[1] if x[0] == 5)[1]  # states
    except (KeyError, StopIteration, IndexError, TypeError, ValueError) as exc:
        raise SchemaError(f"{json_path.name}: unexpected FluView layout ({exc})") from exc
    totals: dict[tuple[str, str], float] = {}
    for reg in regions:
        if not isinstance(reg, list) or len(reg) < 2:
            continue  # the feed carries the odd empty entry
        code = fips.get(reg[0], "").zfill(2)
        geo = config.FIPS_TO_ABBR.get(FLUVIEW_CITY_TO_STATE.get(code, code))
        if geo is None or not isinstance(reg[1], list):
            continue  # territories we don't cover
        for v in reg[1]:
            metric = STRAIN_OF_VIRUS.get(virus.get(v[0], ""))
            if metric is None or v[1] is None:
                continue
            for g in (geo, "US"):
                totals[(metric, g)] = totals.get((metric, g), 0.0) + float(v[1])
    rows = [("fluview_strains", m, g, week, issue_date, value, snapshot_id) for (m, g), value in totals.items()]
    con.execute(f"CREATE OR REPLACE TEMP TABLE {table} AS SELECT * FROM obs WHERE false")
    con.executemany(f"INSERT INTO {table} VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    return len(rows)


def load_cdc_levels(con: duckdb.DuckDBPyConnection, csv_path: Path, issue_date: date, snapshot_id: str,
                    table: str = "incoming") -> int:
    """CDC's published admission levels -> cdc_level_<virus> (0 = Very Low .. 4 = Very High)
    and the rate each was assigned from, cdc_level_rate_<virus>."""
    con.execute(
        "CREATE OR REPLACE TEMP TABLE _raw AS SELECT * FROM read_csv(?, all_varchar = true, header = true)",
        [str(csv_path)],
    )
    cols = {r[0] for r in con.execute("DESCRIBE _raw").fetchall()}
    need = [NHSN_GEO_COLUMN, NHSN_WEEK_COLUMN] + [
        f"totalconf{c}newadmper100k{s}" for c in levels.CDC_COLUMN.values() for s in ("", "level")]
    missing = [c for c in need if c not in cols]
    if missing:
        raise SchemaError(f"{csv_path.name}: missing expected columns {missing}")
    codes = " ".join(f"WHEN '{n.lower()}' THEN {i}" for i, n in enumerate(levels.NAMES))
    parts = []
    for v, c in levels.CDC_COLUMN.items():
        parts.append(f"SELECT geo, target_week, 'cdc_level_{v}' AS metric, "
                     f"CAST(CASE lower(trim(totalconf{c}newadmper100klevel)) {codes} END AS DOUBLE) AS value FROM _n")
        parts.append(f"SELECT geo, target_week, 'cdc_level_rate_{v}', TRY_CAST(totalconf{c}newadmper100k AS DOUBLE) FROM _n")
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE _n AS
        SELECT *, CASE upper(trim({NHSN_GEO_COLUMN})) WHEN 'USA' THEN 'US' ELSE upper(trim({NHSN_GEO_COLUMN})) END AS geo,
               CAST(TRY_CAST({NHSN_WEEK_COLUMN} AS TIMESTAMP) AS DATE) AS target_week
        FROM _raw
    """)
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE {table} AS
        SELECT 'cdc_levels' AS source, metric, geo, target_week,
               DATE '{issue_date.isoformat()}' AS issue_date, value, '{snapshot_id}' AS snapshot_id
        FROM ({" UNION ALL ".join(parts)})
        WHERE geo IS NOT NULL AND target_week IS NOT NULL AND value IS NOT NULL
    """)
    return con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def apply_snapshot(con: duckdb.DuckDBPyConnection, folder: Path) -> dict[str, int]:
    """Stage one raw snapshot folder into `obs`. Returns rows added per source."""
    manifest = json.loads((folder / "manifest.json").read_text())
    added: dict[str, int] = {}
    for name in STAGED_SOURCES:
        entry = manifest["files"].get(name)
        if not entry or entry.get("error"):
            continue
        if name == "fluview_strains":
            load_fluview(con, folder / entry["filename"], issue_date_for(entry), manifest["snapshot_id"])
        elif name == "cdc_levels":
            load_cdc_levels(con, folder / entry["filename"], issue_date_for(entry), manifest["snapshot_id"])
        elif name in ("nssp_ed", "nssp_ed_state"):
            load_nssp_ed(con, folder / entry["filename"], issue_date_for(entry), manifest["snapshot_id"], source=name)
        elif name == "cdc_rt_hsa":
            load_rt_hsa(con, folder / entry["filename"], issue_date_for(entry), manifest["snapshot_id"])
        elif name == "cdc_rt":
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
