"""Holiday calendar for the non-flu share of beds (decision log entry 9 follow-up).

Every year the non-flu share drops in Thanksgiving week (about 3-4 points
nationally) and in the week containing Christmas (4-10 points), then climbs
back over early January as postponed care returns. The M1 baseline held the
share flat and treated these swings as noise; the 2026-12-17 backtest showed
the 80% band covering only 64% of outcomes in December and January.

Method
------
Weeks are matched across years by *holiday position*, not by date:
Thanksgiving week ±1, Christmas week −3..+6, otherwise ISO week. For a
forecast from week t0 to target week w, each past season contributes the
change in the share between the weeks holding the same positions:

    d_y = share(w_y) − share(t0_y)

The expected shift is the mean of d_y over past seasons (state mean shrunk
towards the national one). The baseline's uncertainty is then re-estimated
from what is left once the calendar is removed (`residual_sigmas`), so the
holiday swings are no longer counted as noise. Only seasons from
FIRST_SEASON on are used.

The share used for the calendar is the *non-respiratory* share
(occupied − flu − COVID-19 − RSV) / beds, so COVID-19 waves in early seasons
(the Omicron January of 2022) are not mistaken for a holiday rebound.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from statistics import mean, pstdev

import duckdb

from . import config, store

# 2020-21 and 2021-22 are excluded: COVID-19 waves displaced ordinary care
# (the non-respiratory share fell ~12 points in January 2022), which taught
# the calendar a January collapse that never recurred. Backtest 2026-12-17.
FIRST_SEASON = 2022
# Which share the calendar learns from: "nonflu" (everything but flu, so the
# usual winter COVID-19/RSV rise is included) or "nonresp" (holidays only).
CALENDAR_SERIES = "nonresp"
SHRINK_YEARS = 2.0  # pseudo-years of national pattern blended into each state's
MIN_YEARS = 2


def _saturday_on_or_after(d: date) -> date:
    return d + timedelta(days=(5 - d.weekday()) % 7)


def _season(w: date) -> int:
    return w.year if w.month >= 7 else w.year - 1


def anchors(season: int) -> tuple[date, date]:
    """Week-ending Saturdays of Thanksgiving week and Christmas week."""
    nov1 = date(season, 11, 1)
    thanksgiving = nov1 + timedelta(days=(3 - nov1.weekday()) % 7 + 21)  # 4th Thursday
    return _saturday_on_or_after(thanksgiving), _saturday_on_or_after(date(season, 12, 25))


def key(w: date) -> tuple:
    tg, xmas = anchors(_season(w))
    dt, dx = (w - tg).days // 7, (w - xmas).days // 7
    if -1 <= dt <= 1:
        return ("T", dt)
    if -3 <= dx <= 6:
        return ("X", dx)
    return ("W", w.isocalendar().week)


def same_position(w: date, season: int) -> date:
    """The week in `season` holding the same holiday position as week `w`."""
    k = key(w)
    tg, xmas = anchors(season)
    if k[0] == "T":
        return tg + timedelta(days=7 * k[1])
    if k[0] == "X":
        return xmas + timedelta(days=7 * k[1])
    shift = season - _season(w)
    cand = w + timedelta(days=364 * shift)
    for adj in (0, 7, -7):
        if (cand + timedelta(days=adj)).isocalendar().week == k[1]:
            return cand + timedelta(days=adj)
    return cand


def touches_holiday(t0: date, w: date) -> bool:
    """True when the forecast starts or ends in a Thanksgiving or Christmas window."""
    return key(t0)[0] != "W" or key(w)[0] != "W"


@dataclass
class Shift:
    mean: float = 0.0  # expected change in the non-flu share, t0 -> target
    spread: float = 0.0  # between-year sd of that change
    years: int = 0


def _in_gap(d: date) -> bool:
    return config.VOLUNTARY_GAP[0] <= d <= config.VOLUNTARY_GAP[1]


@dataclass
class Series:
    nonresp: dict[str, dict[date, float]]  # (occupied − flu − COVID − RSV) / beds: drives the calendar
    nonflu: dict[str, dict[date, float]]  # (occupied − flu) / beds: what the model projects

    def calendar(self, geo: str) -> dict[date, float]:
        return getattr(self, CALENDAR_SERIES).get(geo, {})


def load_series(con: duckdb.DuckDBPyConnection, as_of: date | None, source: str = "nhsn") -> Series:
    rows = con.execute(f"""
        WITH known AS ({store.as_of_sql(as_of, source=source)}),
        w AS (
            SELECT geo, target_week,
                max(value) FILTER (metric = 'inpatient_beds_occupied') AS occ,
                coalesce(max(value) FILTER (metric = 'flu_inpatients'), 0) AS flu,
                coalesce(max(value) FILTER (metric = 'covid_inpatients'), 0)
                  + coalesce(max(value) FILTER (metric = 'rsv_inpatients'), 0) AS cr,
                nullif(max(value) FILTER (metric = 'inpatient_beds'), 0) AS beds
            FROM known GROUP BY ALL
        )
        SELECT geo, target_week, (occ - flu - cr) / beds, (occ - flu) / beds FROM w
        WHERE occ IS NOT NULL AND beds IS NOT NULL
    """).fetchall()
    out = Series({}, {})
    for geo, wk, nr, nf in rows:
        if not _in_gap(wk):
            out.nonresp.setdefault(geo, {})[wk] = nr
            out.nonflu.setdefault(geo, {})[wk] = nf
    return out


def _changes(series: dict[date, float], t0: date, w: date, before: date | None = None) -> list[float]:
    """d_y for every other season holding both positions, ending before `before`
    (default t0: no peeking at the season being forecast)."""
    before = before or t0
    out = []
    for season in range(_season(before), FIRST_SEASON - 1, -1):
        if season == _season(t0):
            continue
        a, b = same_position(t0, season), same_position(w, season)
        if b >= before:
            continue
        if a in series and b in series:
            out.append(series[b] - series[a])
    return out


def shift(series: dict[date, float], national: dict[date, float], t0: date, w: date,
          before: date | None = None) -> Shift:
    own, nat = _changes(series, t0, w, before), _changes(national, t0, w, before)
    if len(nat) < MIN_YEARS:
        return Shift()
    m_nat = mean(nat)
    if len(own) >= MIN_YEARS:
        m = (len(own) * mean(own) + SHRINK_YEARS * m_nat) / (len(own) + SHRINK_YEARS)
        spread = pstdev(own)
        n = len(own)
    else:
        m, spread, n = m_nat, pstdev(nat), len(nat)
    return Shift(mean=m, spread=spread, years=n)


def residual_sigmas(cal: Series, geo: str, t0: date, ks=(1, 2, 3), lookback_weeks: int = 104,
                    end_lag_days: int = 14, baseline: str = "nonflu") -> list[float] | None:
    """Per-k sd of the baseline share's k-week change AFTER removing the
    calendar shift: the wobble left once holidays are accounted for.
    baseline is "nonflu" (M1: everything but flu) or "nonresp" (M2: everything
    but flu, COVID-19 and RSV). Calendar shifts for past start weeks use other
    seasons' data up to t0."""
    nf = getattr(cal, baseline).get(geo, {})
    nr, nat = cal.calendar(geo), cal.calendar("US")
    if not nf:
        return None
    last = max(nf)
    out = []
    for k in ks:
        res = []
        for t in nf:
            w = t + timedelta(days=7 * k)
            if t <= last - timedelta(days=7 * lookback_weeks) or w > last - timedelta(days=end_lag_days):
                continue
            if w not in nf:
                continue
            res.append(nf[w] - nf[t] - shift(nr, nat, t, w, before=t0).mean)
        if len(res) < 20:
            return None
        m = mean(res)
        out.append((sum((r - m) ** 2 for r in res) / (len(res) - 1)) ** 0.5)
    return out
