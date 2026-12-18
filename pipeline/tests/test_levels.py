from datetime import date

from surge import levels, stage, store, validate


def test_table_complete_and_ordered():
    t = levels.thresholds()
    assert len(t) == 3 * 57 and ("flu", "US") in t
    assert all(list(c) == sorted(c) for c in t.values())


def test_level_and_ties():
    cuts = levels.thresholds()[("covid", "WA")]  # 2.07, 3.19, 5.00, 6.16
    assert [levels.level(x, cuts) for x in (2.07, 2.08, 6.17)] == [0, 1, 4]
    assert levels.level(None, cuts) is None and levels.level(1.0, None) is None
    assert not levels.disagrees(2.07, 1, cuts)  # rounded onto the cut-off: either side is fine
    assert levels.disagrees(2.5, 3, cuts)


CSV = """jurisdiction,weekendingdate,totalconfc19newadmper100k,totalconfflunewadmper100k,totalconfrsvnewadmper100k,totalconfc19newadmper100klevel,totalconfflunewadmper100klevel,totalconfrsvnewadmper100klevel
WA,2026-12-05T00:00:00.000,1.0,3.0,0.2,Very Low,Moderate,Very Low
USA,2026-12-05T00:00:00.000,1.0,1.0,0.5,Very Low,Very Low,Data Unavailable
"""


def test_stage_and_gate(tmp_path):
    f = tmp_path / "cdc_levels.csv"
    f.write_text(CSV)
    con = store.connect(empty=True)
    stage.load_cdc_levels(con, f, date(2026, 12, 11), "s1")
    store.append(con)
    got = dict(con.execute("SELECT metric, value FROM obs WHERE geo = 'WA'").fetchall())
    assert got["cdc_level_flu"] == 2 and got["cdc_level_rate_flu"] == 3.0
    assert con.execute("SELECT count(*) FROM obs WHERE geo = 'US' AND metric = 'cdc_level_rsv'").fetchone()[0] == 0
    assert validate._level_thresholds_gate(con).status == "pass"
    f.write_text(CSV.replace("Moderate", "High"))  # CDC moved WA flu's cut-offs
    stage.load_cdc_levels(con, f, date(2026, 12, 18), "s2")
    store.append(con)
    g = validate._level_thresholds_gate(con)
    assert g.status == "warn" and "('WA', 'flu')" in g.detail
