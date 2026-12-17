from datetime import date, datetime, timedelta

from surge import ledger, scorecard, store

REF = date(2026, 11, 7)


def _obs(con, geo, week, occ, beds=1000.0):
    for metric, v in (("inpatient_beds", beds), ("inpatient_beds_occupied", occ * beds)):
        con.execute("INSERT INTO obs VALUES ('nhsn', ?, ?, ?, ?, ?, 's')", [metric, geo, week, week + timedelta(days=10), v])


def _led(rows):
    led = ledger.connect(path=store.config.STAGED / "does-not-exist.parquet")
    led.executemany(f"INSERT INTO ledger VALUES ({', '.join('?' * 17)})", rows)
    return led


def _row(recorded, geo, h, p50, exceed, ref=REF, kind="default"):
    return (recorded, "s", "c", kind, "x", "m", ref, ref - timedelta(days=14), geo, ref + timedelta(days=7 * h), h,
            0.8, p50 - 0.03, p50, p50 + 0.03, [0.85, 0.9], exceed)


def test_marks_last_outlook_of_round_and_waits_for_maturity():
    con = store.connect(empty=True)
    for h, occ in enumerate([0.86, 0.91, 0.75]):
        _obs(con, "WA", REF + timedelta(days=7 * h), occ)
    _obs(con, "WA", REF + timedelta(days=7 * 4), 0.8)  # newest data: weeks h=0..2 are mature (14 days older)
    early, late = datetime.fromisoformat("2026-11-08T00:00"), datetime.fromisoformat("2026-11-10T00:00")
    led = _led([
        _row(early, "WA", 0, 0.70, [0.0, 0.0]),  # superseded within the round: not marked
        _row(late, "WA", 0, 0.85, [0.6, 0.1]),
        _row(late, "WA", 1, 0.90, [0.8, 0.5]),
        _row(late, "WA", 2, 0.82, [0.3, 0.1]),
        _row(late, "WA", 3, 0.82, [0.3, 0.1]),  # not mature yet
    ])
    doc = scorecard.mark(con, led)
    k = doc["kinds"]["default"]
    assert doc["marked_through_week"] == (REF + timedelta(days=14)).isoformat()
    assert k["rounds_marked"] == 1
    assert k["range_80"]["n"] == 3
    assert k["range_80"]["inside_80"] == 0.667  # 0.86 and 0.91 inside their ranges; 0.75 below [0.79, 0.85]
    assert k["range_80"]["below_p10"] == 0.333
    assert [m[-1] for m in k["marks"]] == [0.86, 0.91, 0.75]
    assert k["weekly_chances"]["n"] == 6 and k["weekly_chances"]["events"] == 3  # 0.86>0.85, 0.91>0.85, 0.91>0.9
    w2 = k["within_weeks"]["2"]
    assert w2["n"] == 2 and w2["events"] == 2  # both thresholds crossed within 2 weeks
    assert k["within_weeks"]["3"]["n"] == 2


def test_nothing_mature_yet_gives_empty_record():
    con = store.connect(empty=True)
    _obs(con, "WA", REF, 0.86)
    led = _led([_row(datetime.fromisoformat("2026-11-08T00:00"), "WA", 0, 0.85, [0.6, 0.1])])
    k = scorecard.mark(con, led)["kinds"]["default"]
    assert k["rounds_marked"] == 0 and k["range_80"] == {"n": 0}


def test_skill_against_naive_on_shared_forecasts():
    con = store.connect(empty=True)
    for h, occ in enumerate([0.86, 0.91, 0.75]):
        _obs(con, "WA", REF + timedelta(days=7 * h), occ)
    _obs(con, "WA", REF + timedelta(days=7 * 4), 0.8)
    t = datetime.fromisoformat("2026-11-10T00:00")
    led = _led([
        _row(t, "WA", 0, 0.85, [0.9, 0.1]),  # sharp and right (0.86: above 85, below 90)
        _row(t, "WA", 0, 0.80, [0.5, 0.5], kind="naive"),
        _row(t, "WA", 1, 0.85, [0.9, 0.1]),  # only ours: not in the comparison
    ])
    doc = scorecard.mark(con, led)
    v = doc["kinds"]["default"]["vs_naive"]
    assert v["n"] == 2
    assert v["brier"] == 0.01 and v["brier_naive"] == 0.25 and v["skill"] == 0.96
    assert "vs_naive" not in doc["kinds"]["naive"] and "marks" not in doc["kinds"]["naive"]
