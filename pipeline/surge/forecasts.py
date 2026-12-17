"""CDC forecast hub ensembles: fetch, keep raw, stage as versioned quantiles.

forecasts.parquet columns:
    source          'flusight' | 'covidhub' | 'rsvhub'
    target          'flu_admissions' | 'covid_admissions' | 'rsv_admissions'
    geo             postal code or 'US'
    reference_date  hub round (Saturday)
    horizon         0..3
    target_week     week-ending date forecast
    quantile        0.01..0.99
    value           admissions
    issue_date      when the forecast is treated as known (= reference_date; see below)
    sha256          of the raw file it came from

Issue date: ensembles are published mid-week, a few days *before* their
Saturday reference date. Treating them as known only from the reference date
is a day or two conservative, which can only make backtests look worse, never
leak the future.

Forecasts are not revised after publication, so "as of t" is simply the latest
reference date with issue_date <= t.

trends.parquet (table `fct`) holds FluSight's rate-trend target ("wk flu hosp
rate change"): the ensemble's probability for each of five categories
(large_decrease, decrease, stable, increase, large_increase) of change in the
weekly flu admission rate from the last reported week to the target week. Columns
as forecasts.parquet, with `category` in place of `quantile` and a probability
as `value`. Rounds before trends.parquet existed are backfilled from the hub.
"""

from __future__ import annotations

import csv
import hashlib
import io
import logging
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import duckdb
import httpx

from . import config
from .sources import client

log = logging.getLogger(__name__)

SCHEMA = """
    source VARCHAR, target VARCHAR, geo VARCHAR, reference_date DATE, horizon INTEGER,
    target_week DATE, quantile DOUBLE, value DOUBLE, issue_date DATE, sha256 VARCHAR
"""


TREND_SCHEMA = """
    source VARCHAR, geo VARCHAR, reference_date DATE, horizon INTEGER, target_week DATE,
    category VARCHAR, value DOUBLE, issue_date DATE, sha256 VARCHAR
"""
TREND_TARGET = "wk flu hosp rate change"
TREND_CATEGORIES = ("large_decrease", "decrease", "stable", "increase", "large_increase")


@dataclass(frozen=True)
class Hub:
    source: str
    base_url: str
    model: str
    hub_target: str
    target: str
    first_reference_date: date  # first round in the live hub repo; earlier seasons are in hubverse archives

    def url(self, ref: date) -> str:
        return f"{self.base_url}/model-output/{self.model}/{ref.isoformat()}-{self.model}.csv"


HUBS = (
    Hub(
        source="flusight",
        base_url="https://raw.githubusercontent.com/cdcepi/FluSight-forecast-hub/main",
        model="FluSight-ensemble",
        hub_target="wk inc flu hosp",
        target="flu_admissions",
        first_reference_date=date(2023, 10, 14),
    ),
    # M2. CDC's COVID-19 and RSV hubs use the same hubverse layout. Their
    # ensembles are thinner than FluSight's (about 8 and 10 modelling groups).
    Hub(
        source="covidhub",
        base_url="https://raw.githubusercontent.com/CDCgov/covid19-forecast-hub/main",
        model="CovidHub-ensemble",
        hub_target="wk inc covid hosp",
        target="covid_admissions",
        first_reference_date=date(2024, 11, 23),
    ),
    Hub(
        source="rsvhub",
        base_url="https://raw.githubusercontent.com/CDCgov/rsv-forecast-hub/main",
        model="RSVHub-ensemble",
        hub_target="wk inc rsv hosp",
        target="rsv_admissions",
        first_reference_date=date(2025, 9, 27),
    ),
)


def saturdays(start: date, end: date) -> list[date]:
    d = start + timedelta(days=(5 - start.weekday()) % 7)
    out = []
    while d <= end:
        out.append(d)
        d += timedelta(days=7)
    return out


def parse(hub: Hub, body: bytes, sha: str) -> list[tuple]:
    rows = []
    for r in csv.DictReader(io.StringIO(body.decode("utf-8"))):
        if r["target"] != hub.hub_target or r["output_type"] != "quantile":
            continue
        geo = config.FIPS_TO_ABBR.get(r["location"])
        if geo is None:
            continue
        ref = date.fromisoformat(r["reference_date"])
        rows.append(
            (
                hub.source,
                hub.target,
                geo,
                ref,
                int(r["horizon"]),
                date.fromisoformat(r["target_end_date"]),
                float(r["output_type_id"]),
                float(r["value"]),
                ref,
                sha,
            )
        )
    return rows


def parse_trend(hub: Hub, body: bytes, sha: str) -> list[tuple]:
    """FluSight rate-trend pmf rows. Other hubs have no such target: returns []."""
    rows = []
    for r in csv.DictReader(io.StringIO(body.decode("utf-8"))):
        if r["target"] != TREND_TARGET or r["output_type"] != "pmf" or r["output_type_id"] not in TREND_CATEGORIES:
            continue
        geo = config.FIPS_TO_ABBR.get(r["location"])
        if geo is None:
            continue
        ref = date.fromisoformat(r["reference_date"])
        rows.append((hub.source, geo, ref, int(r["horizon"]), date.fromisoformat(r["target_end_date"]),
                     r["output_type_id"], float(r["value"]), ref, sha))
    return rows


