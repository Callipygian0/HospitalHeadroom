from datetime import date, timedelta

import pytest

from surge import model, nowcast, store

W = [date(2026, 11, 7) + timedelta(days=7 * i) for i in range(6)]  # Saturdays


def _put(con, source, issue, geo, week, beds, reporting):
    for metric, value in (("inpatient_beds", beds), ("share_hospitals_reporting_beds", reporting)):
        con.execute(
            "INSERT INTO obs VALUES (?, ?, ?, ?, ?, ?, 'test')", [source, metric, geo, week, issue, value]
        )


def test_scaled_capacity():
    assert model.scaled_capacity(900, 0.75, 0.90) == pytest.approx(1080)
    assert model.scaled_capacity(900, None, 0.90) is None
    assert model.scaled_capacity(None, 0.75, 0.90) is None


def test_track_record_scores_first_estimate_against_matured_final():
    con = store.connect(empty=True)
    # preliminary release, issue 1: newest week W[3] only 75% reported (true beds 1000)
    _put(con, "nhsn_prelim", date(2026, 12, 2), "WA", W[1], 1000, 0.90)
    _put(con, "nhsn_prelim", date(2026, 12, 2), "WA", W[3], 750, 0.75)
    # issue 2: W[3] fills in, newest is W[4]. W[3] must not be re-scored from this issue
    _put(con, "nhsn_prelim", date(2026, 12, 9), "WA", W[3], 990, 0.89)
    _put(con, "nhsn_prelim", date(2026, 12, 9), "WA", W[4], 500, 0.50)
    # final release, known now: W[3] matured (newest final week W[5] >= W[3] + 2 weeks); W[4] not
    for wk in (W[1], W[3], W[4], W[5]):
        _put(con, "nhsn", date(2026, 12, 20), "WA", wk, 1000, 0.90)

    rows = nowcast.scored_rows(con)
    assert [(r["geo"], r["week"]) for r in rows] == [("WA", W[3])]
    r = rows[0]
    assert r["issue_date"] == date(2026, 12, 2)
    assert r["scaled"] == pytest.approx(900)  # 750 * 0.90 / 0.75
    assert r["raw"] == 750
    assert r["lagged"] == 1000  # beds from W[1]

    tr = nowcast.track_record(con)
    assert tr["methods"]["scaled"] == {"n": 1, "median_abs_error": 0.1, "bias": -0.1, "worst": -0.1}
    assert tr["methods"]["raw"]["bias"] == -0.25
    assert tr["methods"]["lagged"]["median_abs_error"] == 0.0
    assert tr["weeks_scored"] == [W[3].isoformat()]


def test_track_record_empty_before_anything_matures():
    con = store.connect(empty=True)
    _put(con, "nhsn_prelim", date(2026, 12, 2), "WA", W[3], 750, 0.75)
    tr = nowcast.track_record(con)
    assert tr["methods"]["scaled"] == {"n": 0}
    assert tr["by_state"] == {}
