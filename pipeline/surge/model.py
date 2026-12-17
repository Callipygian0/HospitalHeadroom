"""Flu-only outlook (milestone M1): beds-occupied projection and exceedance.

For each state, as of a date:

1. Length of stay (Little's law). Over the last 8 weeks,
       L_raw = sum(flu inpatients, weekly mean) / sum(flu admissions, weekly total)
   which is the mean stay in *weeks*. Small states are pulled towards the
   national figure:  L = (A * L_raw + K * L_nat) / (A + K),  A = 8-week admissions.

2. Projection. CDC's ensemble gives quantiles of weekly flu admissions. Beds
   occupied by flu ≈ L × admissions (a monotone map, so quantiles carry over).
       occupancy_q = non_flu_share + L × admissions_q / beds
   where non_flu_share is the current share of beds occupied by everything
   except flu, and beds is staffed capacity from a *matured* week (the newest
   week is under-reported; see docs/findings/2026-12-17-phase0-data.md).

   The non-flu share starts from today's value and follows its usual holiday
   movement (seasonal.py: Thanksgiving/Christmas calendar from past seasons).
   It is NOT treated as fixed: it moves by 2-3 percentage
   points over 1-3 weeks, as much as flu's entire share of beds. Its k-week
   change is modelled as Normal(0, sigma_k), with sigma_k the state's own
   historical standard deviation of k-week changes after removing the
   holiday calendar (last 2 years, voluntary-reporting gap excluded), plus the
   between-year spread of the holiday move for forecasts touching a holiday
   window; assumed independent of the flu forecast error.

3. Exceedance. For a threshold θ, P_h = P(occupancy at week h > θ), read off the
   interpolated quantiles. The chance of crossing *within* N weeks is bounded
   without any assumption about how weeks are linked:
       max_h P_h  <=  P(within N)  <=  min(1, sum_h P_h)
   The lower bound (equal to "forecast errors move together across weeks")
   is the headline, shown as "at least"; the upper bound as "could be as high
   as" (docs/backtest/2026-12-17-headline.md).

Probabilities beyond the ensemble's outermost quantiles (1% and 99%) are
reported as 0.01 / 0.99 and should be displayed as "<1%" / ">99%".
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass, field
from datetime import date, timedelta
from statistics import NormalDist

import duckdb

from . import config, forecasts, seasonal, store

LOS_WINDOW_WEEKS = 8
LOS_SHRINK_K = 400.0  # admissions; pseudo-count pulling small states to national LoS
LOS_BOUNDS_WEEKS = (2 / 7, 14 / 7)  # clamp to 2–14 days
CAPACITY_LAG_WEEKS = 2  # use beds from a week old enough to be near-fully reported
DEFAULT_THRESHOLDS = (0.80, 0.85, 0.90, 0.95)
SIGMA_LOOKBACK_WEEKS = 104
SIGMA_FLOOR = 0.005  # never claim the baseline is steadier than half a point
N_NODES = 41
_NODES = [NormalDist().inv_cdf((i + 0.5) / N_NODES) for i in range(N_NODES)]
WINDOWS = (1, 2, 3)
P_FLOOR, P_CEIL = 0.01, 0.99


# ---------------------------------------------------------------- pure maths


def exceedance(levels: list[float], values: list[float], x: float) -> float:
    """P(X > x) from quantiles (levels ascending), linear between quantiles."""
    vals = list(values)
    for i in range(1, len(vals)):  # enforce monotone (ensembles occasionally tie)
        vals[i] = max(vals[i], vals[i - 1])
    if x < vals[0]:
        return 1 - levels[0]
    if x >= vals[-1]:
        return 1 - levels[-1]
    i = bisect.bisect_right(vals, x) - 1  # vals[i] <= x < vals[i+1]
    lo_v, hi_v = vals[i], vals[i + 1]
    frac = 0.0 if hi_v == lo_v else (x - lo_v) / (hi_v - lo_v)
    cdf = levels[i] + frac * (levels[i + 1] - levels[i])
    return 1 - cdf


def mixture_exceedance(levels: list[float], values: list[float], sigma: float, x: float) -> float:
    """P(F + Z > x), F given by quantiles, Z ~ Normal(0, sigma) independent."""
    if sigma <= 0:
        return exceedance(levels, values, x)
    return sum(exceedance(levels, values, x - sigma * z) for z in _NODES) / N_NODES


def within_bounds(ps: list[float]) -> tuple[float, float] | None:
    """Bounds on P(cross at any of these weeks) from per-week probabilities."""
    if not ps:
        return None
    return max(ps), min(1.0, sum(ps))


def _monotone(values: list[float]) -> list[float]:
    out = list(values)
    for i in range(1, len(out)):
        out[i] = max(out[i], out[i - 1])
    return out


def quantile_at(levels: list[float], values: list[float], u: float) -> float:
    """Inverse of exceedance(): linear between quantiles, flat beyond the outermost."""
    vals = _monotone(values)
    if u <= levels[0]:
        return vals[0]
    if u >= levels[-1]:
        return vals[-1]
    i = bisect.bisect_right(levels, u) - 1
    frac = (u - levels[i]) / (levels[i + 1] - levels[i])
    return vals[i] + frac * (vals[i + 1] - vals[i])


COMBINE_GRID = 100  # points per distribution when adding independent viruses


def combine_together(parts: list[list[float]]) -> list[float]:
    """Quantiles of a sum whose parts move together (comonotone): add level by level."""
    return [sum(v) for v in zip(*(_monotone(p) for p in parts))]


def combine_independent(levels: list[float], parts: list[list[float]], n: int = COMBINE_GRID) -> list[float]:
    """Quantiles of a sum of independent parts, each given by quantiles at `levels`.
    Each part is discretised at n equal-probability points; parts are added
    pairwise and the result re-read at n points, then at `levels`. With
    n = 100 the outermost (1%/99%) quantiles come out ~0.06 sd too narrow;
    those tails sit at the reported 1% floor anyway."""
    us = [(i + 0.5) / n for i in range(n)]
    acc = [quantile_at(levels, parts[0], u) for u in us]
    for part in parts[1:]:
        pts = [quantile_at(levels, part, u) for u in us]
        sums = sorted(a + b for a in acc for b in pts)
        m = len(sums)
        acc = [sums[min(m - 1, int(u * m))] for u in us]
    return [quantile_at(us, acc, lv) for lv in levels]


def shrunk_los(adm: float, los_raw: float | None, los_nat: float) -> float:
    if los_raw is None or adm <= 0:
        los = los_nat
    else:
        los = (adm * los_raw + LOS_SHRINK_K * los_nat) / (adm + LOS_SHRINK_K)
    return min(max(los, LOS_BOUNDS_WEEKS[0]), LOS_BOUNDS_WEEKS[1])


VIRUSES = ("flu", "covid", "rsv")
# viruses taken out of the baseline -> seasonal.Series attribute holding that baseline
BASELINES = {("flu",): "nonflu", VIRUSES: "nonresp"}


def los_by_virus(
    con: duckdb.DuckDBPyConnection, as_of: date | None = None, source: str = "nhsn"
) -> dict[str, dict[str, float]]:
    """Length of stay in weeks, {virus: {geo: L}}, by the same rule as flu (M1):
    Little's law over the 8 weeks to each state's newest occupancy week, shrunk
    towards the national figure by LOS_SHRINK_K admissions, clamped to 2-14 days.
    States with no usable census or admissions get the national figure; if even
    national is missing, ~5 days. M2 step 2; see
    docs/findings/2026-12-17-los-by-virus.md."""
    mets = ", ".join(f"'{v}_inpatients', '{v}_admissions'" for v in VIRUSES)
    # a week counts for a virus only if both its census and admissions are in
    sql = f"""
    WITH known AS ({store.as_of_sql(as_of, source=source)}),
    t0 AS (
        SELECT geo, max(target_week) AS t0 FROM known
        WHERE metric = 'inpatient_beds_occupied' AND value IS NOT NULL GROUP BY geo
    ),
    w AS (
        SELECT k.geo, k.target_week,
            {", ".join(f"max(value) FILTER (metric = '{v}_inpatients') AS {v}_p, max(value) FILTER (metric = '{v}_admissions') AS {v}_a" for v in VIRUSES)}
        FROM known k JOIN t0 USING (geo)
        WHERE k.metric IN ({mets}) AND k.target_week > t0.t0 - INTERVAL {LOS_WINDOW_WEEKS * 7} DAY
          AND k.target_week <= t0.t0
        GROUP BY ALL
    )
    SELECT geo, {", ".join(f"sum({v}_p) FILTER ({v}_p IS NOT NULL AND {v}_a IS NOT NULL), sum({v}_a) FILTER ({v}_p IS NOT NULL AND {v}_a IS NOT NULL)" for v in VIRUSES)}
    FROM w GROUP BY geo
    """
    rows = {r[0]: r[1:] for r in con.execute(sql).fetchall()}
    out: dict[str, dict[str, float]] = {}
    for i, v in enumerate(VIRUSES):
        nat = rows.get("US")
        pts_n, adm_n = (nat[2 * i], nat[2 * i + 1]) if nat else (None, None)
        los_nat = (pts_n / adm_n) if (pts_n is not None and adm_n) else 0.7
        out[v] = {
            geo: shrunk_los(r[2 * i + 1] or 0, (r[2 * i] / r[2 * i + 1]) if (r[2 * i] is not None and r[2 * i + 1]) else None, los_nat)
            for geo, r in rows.items()
        }
    return out


# ---------------------------------------------------------------- data access


@dataclass
class StateOutlook:
    geo: str
    observed_week: date
    occupancy_now: float | None
    flu_share_now: float | None
    # the baseline: share of beds occupied by everything except the modelled
    # viruses (M1: all but flu; M2: all but flu, COVID-19 and RSV)
    non_flu_share: float | None
    capacity_beds: float | None
    los_weeks: float
    reporting_share: float | None
    # coverage of the week used for capacity: late reports have mostly arrived,
    # so this, not the newest week's, decides the low-coverage flag
    reporting_share_matured: float | None = None
    reference_date: date | None = None
    weeks: list[date] = field(default_factory=list)
    levels: list[float] = field(default_factory=list)
    occupancy_quantiles: list[list[float]] = field(default_factory=list)  # [week][level], flu uncertainty only
    sigmas: list[float] = field(default_factory=list)  # [week], non-flu baseline uncertainty
    seasonal_shift: list[float] = field(default_factory=list)  # [week], expected holiday move in non-flu share
    seasonal_spread: list[float] = field(default_factory=list)  # [week], between-year sd of that move
    virus_share_now: dict[str, float] = field(default_factory=dict)
    los_by_virus: dict[str, float] = field(default_factory=dict)
    # M2 only: [week][level] with the viruses independent (the lower end);
    # occupancy_quantiles then holds them moving together (the headline)
    occupancy_quantiles_independent: list[list[float]] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)

    def _quantiles(self, independent: bool) -> list[list[float]]:
        return self.occupancy_quantiles_independent if (independent and self.occupancy_quantiles_independent) else self.occupancy_quantiles

    def p_exceed(self, threshold: float, independent: bool = False) -> list[float]:
        return [
            min(P_CEIL, max(P_FLOOR, mixture_exceedance(self.levels, q, sd, threshold)))
            for q, sd in zip(self._quantiles(independent), self.sigmas)
        ]

    def window_end(self, n_weeks: int) -> date:
        """Last target week of "within N weeks". Counted from the forecast's
        current week (its reference date): N=1 is this week, N=2 this week and
        next. Not from the last week of hospital data, which can lag the
        forecast by two weeks or more, leaving the 1-week window empty."""
        anchor = self.reference_date or (self.observed_week + timedelta(days=7))
        return anchor + timedelta(days=7 * (n_weeks - 1))

    def within(self, threshold: float, n_weeks: int, independent: bool = False) -> tuple[float, float] | None:
        horizon_end = self.window_end(n_weeks)
        ps = [p for w, p in zip(self.weeks, self.p_exceed(threshold, independent)) if w <= horizon_end]
        return within_bounds(ps)

    def band(self, level: float, independent: bool = False) -> list[float]:
        """Occupancy quantile at `level` per week, including baseline uncertainty."""
        out = []
        for q, sd in zip(self._quantiles(independent), self.sigmas):
            lo, hi = q[0] - 6 * sd - 0.01, q[-1] + 6 * sd + 0.01
            for _ in range(40):  # bisection on P(X > x) = 1 - level
                mid = (lo + hi) / 2
                if mixture_exceedance(self.levels, q, sd, mid) > 1 - level:
                    lo = mid
                else:
                    hi = mid
            out.append((lo + hi) / 2)
        return out


def _inputs_sql(as_of: date | None, source: str = "nhsn") -> str:
    return f"""
    WITH known AS ({store.as_of_sql(as_of, source=source)}),
    w AS (
        SELECT geo, target_week,
            max(value) FILTER (metric = 'inpatient_beds')                 AS beds,
            max(value) FILTER (metric = 'inpatient_beds_occupied')        AS occ,
            max(value) FILTER (metric = 'flu_inpatients')                 AS flu_pts,
            max(value) FILTER (metric = 'flu_admissions')                 AS flu_adm,
            max(value) FILTER (metric = 'covid_inpatients')               AS covid_pts,
            max(value) FILTER (metric = 'rsv_inpatients')                 AS rsv_pts,
            max(value) FILTER (metric = 'share_hospitals_reporting_beds') AS reporting
        FROM known GROUP BY ALL
    ),
    t0 AS (SELECT geo, max(target_week) AS t0 FROM w WHERE occ IS NOT NULL AND beds > 0 GROUP BY geo),
    los AS (
        SELECT w.geo, sum(flu_pts) AS pts, sum(flu_adm) AS adm
        FROM w JOIN t0 USING (geo)
        WHERE w.target_week > t0.t0 - INTERVAL {LOS_WINDOW_WEEKS * 7} DAY AND flu_pts IS NOT NULL AND flu_adm IS NOT NULL
        GROUP BY w.geo
    )
    SELECT t0.geo, t0.t0, now.beds, now.occ, now.flu_pts, now.reporting,
           cap.beds AS cap_beds, los.pts, los.adm, cap.reporting AS cap_reporting,
           now.covid_pts, now.rsv_pts
    FROM t0
    JOIN w now ON now.geo = t0.geo AND now.target_week = t0.t0
    LEFT JOIN w cap ON cap.geo = t0.geo AND cap.target_week = t0.t0 - INTERVAL {CAPACITY_LAG_WEEKS * 7} DAY
    LEFT JOIN los ON los.geo = t0.geo
    ORDER BY t0.geo
    """


def _sigma_sql(as_of: date | None, viruses: tuple[str, ...] = ("flu",)) -> str:
    """Per-state sd of k-week changes in the baseline share (beds occupied by
    everything except `viruses`), k = 1..3."""
    minus = " ".join(f"- coalesce(max(value) FILTER (metric = '{v}_inpatients'), 0)" for v in viruses)
    return f"""
    WITH known AS ({store.as_of_sql(as_of, source='nhsn')}),
    w AS (
        SELECT geo, target_week AS wk,
            (max(value) FILTER (metric = 'inpatient_beds_occupied') {minus})
            / nullif(max(value) FILTER (metric = 'inpatient_beds'), 0) AS nf
        FROM known GROUP BY ALL
    ),
    d AS (
        SELECT geo, wk,
            lead(nf, 1) OVER g - nf AS d1, lead(nf, 2) OVER g - nf AS d2, lead(nf, 3) OVER g - nf AS d3,
            max(wk) OVER (PARTITION BY geo) AS last_wk
        FROM w WINDOW g AS (PARTITION BY geo ORDER BY wk)
    )
    SELECT geo, stddev(d1), stddev(d2), stddev(d3) FROM d
    WHERE wk > last_wk - INTERVAL {SIGMA_LOOKBACK_WEEKS * 7} DAY
      -- changes must end before the newest {CAPACITY_LAG_WEEKS} (under-reported) weeks
      AND wk + INTERVAL 21 DAY <= last_wk - INTERVAL {CAPACITY_LAG_WEEKS * 7} DAY
      AND NOT (wk BETWEEN DATE '{config.VOLUNTARY_GAP[0]}' - INTERVAL 21 DAY AND DATE '{config.VOLUNTARY_GAP[1]}')
    GROUP BY geo
    """


def scaled_capacity(beds: float | None, reporting: float | None, matured_reporting: float | None) -> float | None:
    """Experimental nowcast of a week's capacity before late reports arrive:
    scale the beds reported so far by the share of hospitals that report once
    a week has matured. Hospitals differ in size, so this is approximate;
    nowcast.track_record() measures how approximate."""
    if not beds or not reporting or not matured_reporting:
        return None
    return beds * matured_reporting / reporting


DYN_WINDOW_WEEKS = 26
DYN_SHRINK_K = 400.0  # admissions; pulls small states' census dynamics to national
DYN_RHO_BOUNDS = (0.0, 0.9)


def _fit_dynamics(rows: list[tuple[float, float, float]]) -> tuple[float, float, float] | None:
    """Least squares for C_t = alpha * A_t + rho * C_{t-1} (no intercept).
    rows: (A_t, C_{t-1}, C_t). Returns (alpha, rho, total admissions) or None."""
    if len(rows) < 10:
        return None
    saa = sum(a * a for a, _, _ in rows)
    scc = sum(c * c for _, c, _ in rows)
    sac = sum(a * c for a, c, _ in rows)
    sya = sum(a * y for a, _, y in rows)
    syc = sum(c * y for _, c, y in rows)
    det = saa * scc - sac * sac
    if det <= 0:
        return None
    alpha = (sya * scc - syc * sac) / det
    rho = (syc * saa - sya * sac) / det
    if alpha <= 0 or not (DYN_RHO_BOUNDS[0] <= rho < DYN_RHO_BOUNDS[1]):
        return None
    return alpha, rho, sum(a for a, _, _ in rows)


@dataclass
class Dynamics:
    alpha: float  # share of this week's admissions in this week's mean census
    rho: float  # share of last week's census still in hospital this week
    adm_now: float | None  # admissions in the newest data week
    census_now: float | None  # mean census in the newest data week


def census_dynamics(
    con: duckdb.DuckDBPyConnection, as_of: date | None, source: str = "nhsn"
) -> dict[str, dict[str, Dynamics]]:
    """{virus: {geo: Dynamics}}. A stay model that, unlike Little's law, starts
    from today's census and lets it drain:  C_t = alpha*A_t + rho*C_{t-1},
    fitted on the 26 weeks to each state's newest occupancy week and shrunk
    to the national fit by DYN_SHRINK_K admissions. States with no fit use
    the national one; no national fit means the virus is absent."""
    metrics = ", ".join(f"'{v}_inpatients', '{v}_admissions'" for v in VIRUSES)
    rows = con.execute(f"""
        WITH known AS ({store.as_of_sql(as_of, source=source)}),
        t0 AS (
            SELECT geo, max(target_week) AS t0 FROM known
            WHERE metric = 'inpatient_beds_occupied' AND value IS NOT NULL GROUP BY geo
        )
        SELECT k.geo, k.target_week, k.metric, k.value, t0.t0 FROM known k JOIN t0 USING (geo)
        WHERE k.metric IN ({metrics}) AND k.target_week <= t0.t0
          AND k.target_week > t0.t0 - INTERVAL {(DYN_WINDOW_WEEKS + 1) * 7} DAY
    """).fetchall()
    data: dict[tuple[str, str], dict[date, dict[str, float]]] = {}
    t0s: dict[str, date] = {}
    for geo, wk, metric, value, t0 in rows:
        v, kind = metric.split("_", 1)
        data.setdefault((v, geo), {}).setdefault(wk, {})[kind] = value
        t0s[geo] = t0
    out: dict[str, dict[str, Dynamics]] = {}
    for v in VIRUSES:
        fits = {}
        for (vv, geo), series in data.items():
            if vv != v:
                continue
            triples = []
            for wk, x in series.items():
                prev = series.get(wk - timedelta(days=7), {})
                if x.get("admissions") is not None and x.get("inpatients") is not None and prev.get("inpatients") is not None:
                    triples.append((x["admissions"], prev["inpatients"], x["inpatients"]))
            fits[geo] = _fit_dynamics(triples)
        nat = fits.get("US")
        if nat is None:
            continue
        out[v] = {}
        for (vv, geo), series in data.items():
            if vv != v:
                continue
            f = fits.get(geo)
            w = (f[2] / (f[2] + DYN_SHRINK_K)) if f else 0.0
            alpha = w * f[0] + (1 - w) * nat[0] if f else nat[0]
            rho = w * f[1] + (1 - w) * nat[1] if f else nat[1]
            now = series.get(t0s[geo], {})
            out[v][geo] = Dynamics(alpha, rho, now.get("admissions"), now.get("inpatients"))
    return out


def project_census(dyn: Dynamics, t0: date, weeks: list[date], adm: dict[date, float]) -> list[float] | None:
    """Mean census in each of `weeks` (after t0) from admissions `adm` by week.
    A week missing between t0 and the first forecast week (flu forecasts start
    two weeks after the data) is filled halfway between today's admissions
    and the first forecast."""
    if dyn.census_now is None or not weeks:
        return None
    first = min(weeks)
    c, out = dyn.census_now, []
    wk = t0 + timedelta(days=7)
    while wk <= max(weeks):
        a = adm.get(wk)
        if a is None:
            if wk < first and dyn.adm_now is not None and first in adm:
                a = (dyn.adm_now + adm[first]) / 2
            else:
                return None
        c = dyn.alpha * a + dyn.rho * c
        if wk in weeks:
            out.append(c)
        wk += timedelta(days=7)
    return out


BIAS_LOOKBACK_DAYS = 364
BIAS_MIN_ROUNDS = 8  # fewer matured past rounds than this: no correction
BIAS_BOUNDS = (0.8, 1.5)
TARGET_OF_SOURCE = {"flusight": "flu_admissions", "covidhub": "covid_admissions", "rsvhub": "rsv_admissions"}


def bias_factors(con: duckdb.DuckDBPyConnection, as_of: date | None, source: str,
                 obs_source: str = "nhsn") -> dict[int, float]:
    """{horizon: final admissions / median forecast} for one hub, from the
    past year's rounds known by `as_of` whose target weeks have since been
    reported and matured (at least CAPACITY_LAG_WEEKS older than the newest
    data). Pooled over states. Horizons with fewer than BIAS_MIN_ROUNDS
    rounds get no correction (absent). Clamped to BIAS_BOUNDS."""
    metric = TARGET_OF_SOURCE[source]
    cond = f"AND issue_date <= DATE '{as_of.isoformat()}'" if as_of else ""
    rows = con.execute(f"""
        WITH a AS (
            SELECT geo, target_week, value FROM ({store.as_of_sql(as_of, source=obs_source)})
            WHERE metric = '{metric}' AND geo <> 'US'
        ),
        newest AS (SELECT max(target_week) AS t FROM a),
        f AS (
            SELECT geo, reference_date, target_week, horizon, value FROM fc
            WHERE source = '{source}' AND quantile = 0.5 AND horizon >= 0 AND geo <> 'US' {cond}
              AND reference_date > (SELECT max(reference_date) FROM fc WHERE source = '{source}' {cond})
                                   - INTERVAL {BIAS_LOOKBACK_DAYS} DAY
        )
        SELECT horizon, sum(a.value), sum(f.value), count(DISTINCT reference_date)
        FROM f JOIN a USING (geo, target_week), newest
        WHERE f.target_week <= newest.t - INTERVAL {CAPACITY_LAG_WEEKS * 7} DAY
        GROUP BY horizon
    """).fetchall()
    return {
        h: min(max(act / fc, BIAS_BOUNDS[0]), BIAS_BOUNDS[1])
        for h, act, fc, n in rows
        if fc and n >= BIAS_MIN_ROUNDS
    }


def _load_fc(con, as_of, source) -> tuple[dict[str, dict[date, list[tuple[float, float]]]], date | None]:
    rows = con.execute(
        f"SELECT geo, reference_date, target_week, quantile, value FROM ({forecasts.as_of_sql(as_of, source)}) "
        "ORDER BY geo, target_week, quantile"
    ).fetchall()
    fc: dict[str, dict[date, list[tuple[float, float]]]] = {}
    for geo, _, wk, q, v in rows:
        fc.setdefault(geo, {}).setdefault(wk, []).append((q, v))
    return fc, (rows[0][1] if rows else None)


def outlook(
    con: duckdb.DuckDBPyConnection,
    as_of: date | None = None,
    source: str = "flusight",
    experimental: bool = False,
    seasonal_calendar: bool = True,
    viruses: tuple[str, ...] = ("flu",),
    bias_correct: bool = False,
    stay_model: str = "dynamic",
) -> dict[str, StateOutlook]:
    """Build the flu outlook for every state. `con` must hold tables obs and fc.

    experimental=True is the opt-in "latest data" variant (decision log 6a, 7):
    observations come from CDC's preliminary release (about a week fresher) and
    capacity is the newest week's beds scaled up for hospitals not yet
    reporting, instead of beds from a matured week.

    seasonal_calendar=True shifts the non-flu share by its usual holiday
    movement between the data week and each target week (seasonal.py), and
    widens its uncertainty by how much that movement varies between years.

    viruses sets which viruses are modelled: ("flu",) is M1; ("flu", "covid",
    "rsv") is M2. Each modelled virus is taken OUT of the baseline share (step
    3) and its beds come from its own CDC ensemble x its length of stay. The
    viruses are added two ways (step 4): moving together (comonotone, the
    cautious headline: occupancy_quantiles) and independent (the lower end:
    occupancy_quantiles_independent). A virus whose census is missing stays in
    the baseline; one whose forecast is missing is held at today's share and
    flagged.

    bias_correct=True scales each virus's forecast quantiles by its own
    track record (bias_factors), learned only from rounds known by as_of.
    Experimental: see docs/backtest/2026-12-17-bias.md.

    stay_model="dynamic" (live default since 2026-12-17, decision log):
    beds start from today's census and drain, C_t = alpha*A_t +
    rho*C_{t-1} (census_dynamics). Quantiles are carried level by level
    across weeks (forecast errors assumed to move together over weeks).
    "little" (the original M1): beds = average stay x admissions that week.
    See docs/backtest/2026-12-17-dynamic-stay.md."""
    if stay_model not in ("little", "dynamic"):
        raise ValueError("stay_model must be 'little' or 'dynamic'")
    if viruses not in BASELINES:
        raise ValueError(f"viruses must be one of {list(BASELINES)}")
    baseline = BASELINES[viruses]
    rows = con.execute(_inputs_sql(as_of, "nhsn_prelim" if experimental else "nhsn")).fetchall()
    nat = next((r for r in rows if r[0] == "US"), None)
    los_nat = (nat[7] / nat[8]) if nat and nat[8] else 0.7  # ~5 days if even national is missing
    sig = {r[0]: [x or 0.0 for x in r[1:]] for r in con.execute(_sigma_sql(as_of, viruses)).fetchall()}
    sig_nat = sig.get("US", [0.02, 0.025, 0.025])
    cal = seasonal.load_series(con, as_of) if seasonal_calendar else None

    obs_src = "nhsn_prelim" if experimental else "nhsn"
    hub_for = {h.target.removesuffix("_admissions"): h.source for h in forecasts.HUBS} | {"flu": source}
    fc, ref_date = _load_fc(con, as_of, source)
    other_fc, other_ref = {}, {}
    if len(viruses) > 1:
        for v in viruses:
            if v != "flu":
                other_fc[v], other_ref[v] = _load_fc(con, as_of, hub_for[v])
        los_v = los_by_virus(con, as_of, obs_src)
    bias = {v: (bias_factors(con, as_of, hub_for[v], obs_src) if bias_correct else {}) for v in viruses}
    dyn = census_dynamics(con, as_of, obs_src) if stay_model == "dynamic" else {}

    def beds_parts(v: str, geo: str, t0: date, ref: date | None, by_week: dict[date, list[tuple[float, float]]],
                   weeks: list[date], los: float, cap: float) -> list[list[float]] | None:
        """[week][level] beds share for one virus, or None if not available."""
        if not all(w in by_week for w in weeks):
            return None
        levels = [q for q, _ in by_week[weeks[0]]]
        if any([q for q, _ in by_week[w]] != levels for w in weeks):
            return None
        d = dyn.get(v, {}).get(geo)
        if d is None:
            return [[los * scale(v, ref, w) * x / cap for _, x in by_week[w]] for w in weeks]
        per_level = []
        for i in range(len(levels)):
            adm = {w: scale(v, ref, w) * x[i][1] for w, x in by_week.items()}
            path = project_census(d, t0, weeks, adm)
            if path is None:
                return [[los * scale(v, ref, w) * x / cap for _, x in by_week[w]] for w in weeks]
            per_level.append(path)
        return [[per_level[i][k] / cap for i in range(len(levels))] for k in range(len(weeks))]

    def scale(v: str, ref: date | None, wk: date) -> float:
        if not ref:
            return 1.0
        return bias[v].get((wk - ref).days // 7, 1.0)
        los_v = los_by_virus(con, as_of, "nhsn_prelim" if experimental else "nhsn")

    out: dict[str, StateOutlook] = {}
    # NB: los for flu below is M1's; los_by_virus gives the same number
    for geo, t0, beds, occ, flu_pts, reporting, cap_beds, pts, adm, cap_reporting, covid_pts, rsv_pts in rows:
        census = {"flu": flu_pts, "covid": covid_pts, "rsv": rsv_pts}
        others = [v for v in viruses if v != "flu" and census[v] is not None]
        los_raw = (pts / adm) if adm else None
        if experimental:
            cap_beds = scaled_capacity(beds, reporting, cap_reporting)
        so = StateOutlook(
            geo=geo,
            observed_week=t0,
            occupancy_now=occ / beds if beds else None,
            flu_share_now=(flu_pts / beds) if (beds and flu_pts is not None) else None,
            non_flu_share=((occ - sum(census[v] or 0 for v in viruses)) / beds) if beds else None,
            virus_share_now={v: (census[v] / beds) for v in VIRUSES if beds and census[v] is not None},
            capacity_beds=cap_beds or beds,
            los_weeks=shrunk_los(adm or 0, los_raw, los_nat),
            reporting_share=reporting,
            reporting_share_matured=cap_reporting,
        )
        if cap_beds is None:
            so.flags.append("capacity_unscaled" if experimental else "capacity_from_latest_week")
        if flu_pts is None:
            so.flags.append("flu_census_missing")
        for v in viruses:
            if v != "flu" and census[v] is None:
                so.flags.append(f"{v}_census_missing")  # left inside the baseline
        so.los_by_virus = {"flu": so.los_weeks} | {v: los_v[v].get(geo, los_v[v].get("US", 0.7)) for v in others}
        weeks = {wk: qs for wk, qs in fc.get(geo, {}).items() if wk > t0}
        if not weeks or so.non_flu_share is None or not so.capacity_beds:
            so.flags.append("no_forecast")
        else:
            so.reference_date = ref_date
            state_sig = sig.get(geo)
            if cal is not None:  # wobble left after removing the holiday calendar
                state_sig = seasonal.residual_sigmas(cal, geo, t0, baseline=baseline) or state_sig
            if state_sig is None or not all(state_sig):
                so.flags.append("baseline_variability_from_national")
                state_sig = sig_nat
            wl = sorted(weeks)
            flu_path = beds_parts("flu", geo, t0, ref_date, weeks, wl, so.los_weeks, so.capacity_beds)
            other_path = {
                v: beds_parts(v, geo, t0, other_ref.get(v), other_fc[v].get(geo, {}), wl, so.los_by_virus[v], so.capacity_beds)
                for v in others
            }
            for wi, wk in enumerate(wl):
                qs = weeks[wk]
                k = min(max((wk - t0).days // 7, 1), 3)
                sh = seasonal.shift(cal.calendar(geo), cal.calendar("US"), t0, wk) if cal else seasonal.Shift()
                so.seasonal_shift.append(sh.mean)
                so.seasonal_spread.append(sh.spread)
                sd = state_sig[k - 1]
                if seasonal.touches_holiday(t0, wk):  # holidays differ in size from year to year
                    sd = (sd ** 2 + sh.spread ** 2) ** 0.5
                so.sigmas.append(max(SIGMA_FLOOR, sd))
                so.weeks.append(wk)
                so.levels = [q for q, _ in qs]
                base = so.non_flu_share + sh.mean
                b = scale("flu", ref_date, wk)
                parts = [flu_path[wi] if flu_path else [so.los_weeks * b * v / so.capacity_beds for _, v in qs]]
                for v in others:
                    oq = other_fc[v].get(geo, {}).get(wk)
                    if other_path[v] and [q for q, _ in oq] == so.levels:
                        parts.append(other_path[v][wi])
                    elif oq and [q for q, _ in oq] == so.levels:
                        b = scale(v, other_ref.get(v), wk)
                        parts.append([so.los_by_virus[v] * b * x / so.capacity_beds for _, x in oq])
                    else:  # no forecast for this week: hold today's share
                        if f"{v}_forecast_missing" not in so.flags:
                            so.flags.append(f"{v}_forecast_missing")
                        parts.append([census[v] / beds] * len(so.levels))
                so.occupancy_quantiles.append([base + x for x in combine_together(parts)])
                if len(parts) > 1:
                    so.occupancy_quantiles_independent.append(
                        [base + x for x in combine_independent(so.levels, parts)]
                    )
        out[geo] = so
    return out