def connect(path: Path | None = None) -> duckdb.DuckDBPyConnection:
    path = path or config.FORECASTS
    con = duckdb.connect()
    load_into(con, path)
    return con


def load_into(con: duckdb.DuckDBPyConnection, path: Path | None = None, trends: Path | None = None) -> None:
    path = path or config.FORECASTS
    trends = trends or path.with_name(config.TRENDS.name)
    con.execute(f"CREATE TABLE IF NOT EXISTS fc ({SCHEMA})")
    con.execute(f"CREATE TABLE IF NOT EXISTS fct ({TREND_SCHEMA})")
    if path.exists():
        con.execute("INSERT INTO fc SELECT * FROM read_parquet(?)", [str(path)])
    if trends.exists():
        con.execute("INSERT INTO fct SELECT * FROM read_parquet(?)", [str(trends)])


def save(con: duckdb.DuckDBPyConnection, path: Path | None = None) -> None:
    path = path or config.FORECASTS
    path.parent.mkdir(parents=True, exist_ok=True)
    for table, order, dest in (("fc", "quantile", path), ("fct", "category", path.with_name(config.TRENDS.name))):
        tmp = dest.with_suffix(".parquet.tmp")
        con.execute(
            f"COPY (SELECT * FROM {table} ORDER BY source, reference_date, geo, horizon, {order}) "
            f"TO '{tmp}' (FORMAT PARQUET, COMPRESSION ZSTD)"
        )
        tmp.replace(dest)


def _insert_trends(con: duckdb.DuckDBPyConnection, rows: list[tuple]) -> None:
    if rows:
        con.executemany(f"INSERT INTO fct VALUES ({', '.join('?' * 9)})", rows)


def update(con: duckdb.DuckDBPyConnection, today: date, http: httpx.Client | None = None) -> int:
    """Fetch every hub round not yet stored, up to today. Returns rounds added."""
    added = 0
    own = http is None
    http = http or client()
    try:
        for hub in HUBS:
            have = {
                r[0] for r in con.execute("SELECT DISTINCT reference_date FROM fc WHERE source = ?", [hub.source]).fetchall()
            }
            # Off-season rounds 404; only re-ask for dates after the newest round we hold.
            newest = max(have, default=hub.first_reference_date - timedelta(days=7))
            for ref in saturdays(newest + timedelta(days=1), today + timedelta(days=7)):
                resp = http.get(hub.url(ref))
                if resp.status_code == 404:
                    continue
                resp.raise_for_status()
                sha = hashlib.sha256(resp.content).hexdigest()
                raw = config.RAW / "hubs" / hub.source / f"{ref.isoformat()}.csv"
                raw.parent.mkdir(parents=True, exist_ok=True)
                raw.write_bytes(resp.content)
                rows = parse(hub, resp.content, sha)
                if rows:
                    con.executemany(f"INSERT INTO fc VALUES ({', '.join('?' * 10)})", rows)
                    _insert_trends(con, parse_trend(hub, resp.content, sha))
                    added += 1
                    log.info("%s %s: %d quantile rows", hub.source, ref, len(rows))
        added += backfill_trends(con, http)
    finally:
        if own:
            http.close()
    return added


def backfill_trends(con: duckdb.DuckDBPyConnection, http: httpx.Client) -> int:
    """Fetch the trend rows of FluSight rounds stored before trends.parquet existed.
    Uses the raw copy when this run has one, else the hub. Returns rounds filled."""
    hub = next(h for h in HUBS if h.source == "flusight")
    missing = [r[0] for r in con.execute("""
        SELECT DISTINCT reference_date FROM fc WHERE source = 'flusight'
        EXCEPT SELECT DISTINCT reference_date FROM fct WHERE source = 'flusight' ORDER BY 1
    """).fetchall()]
    filled = 0
    for ref in missing:
        raw = config.RAW / "hubs" / hub.source / f"{ref.isoformat()}.csv"
        if raw.exists():
            body = raw.read_bytes()
        else:
            resp = http.get(hub.url(ref))
            if resp.status_code == 404:
                continue
            body = resp.raise_for_status().content
        rows = parse_trend(hub, body, hashlib.sha256(body).hexdigest())
        _insert_trends(con, rows)
        filled += bool(rows)
    if missing:
        log.info("trend backfill: %d of %d FluSight rounds", filled, len(missing))
    return filled


def as_of_sql(as_of: date | None, source: str) -> str:
    """The latest round known at end of day `as_of`."""
    cond = f"AND issue_date <= DATE '{as_of.isoformat()}'" if as_of else ""
    return f"""
        SELECT * FROM fc WHERE source = '{source}' AND reference_date = (
            SELECT max(reference_date) FROM fc WHERE source = '{source}' {cond}
        )
    """
