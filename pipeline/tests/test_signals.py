import json
from datetime import date, timedelta

from surge import forecasts, signals, store


def _week(con, geo, week, occ, flu):
    for metric, v in (("inpatient_beds", 1000.0), ("inpatient_beds_occupied", occ * 1000), ("flu_admissions", flu)):
        con.execute("INSERT INTO obs VALUES ('nhsn', ?, ?, ?, ?, ?, 's')", [metric, geo, week, week + timedelta(days=10), v])


def test_signals_are_lagged_and_null_without_forecasts(tmp_path):
    con = store.connect(empty=True)
    forecasts.load_into(con, tmp_path / "none.parquet")  # no forecast rounds: chance is all null
    start = date(2022, 9, 3)
    for i in range(12):
        _week(con, "WA", start + timedelta(days=7 * i), 0.80 + 0.01 * i, 100 * (i + 1))
    signals.build(con, tmp_path, date(2022, 11, 26), states=("WA",))
    d = json.loads((tmp_path / "WA.json").read_text())
    i = d["decision_dates"].index("2022-10-29")
    assert d["known_week"][i] == "2022-10-15"  # 14 days behind
    k = (date(2022, 10, 15) - start).days // 7
    assert d["occupancy"][i] == round(100 * (0.80 + 0.01 * k), 1)
    assert d["growth"]["flu"][i] == round(100 * ((k + 1) / k - 1), 1)
    assert all(v is None for v in d["chance"]["90"]["2"])
    assert d["actual"]["weeks"][0] <= "2022-10-01"
    assert con.execute("SELECT count(*) FROM obs").fetchone()[0] == 36  # store restored


def test_gap_weeks_are_null(tmp_path):
    con = store.connect(empty=True)
    forecasts.load_into(con, tmp_path / "none.parquet")
    for i in range(10):
        _week(con, "WA", date(2024, 4, 20) + timedelta(days=7 * i), 0.8, 100)
    signals.build(con, tmp_path, date(2024, 6, 29), states=("WA",))
    d = json.loads((tmp_path / "WA.json").read_text())
    i = d["decision_dates"].index("2024-06-29")  # knows 2024-06-15: in the voluntary gap
    assert d["occupancy"][i] is None


def test_impossible_occupancy_is_unknown(tmp_path):
    con = store.connect(empty=True)
    forecasts.load_into(con, tmp_path / "none.parquet")
    _week(con, "DE", date(2022, 10, 15), 1.14, 100)
    signals.build(con, tmp_path, date(2022, 10, 29), states=("DE",))
    d = json.loads((tmp_path / "DE.json").read_text())
    assert d["occupancy"][d["decision_dates"].index("2022-10-29")] is None
    assert None in d["actual"]["occupancy"] and max(v or 0 for v in d["actual"]["occupancy"]) <= 100


def test_trend_is_flusight_chance_of_rise(tmp_path):
    con = store.connect(empty=True)
    forecasts.load_into(con, tmp_path / "none.parquet")
    ref = date(2024, 1, 6)
    for i in range(6):
        _week(con, "WA", ref - timedelta(days=7 * (i + 1)), 0.8, 100)
    probs = {"large_decrease": 0.05, "decrease": 0.15, "stable": 0.3, "increase": 0.35, "large_increase": 0.15}
    for h in (0, 1):
        for cat, p in probs.items():
            con.execute("INSERT INTO fct VALUES ('flusight', 'WA', ?, ?, ?, ?, ?, ?, 'x')",
                        [ref, h, ref + timedelta(days=7 * h), cat, p, ref])
    signals.build(con, tmp_path, date(2024, 1, 13), states=("WA",))
    d = json.loads((tmp_path / "WA.json").read_text())
    i = d["decision_dates"].index("2024-01-06")
    assert d["trend"]["0"][i] == 50.0 and d["trend"]["1"][i] == 50.0
    assert d["trend"]["2"][i] is None and d["trend"]["0"][i + 1] is None
