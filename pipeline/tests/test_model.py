from datetime import date, timedelta

import pytest

from surge import forecasts, model, store
from surge.forecasts import HUBS

LEVELS = [0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 0.75, 0.9, 0.95, 0.975, 0.99]


def test_exceedance_interpolates_and_clamps():
    vals = [float(i) for i in range(len(LEVELS))]  # quantile k at value k
    assert model.exceedance(LEVELS, vals, 5.0) == pytest.approx(0.5)
    assert model.exceedance(LEVELS, vals, 4.5) == pytest.approx(1 - (0.25 + 0.5) / 2)
    assert model.exceedance(LEVELS, vals, -1) == pytest.approx(0.99)
    assert model.exceedance(LEVELS, vals, 99) == pytest.approx(0.01)


def test_exceedance_handles_non_monotone_quantiles():
    vals = [0, 1, 2, 3, 2.9, 5, 6, 7, 8, 9, 10]  # a tie-breaking glitch
    ps = [model.exceedance(LEVELS, vals, x / 10) for x in range(0, 100)]
    assert all(a >= b for a, b in zip(ps, ps[1:]))


def test_within_bounds_are_frechet():
    assert model.within_bounds([0.2, 0.5, 0.4]) == (0.5, 1.0)
    assert model.within_bounds([0.1, 0.2]) == pytest.approx((0.2, 0.3))
    assert model.within_bounds([]) is None


def test_mixture_adds_baseline_uncertainty():
    point = [0.85] * len(LEVELS)  # flu part known exactly
    assert model.mixture_exceedance(LEVELS, point, 0.0, 0.85) == pytest.approx(0.01)
    assert model.mixture_exceedance(LEVELS, point, 0.02, 0.85) == pytest.approx(0.5, abs=0.02)
    # one sd above: ~16%
    assert model.mixture_exceedance(LEVELS, point, 0.02, 0.87) == pytest.approx(0.16, abs=0.03)


def test_los_shrinks_small_states_to_national():
    assert model.shrunk_los(10_000, 1.0, 0.5) == pytest.approx(0.98, abs=0.01)
    assert model.shrunk_los(10, 1.0, 0.5) == pytest.approx(0.512, abs=0.01)
    assert model.shrunk_los(0, None, 0.6) == pytest.approx(0.6)
    assert model.shrunk_los(10_000, 5.0, 0.6) == pytest.approx(2.0)  # clamped at 14 days


def test_forecast_parse_maps_fips_and_keeps_quantiles_only():
    body = (
        "reference_date,location,horizon,target,target_end_date,output_type,output_type_id,value\n"
        "2026-12-12,34,1,wk inc flu hosp,2026-12-19,quantile,0.5,800\n"
        "2026-12-12,US,1,wk inc flu hosp,2026-12-19,quantile,0.5,20000\n"
        "2026-12-12,34,1,wk flu hosp rate change,2026-12-19,pmf,increase,0.4\n"
        "2026-12-12,99,1,wk inc flu hosp,2026-12-19,quantile,0.5,1\n"
    ).encode()
    rows = forecasts.parse(HUBS[0], body, "sha")
    assert [(r[2], r[7]) for r in rows] == [("NJ", 800.0), ("US", 20000.0)]
    assert rows[0][8] == date(2026, 12, 12)  # issue date = reference date


