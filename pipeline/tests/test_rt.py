from datetime import date

from surge import publish, stage, store

CSV = """origin_date,target_date,horizon,estimate_level,county_name,county_code,hsa_name,hsa_code,state_name,state_code,disease,category,p_growing,median,lower_95,upper_95
2026-12-01,2026-12-01,0,state,,,,,Washington,53,Influenza,Growing,0.97,1.2,1.1,1.3
2026-12-08,2026-12-08,0,state,,,,,Washington,53,Influenza,Likely Declining,0.2,0.95,0.8,1.05
2026-12-08,2026-12-08,0,state,,,,,Washington,53,RSV,Not Estimated,,,,
2026-12-08,2026-12-08,0,state,,,,,Alabama,01,COVID-19,Not Changing,0.5,1.0,0.9,1.1
"""


def _load(tmp_path):
    p = tmp_path / "cdc_rt.csv"
    p.write_text(CSV)
    con = store.connect(empty=True)
    assert stage.load_rt(con, p, date(2026, 12, 11), "t") == 9  # 3 estimated rows x 3 metrics
    store.append(con)
    return con


def test_rt_latest_uses_cdc_labels_and_newest_date(tmp_path):
    con = _load(tmp_path)
    d, rt = publish.rt_latest(con, as_of=date(2026, 12, 12))
    assert d == date(2026, 12, 8)
    assert rt["WA"]["flu"] == {"trend": "Likely declining", "p_growing": 0.2, "rt": 0.95}
    assert "rsv" not in rt["WA"]  # Not Estimated: shown as nothing
    assert rt["AL"]["covid"]["trend"] == "Not changing"


def test_rt_hidden_when_stale(tmp_path):
    con = _load(tmp_path)
    d, rt = publish.rt_latest(con, as_of=date(2027, 2, 1))
    assert rt == {}
