"""Quality gates. Any 'fail' blocks publishing; last week's site stays live."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date

import duckdb

from . import config, hsa_geo, levels, store


@dataclass
class Gate:
    name: str
    status: str  # pass | warn | fail
    detail: str


def run(con: duckdb.DuckDBPyConnection, rows_added: int, today: date) -> list[Gate]:
    con.execute(f"CREATE OR REPLACE TEMP VIEW known AS {store.as_of_sql(source='nhsn')}")
    gates: list[Gate] = []

    latest_week = con.execute("SELECT max(target_week) FROM known").fetchone()[0]
    if latest_week is None:
        return [Gate("non_empty", "fail", "store has no NHSN data")]

    # 1. Recency: NHSN publishes the week ending the previous Saturday.
    lag = (today - latest_week).days
    gates.append(Gate("recency", "pass" if lag <= 14 else "fail", f"latest week {latest_week}, {lag} days old"))

    # 2. Coverage: every state reports occupancy in the latest week.
    present = {
        r[0]
        for r in con.execute(
            "SELECT geo FROM known WHERE metric = 'inpatient_beds_occupied' AND target_week = ?", [latest_week]
        ).fetchall()
    }
    missing = sorted(set(config.STATES) - present)
    status = "pass" if not missing else ("warn" if len(missing) <= 5 else "fail")
    gates.append(Gate("state_coverage", status, f"missing: {', '.join(missing) or 'none'}"))

    # 3. Plausibility: occupied <= ~beds (small overshoot happens with weekly means).
    bad = con.execute(
        """
        SELECT o.geo, round(o.value / b.value, 3) FROM known o JOIN known b USING (geo, target_week)
        WHERE o.metric = 'inpatient_beds_occupied' AND b.metric = 'inpatient_beds'
          AND o.target_week = ? AND (b.value <= 0 OR o.value / b.value NOT BETWEEN 0.2 AND 1.1)
        """,
        [latest_week],
    ).fetchall()
    status = "pass" if not bad else ("warn" if len(bad) <= 3 else "fail")
    gates.append(Gate("occupancy_plausible", status, f"implausible: {bad or 'none'}"))

    # 4. Mass revision/deletion usually means a broken feed, not a real revision.
    total = con.execute("SELECT count(*) FROM known").fetchone()[0]
    share = rows_added / max(total, 1)
    status = "pass" if share <= 0.10 else ("warn" if share <= 0.30 else "fail")
    if con.execute("SELECT count(DISTINCT issue_date) FROM obs WHERE source = 'nhsn'").fetchone()[0] <= 1:
        status = "pass"  # first ever load: everything is new
    gates.append(Gate("revision_volume", status, f"{rows_added} rows changed ({share:.1%} of known)"))

    # 5. Our computed occupancy must match CDC's own published figure.
    diffs = con.execute(
        """
        SELECT o.geo, round(o.value / b.value - c.value, 4) AS diff
        FROM known o JOIN known b USING (geo, target_week) JOIN known c USING (geo, target_week)
        WHERE o.metric = 'inpatient_beds_occupied' AND b.metric = 'inpatient_beds'
          AND c.metric = 'cdc_published_inpatient_occupancy' AND o.target_week = ? AND b.value > 0
          AND abs(o.value / b.value - c.value) > 0.005
        """,
        [latest_week],
    ).fetchall()
    status = "pass" if not diffs else ("warn" if len(diffs) <= 3 else "fail")
    gates.append(Gate("matches_cdc_published", status, f"states differing by >0.5pt: {diffs or 'none'}"))

    # 6. National week-on-week jump in occupied beds.
    nat = con.execute(
        """
        SELECT value FROM known WHERE geo = 'US' AND metric = 'inpatient_beds_occupied'
        ORDER BY target_week DESC LIMIT 2
        """
    ).fetchall()
    if len(nat) == 2 and nat[1][0]:
        jump = nat[0][0] / nat[1][0] - 1
        gates.append(Gate("national_jump", "pass" if abs(jump) <= 0.25 else "warn", f"{jump:+.1%} week on week"))

    # 7. Our copy of CDC's level cut-offs must still reproduce CDC's published
    #    levels (recent 8 weeks). A mismatch means CDC changed its thresholds.
    gates.append(_level_thresholds_gate(con))
    gates.append(_hsa_map_gate(con))

    return gates


def _level_thresholds_gate(con: duckdb.DuckDBPyConnection) -> Gate:
    rows = con.execute(f"""
        WITH k AS ({store.as_of_sql(source='cdc_levels')})
        SELECT geo, target_week, regexp_extract(metric, '([a-z]+)$', 1) AS v,
               max(value) FILTER (metric LIKE 'cdc_level_rate%'),
               max(value) FILTER (metric NOT LIKE 'cdc_level_rate%')
        FROM k WHERE target_week > (SELECT max(target_week) FROM k) - INTERVAL 56 DAY
        GROUP BY ALL
    """).fetchall()
    if not rows:
        return Gate("cdc_level_thresholds", "pass", "no published CDC levels in store")
    cuts = levels.thresholds()
    bad = sorted({(g, v) for g, _, v, rate, lvl in rows
                  if rate is not None and lvl is not None and (v, g) in cuts and levels.disagrees(rate, int(lvl), cuts[(v, g)])})
    return Gate("cdc_level_thresholds", "pass" if not bad else "warn",
                f"{len(rows)} state-weeks checked; not reproduced: {bad or 'none'}"
                + (f" (CDC may have changed its cut-offs; ours copied {levels.THRESHOLDS_COPIED})" if bad else ""))


def _hsa_map_gate(con: duckdb.DuckDBPyConnection) -> Gate:
    """CDC's areas in the newest area-level data (Rt and ED visits) must all be drawn by the committed map
    files (site/hsa/), or the popup silently shows them as missing. A mismatch
    means CDC changed its county-to-area assignment: re-run `surge hsa-geo`."""
    drawn = hsa_geo.known_codes()
    codes = {r[0].removeprefix("hsa:") for src in ("cdc_rt_hsa", "nssp_ed") for r in con.execute(f"""
        WITH k AS ({store.as_of_sql(source=src)})
        SELECT DISTINCT geo FROM k WHERE target_week = (SELECT max(target_week) FROM k)
    """).fetchall()}
    if not codes:
        return Gate("hsa_map_current", "pass", "no area-level data yet")
    if drawn is None:
        return Gate("hsa_map_current", "warn", "site/hsa/index.json missing: run surge hsa-geo")
    extra = sorted(codes - drawn)
    return Gate("hsa_map_current", "warn" if extra else "pass",
                f"{len(codes)} areas with estimates; not on the map: {', '.join(extra[:10]) or 'none'}")


def summarise(gates: list[Gate]) -> dict:
    worst = "fail" if any(g.status == "fail" for g in gates) else "warn" if any(g.status == "warn" for g in gates) else "pass"
    return {"status": worst, "gates": [asdict(g) for g in gates]}