def _synthetic(con, weeks=12, beds=1000.0, occ=800.0, flu_pts=50.0, flu_adm=70.0):
    """One state 'ZZ' plus 'US', flat history; NHSN issue on each Friday."""
    t0 = date(2026, 12, 5)
    rows = []
    for geo in ("ZZ", "US"):
        k = 1 if geo == "ZZ" else 100
        for i in range(weeks):
            wk = t0 - timedelta(days=7 * i)
            for metric, v in (
                ("inpatient_beds", beds * k),
                ("inpatient_beds_occupied", occ * k + (5 if i % 2 else -5) * k),  # some wobble
                ("flu_inpatients", flu_pts * k),
                ("flu_admissions", flu_adm * k),
                ("share_hospitals_reporting_beds", 0.95),
            ):
                rows.append(("nhsn", metric, geo, wk, t0 + timedelta(days=6), v, "s"))
    con.executemany("INSERT INTO obs VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    fc_rows = []
    for h in range(4):
        wk = t0 + timedelta(days=7 * (h + 1))
        for q in LEVELS:
            fc_rows.append(("flusight", "flu_admissions", "ZZ", date(2026, 12, 12), h, wk, q, 70.0 + 100 * (q - 0.5), date(2026, 12, 12), "x"))
    con.executemany(f"INSERT INTO fc VALUES ({', '.join('?' * 10)})", fc_rows)
    return t0


def test_outlook_end_to_end_synthetic():
    con = store.connect(empty=True)
    forecasts.load_into(con, path=__import__("pathlib").Path("/nonexistent"))
    t0 = _synthetic(con)
    out = model.outlook(con)
    s = out["ZZ"]
    assert s.observed_week == t0
    assert s.los_weeks * 7 == pytest.approx(5.0, abs=0.01)  # 50 / 70 weeks = 5 days
    assert len(s.weeks) == 4 and s.reference_date == date(2026, 12, 12)
    # median: non-flu share + L * median admissions / capacity
    expected = (795 - 50) / 1000 + (50 / 70) * 70 / 1000
    assert s.band(0.5)[0] == pytest.approx(expected, abs=1e-3)
    lo, hi = s.within(0.80, 2)
    assert 0 < lo <= hi <= 1


def test_outlook_as_of_uses_only_forecasts_known_then():
    con = store.connect(empty=True)
    forecasts.load_into(con, path=__import__("pathlib").Path("/nonexistent"))
    _synthetic(con)
    assert all(not s.weeks for s in model.outlook(con, as_of=date(2026, 12, 11)).values())
    assert model.outlook(con, as_of=date(2026, 12, 12))["ZZ"].weeks


def test_window_counts_from_forecast_week_not_data_week():
    """Forecast round two weeks ahead of the hospital data (as on 2026-12-17:
    data to Dec 5, round of Dec 19): "within 1 week" must still hold a week."""
    s = model.StateOutlook(
        geo="ZZ", observed_week=date(2026, 12, 5), occupancy_now=0.8, flu_share_now=0.02,
        non_flu_share=0.78, capacity_beds=1000, los_weeks=0.7, reporting_share=0.9,
        reference_date=date(2026, 12, 19),
        weeks=[date(2026, 12, 19) + timedelta(days=7 * h) for h in range(4)],
        levels=LEVELS, occupancy_quantiles=[[0.70 + 0.02 * i for i in range(len(LEVELS))]] * 4,
        sigmas=[0.01] * 4,
    )
    assert s.window_end(1) == date(2026, 12, 19)
    assert s.window_end(3) == date(2027, 1, 2)
    one, two = s.within(0.80, 1), s.within(0.80, 2)
    assert one is not None and two[1] >= one[1]
    assert two[1] == pytest.approx(min(1, 2 * one[0]))  # two identical weeks


def test_los_by_virus_matches_flu_and_handles_each_virus():
    con = store.connect(empty=True)
    forecasts.load_into(con, path=__import__("pathlib").Path("/nonexistent"))
    t0 = _synthetic(con)
    rows = []
    for geo, k in (("ZZ", 1), ("US", 100)):
        for i in range(12):
            wk = t0 - timedelta(days=7 * i)
            rows += [
                ("nhsn", "covid_inpatients", geo, wk, t0 + timedelta(days=6), 60.0 * k, "s"),
                ("nhsn", "covid_admissions", geo, wk, t0 + timedelta(days=6), 60.0 * k, "s"),
            ]
            if geo == "US":  # RSV reported nationally only: ZZ falls back to national
                rows += [
                    ("nhsn", "rsv_inpatients", geo, wk, t0 + timedelta(days=6), 400.0, "s"),
                    ("nhsn", "rsv_admissions", geo, wk, t0 + timedelta(days=6), 700.0, "s"),
                ]
    con.executemany("INSERT INTO obs VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    los = model.los_by_virus(con)
    assert los["flu"]["ZZ"] == pytest.approx(model.outlook(con)["ZZ"].los_weeks)
    assert los["covid"]["ZZ"] * 7 == pytest.approx(7.0)  # 60 / 60 weeks
    assert los["rsv"]["ZZ"] * 7 == pytest.approx(4.0)  # national 400 / 700


def test_m2_baseline_takes_covid_and_rsv_out():
    con = store.connect(empty=True)
    forecasts.load_into(con, path=__import__("pathlib").Path("/nonexistent"))
    t0 = _synthetic(con)
    con.executemany(
        "INSERT INTO obs VALUES (?, ?, ?, ?, ?, ?, ?)",
        [("nhsn", m, "ZZ", t0, t0 + timedelta(days=6), v, "s") for m, v in (("covid_inpatients", 30.0), ("rsv_inpatients", 10.0))],
    )
    m1 = model.outlook(con)["ZZ"]
    m2 = model.outlook(con, viruses=model.VIRUSES)["ZZ"]
    assert m1.non_flu_share - m2.non_flu_share == pytest.approx(0.04)  # (30 + 10) / 1000
    assert m2.virus_share_now == pytest.approx({"flu": 0.05, "covid": 0.03, "rsv": 0.01})
    with pytest.raises(ValueError):
        model.outlook(con, viruses=("covid",))
