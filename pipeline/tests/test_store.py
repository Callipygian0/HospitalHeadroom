import copy
import json
from datetime import date

import pytest

from surge import publish, stage, store, validate
from surge.metrics import NHSN_REQUIRED_COLUMNS

from .conftest import write_snapshot

T1 = "2021-10-20T15:00:00+00:00"
T2 = "2021-10-27T15:00:00+00:00"


def value(con, metric, geo, week, as_of=None):
    row = con.execute(
        f"SELECT value FROM ({store.as_of_sql(as_of)}) WHERE metric=? AND geo=? AND target_week=?",
        [metric, geo, date.fromisoformat(week)],
    ).fetchone()
    return row[0] if row else None


def test_parse_keeps_states_and_national_drops_regions(tmp_path, nhsn_rows):
    folder = write_snapshot(tmp_path, "s1", nhsn_rows, T1)
    con = store.connect(empty=True)
    stage.apply_snapshot(con, folder)
    geos = {r[0] for r in con.execute("SELECT DISTINCT geo FROM obs").fetchall()}
    assert geos == {"CO", "MD", "US"}
    assert value(con, "inpatient_beds_occupied", "CO", "2021-10-16") == pytest.approx(7365.71)


def test_mixed_scale_percentages_are_normalised(tmp_path, nhsn_rows):
    rows = copy.deepcopy(nhsn_rows)
    rows[1]["numinptbedsperchosprep"] = "92.93"  # CO 2021-08-21, written as a percent
    con = store.connect(empty=True)
    stage.apply_snapshot(con, write_snapshot(tmp_path, "s1", rows, T1))
    assert value(con, "share_hospitals_reporting_beds", "CO", "2021-08-21") == pytest.approx(0.9293)


def test_reload_of_identical_data_adds_nothing(tmp_path, nhsn_rows):
    con = store.connect(empty=True)
    first = stage.apply_snapshot(con, write_snapshot(tmp_path, "s1", nhsn_rows, T1))["nhsn"]
    second = stage.apply_snapshot(con, write_snapshot(tmp_path, "s2", nhsn_rows, T2))["nhsn"]
    assert first > 0 and second == 0


def test_revision_and_as_of(tmp_path, nhsn_rows):
    """The core promise: past questions get past answers."""
    revised = copy.deepcopy(nhsn_rows)
    co_last = next(r for r in revised if r["jurisdiction"] == "CO" and r["weekendingdate"].startswith("2021-10-16"))
    co_last["numinptbedsocc"] = "8000.0"  # upward revision
    md = next(r for r in revised if r["jurisdiction"] == "MD")
    md["numicubeds"] = ""  # value withdrawn

    con = store.connect(empty=True)
    stage.apply_snapshot(con, write_snapshot(tmp_path, "s1", nhsn_rows, T1))
    added = stage.apply_snapshot(con, write_snapshot(tmp_path, "s2", revised, T2))["nhsn"]
    assert added == 2  # one revision + one tombstone

    args = ("inpatient_beds_occupied", "CO", "2021-10-16")
    assert value(con, *args, as_of=date(2021, 10, 19)) is None  # not yet published
    assert value(con, *args, as_of=date(2021, 10, 20)) == pytest.approx(7365.71)
    assert value(con, *args, as_of=date(2021, 10, 26)) == pytest.approx(7365.71)
    assert value(con, *args) == pytest.approx(8000.0)

    assert value(con, "icu_beds", "MD", "2021-08-21", as_of=date(2021, 10, 20)) is not None
    assert value(con, "icu_beds", "MD", "2021-08-21") is None


def test_rebuild_matches_incremental(tmp_path, nhsn_rows, monkeypatch):
    revised = copy.deepcopy(nhsn_rows)
    revised[0]["numinptbeds"] = "3000.0"
    raw = tmp_path / "raw"
    con = store.connect(empty=True)
    for snap_id, rows, t in [("20211020T1500Z", nhsn_rows, T1), ("20211027T1500Z", revised, T2)]:
        stage.apply_snapshot(con, write_snapshot(raw, snap_id, rows, t))
    rebuilt = stage.rebuild(raw)
    q = "SELECT * FROM obs ORDER BY ALL"
    assert con.execute(q).fetchall() == rebuilt.execute(q).fetchall()


def test_missing_column_is_a_hard_error(tmp_path, nhsn_rows):
    rows = [{k: v for k, v in r.items() if k != "numinptbedsocc"} for r in nhsn_rows]
    con = store.connect(empty=True)
    with pytest.raises(stage.SchemaError, match="numinptbedsocc"):
        stage.apply_snapshot(con, write_snapshot(tmp_path, "s1", rows, T1))
    assert "numinptbedsocc" in NHSN_REQUIRED_COLUMNS


def test_gates_fail_when_states_missing(tmp_path, nhsn_rows):
    con = store.connect(empty=True)
    added = stage.apply_snapshot(con, write_snapshot(tmp_path, "s1", nhsn_rows, T1))["nhsn"]
    result = validate.summarise(validate.run(con, added, today=date(2021, 10, 20)))
    by_name = {g["name"]: g for g in result["gates"]}
    assert by_name["recency"]["status"] == "pass"
    assert by_name["state_coverage"]["status"] == "fail"  # fixture has only CO and MD
    assert result["status"] == "fail"


def test_publish_marts(tmp_path, nhsn_rows):
    con = store.connect(empty=True)
    stage.apply_snapshot(con, write_snapshot(tmp_path, "s1", nhsn_rows, T1))
    out = publish.build(con, out=tmp_path / "marts")
    current = json.loads((out / "current.json").read_text())
    co = current["states"]["CO"]
    assert co["week"] == "2021-10-16"
    assert co["occupancy"] == pytest.approx(7365.71 / 10426.29, abs=1e-4)
    assert "rsv_not_reported" in co["flags"]
    assert current["disclaimer"].startswith("Experimental")
    hist = json.loads((out / "states" / "CO.json").read_text())
    assert len(hist["weeks"]) == len(hist["occupancy"]) == 9


def test_publish_as_of_past_date_hides_later_revisions(tmp_path, nhsn_rows):
    revised = copy.deepcopy(nhsn_rows)
    for r in revised:
        if r["jurisdiction"] == "CO" and r["weekendingdate"].startswith("2021-10-16"):
            r["numinptbedsocc"] = "10000.0"
    con = store.connect(empty=True)
    stage.apply_snapshot(con, write_snapshot(tmp_path, "s1", nhsn_rows, T1))
    stage.apply_snapshot(con, write_snapshot(tmp_path, "s2", revised, T2))
    past = json.loads((publish.build(con, out=tmp_path / "m1", as_of=date(2021, 10, 21)) / "current.json").read_text())
    now = json.loads((publish.build(con, out=tmp_path / "m2") / "current.json").read_text())
    assert past["states"]["CO"]["occupancy"] < 0.75 < now["states"]["CO"]["occupancy"]
