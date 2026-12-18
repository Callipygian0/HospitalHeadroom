import json
from datetime import UTC, datetime

from surge import ledger


def _doc(p50_wa=0.85, generated="2026-12-17T19:00:00+00:00"):
    return {
        "generated_at": generated,
        "model": "flu-only M1",
        "forecast_reference_date": "2026-12-19",
        "thresholds": [0.85, 0.9],
        "states": {
            "WA": {
                "observed_week": "2026-12-05", "occupancy_now": 0.89,
                "weeks": ["2026-12-19", "2026-12-26"],
                "p10": [0.84, 0.80], "p50": [p50_wa, 0.83], "p90": [0.90, 0.88],
                "exceed": [[0.6, 0.3], [0.09, 0.03]],  # [threshold][week]
            },
            "XX": {"observed_week": "2026-12-05", "occupancy_now": None},  # no forecast: no rows
        },
    }


def _write(tmp_path, doc, exp=None):
    (tmp_path / "outlook.json").write_text(json.dumps(doc))
    if exp:
        (tmp_path / "outlook_experimental.json").write_text(json.dumps(exp))
    return tmp_path


def test_record_freezes_each_state_week(tmp_path):
    con = ledger.connect(path=tmp_path / "none.parquet")
    added = ledger.record(con, _write(tmp_path, _doc()), "snap1", "abc", datetime(2026, 12, 17, 19, tzinfo=UTC))
    assert added == {"default": 2}
    rows = con.execute("SELECT target_week, horizon_weeks, p50, exceed FROM ledger ORDER BY target_week").fetchall()
    assert [r[1] for r in rows] == [0, 1]
    assert rows[1][2] == 0.83
    assert rows[0][3] == [0.6, 0.09]  # this week's chance at each threshold


def test_identical_outlook_is_not_recorded_twice(tmp_path):
    con = ledger.connect(path=tmp_path / "none.parquet")
    ledger.record(con, _write(tmp_path, _doc()), "snap1", "abc")
    again = ledger.record(con, _write(tmp_path, _doc(generated="2026-12-18T09:00:00+00:00")), "snap2", "abc")
    assert again == {"default": 0}
    changed = ledger.record(con, _write(tmp_path, _doc(p50_wa=0.86)), "snap3", "abc")
    assert changed == {"default": 2}


def test_experimental_kept_apart_and_survives_save(tmp_path):
    con = ledger.connect(path=tmp_path / "none.parquet")
    ledger.record(con, _write(tmp_path, _doc(), exp=_doc(p50_wa=0.87)), "snap1", "abc")
    path = tmp_path / "ledger.parquet"
    ledger.save(con, path)
    back = ledger.connect(path=path)
    assert back.execute("SELECT kind, count(*) FROM ledger GROUP BY kind ORDER BY kind").fetchall() == [
        ("default", 2), ("experimental", 2)]


def _store_with_history():
    from datetime import date, timedelta

    from surge import store
    con = store.connect(empty=True)
    start = date(2025, 12, 6)
    for i in range(53):  # alternating 0.80 / 0.82: one-week changes of +-2 points
        wk = start + timedelta(days=7 * i)
        occ = 0.80 if i % 2 == 0 else 0.82
        for metric, v in (("inpatient_beds", 1000.0), ("inpatient_beds_occupied", occ * 1000)):
            con.execute("INSERT INTO obs VALUES ('nhsn', ?, 'WA', ?, ?, ?, 's')", [metric, wk, wk + timedelta(days=10), v])
    return con


def test_naive_baseline_frozen_beside_default_once(tmp_path):
    con = ledger.connect(path=tmp_path / "none.parquet")
    st = _store_with_history()
    t = datetime(2026, 12, 17, 19, tzinfo=UTC)
    added = ledger.record(con, _write(tmp_path, _doc()), "snap1", "abc", t, store_con=st)
    assert added == {"default": 2, "naive": 2}
    rows = con.execute("""SELECT model, p50, p10, p90, exceed, snapshot_id, recorded_at FROM ledger
                          WHERE kind = 'naive' ORDER BY target_week""").fetchall()
    assert all(r[0] == ledger.NAIVE_MODEL and r[1] == 0.89 for r in rows)  # beds stay where they were
    assert rows[0][2] < 0.89 < rows[0][3]
    assert rows[0][4][0] > 0.5 > rows[0][4][1]  # above 85% likely, above 90% not
    assert rows[0][5] == "snap1" and rows[0][6] == t.replace(tzinfo=None)
    again = ledger.record(con, _write(tmp_path, _doc()), "snap2", "abc", store_con=st)
    assert again == {"default": 0, "naive": 0}


def test_naive_backfilled_for_a_default_recorded_before_it_existed(tmp_path):
    con = ledger.connect(path=tmp_path / "none.parquet")
    t = datetime(2026, 12, 17, 19, tzinfo=UTC)
    ledger.record(con, _write(tmp_path, _doc()), "snap1", "abc", t)  # no store: no naive
    added = ledger.record(con, _write(tmp_path, _doc()), "snap2", "abc", store_con=_store_with_history())
    assert added == {"default": 0, "naive": 2}
    assert con.execute("SELECT DISTINCT snapshot_id FROM ledger WHERE kind = 'naive'").fetchall() == [("snap1",)]


def test_previous_outlook_is_last_one_from_different_inputs(tmp_path):
    con = ledger.connect(path=tmp_path / "none.parquet")
    old = _doc(p50_wa=0.84)
    ledger.record(con, _write(tmp_path, old), "snap1", "abc", datetime(2026, 12, 17, 19, tzinfo=UTC))
    assert ledger.previous_outlook(con, old) is None  # nothing older yet
    # a re-run on the same inputs (model tweak) is not "what changed"
    ledger.record(con, _write(tmp_path, _doc(p50_wa=0.85)), "snap2", "abc", datetime(2026, 12, 17, 21, tzinfo=UTC))
    new = _doc(p50_wa=0.86)
    new["states"]["WA"]["observed_week"] = "2026-12-12"
    new["states"]["WA"]["exceed"] = [[0.7, 0.4], [0.2, 0.1]]
    ledger.record(con, _write(tmp_path, new), "snap3", "abc", datetime(2026, 12, 18, 19, tzinfo=UTC))
    prev = ledger.previous_outlook(con, new)
    assert prev["recorded_at"].startswith("2026-12-17T21")  # the latest of the older-input outlooks
    assert prev["observed_week"] == "2026-12-05"
    assert prev["thresholds"] == [0.85, 0.9]
    assert prev["states"]["WA"]["weeks"] == ["2026-12-19", "2026-12-26"]
    assert prev["states"]["WA"]["exceed"] == [[0.6, 0.3], [0.09, 0.03]]  # same shape as the outlook file
    assert "XX" not in prev["states"]
    assert ledger.write_previous(con, tmp_path) and (tmp_path / "outlook_previous.json").exists()
