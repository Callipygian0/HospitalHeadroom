"""Area-level (health service area) CDC Rt: staging, publishing, map files."""

import itertools
import json
from datetime import date

import pytest
from surge import hsa_geo, publish, stage, store, validate

CSV = """hsa_code,disease,category,origin_date
004,Influenza,Likely Growing,2026-12-01T00:00:00.000
004,Influenza,Growing,2026-12-08T00:00:00.000
004,RSV,Not Estimated,2026-12-08T00:00:00.000
020,COVID-19,Data Unavailable,2026-12-08T00:00:00.000
020,Influenza,Not Changing,2026-12-08T00:00:00.000
121,Influenza,Declining,2026-12-08T00:00:00.000
121,Influenza,Growing,2026-12-08T00:00:00.000
"""


def _con(tmp_path, csv=CSV):
    p = tmp_path / "cdc_rt_hsa.csv"
    p.write_text(csv)
    con = store.connect(empty=True)
    n = stage.load_rt_hsa(con, p, date(2026, 12, 10), "t1")
    store.append(con)
    return con, n, p


def test_stage_keeps_estimates_drops_gaps_and_conflicts(tmp_path):
    con, n, _ = _con(tmp_path)
    # 004 x2 and 020 flu; Not Estimated / Data Unavailable give no row;
    # 121 has two categories on one date and is dropped rather than guessed.
    assert n == 3
    rows = con.execute("SELECT geo, metric, target_week, value FROM obs ORDER BY geo, target_week").fetchall()
    assert rows[0] == ("hsa:004", "rt_category_flu", date(2026, 12, 1), 1.0)
    assert {r[0] for r in rows} == {"hsa:004", "hsa:020"}


def test_restaging_same_history_adds_nothing(tmp_path):
    con, _, p = _con(tmp_path)
    stage.load_rt_hsa(con, p, date(2026, 12, 11), "t2")
    assert store.append(con) == 0


def test_hsa_trends_aligns_weeks_with_nulls(tmp_path):
    con, _, _ = _con(tmp_path)
    t = publish.hsa_trends(con)
    assert t["weeks"] == ["2026-12-01", "2026-12-08"]
    assert t["areas"]["004"]["flu"] == ["Likely growing", "Growing"]
    assert t["areas"]["020"]["flu"] == [None, "Not changing"]
    assert "covid" not in t["areas"]["020"] and "121" not in t["areas"]


def test_hsa_trends_none_without_data():
    assert publish.hsa_trends(store.connect(empty=True)) is None


@pytest.mark.parametrize("name, abbr, want", [
    ("Albany (Albany), NY - Rensselaer, NY", "NY", "Albany – Rensselaer"),
    ("Kings (New York), NY - Queens, NY", "NY", "Kings (New York) – Queens"),
    ("Chautauqua, NY", "NY", "Chautauqua"),
    ("Hartford (Hartford), CT - Tolland, CT", "CT", "Hartford – Tolland"),
])
def test_short_name(name, abbr, want):
    assert hsa_geo.short_name(name, abbr) == want


def _topo():
    """Three unit squares in a row (counties 1, 2, 3); 1 and 2 form one area."""
    pts = lambda *xy: [list(p) for p in xy]
    arcs = [
        pts((0, 0), (0, 1)),          # 0 left edge of A
        pts((0, 1), (1, 1)),          # 1 top A
        pts((1, 1), (1, 0)),          # 2 A|B
        pts((1, 0), (0, 0)),          # 3 bottom A
        pts((1, 1), (2, 1)),          # 4 top B
        pts((2, 1), (2, 0)),          # 5 B|C
        pts((2, 0), (1, 0)),          # 6 bottom B
        pts((2, 1), (3, 1), (3, 0), (2, 0)),  # 7 outer C
    ]
    # absolute -> delta encoding, unit transform
    enc = [[a[0]] + [[b[0] - p[0], b[1] - p[1]] for p, b in itertools.pairwise(a)] for a in arcs]
    geoms = [
        {"type": "Polygon", "id": "99001", "properties": {"name": "One"}, "arcs": [[0, 1, 2, 3]]},
        {"type": "Polygon", "id": "99002", "properties": {"name": "Two"}, "arcs": [[~2, 4, 5, 6]]},
        {"type": "Polygon", "id": "99003", "properties": {"name": "Three"}, "arcs": [[~5, 7]]},
    ]
    return {"transform": {"scale": [1, 1], "translate": [0, 40]}, "arcs": enc,
            "objects": {"counties": {"geometries": geoms}}}


def test_build_state_borders_and_labels_inside_areas():
    topo = _topo()
    rows = [{"county_code": "99001", "hsa_code": "100", "hsa_name": "One, ZZ - Two, ZZ"},
            {"county_code": "99002", "hsa_code": "100", "hsa_name": "One, ZZ - Two, ZZ"},
            {"county_code": "99003", "hsa_code": "200", "hsa_name": "Three, ZZ"}]
    g = hsa_geo.build_state(topo, hsa_geo._decode_arcs(topo), "99", "ZZ", rows)
    assert g["names"] == {"100": "One – Two", "200": "Three"}
    assert len(g["hsaBorders"]) == 1  # only the B|C edge; A|B is inside area 100
    assert len(g["stateEdge"]) == 6
    _assert_labels_inside(g)


def _rings(d):
    return [[tuple(map(float, p.split(","))) for p in r.rstrip("Z").split("L")] for r in d[1:].split("M")]


def _assert_labels_inside(g):
    rings = {f: _rings(c["d"]) for f, c in g["counties"].items()}
    for key in ("labels", "labelsWide"):
        for h, pt in g[key].items():
            assert any(hsa_geo.inside(pt, rings[f]) for f, c in g["counties"].items() if c["hsa"] == h), (g["geo"], key, h)


def test_committed_map_files_labels_inside_and_index_matches():
    index = json.loads(hsa_geo.INDEX.read_text())
    for abbr, codes in index["states"].items():
        g = json.loads((hsa_geo.SITE_DIR / f"{abbr}.json").read_text())
        assert sorted(g["names"]) == codes
        assert {c["hsa"] for c in g["counties"].values()} == set(codes)
        _assert_labels_inside(g)


def test_map_gate_warns_on_areas_not_drawn(tmp_path, monkeypatch):
    con, _, _ = _con(tmp_path)
    idx = tmp_path / "index.json"
    idx.write_text(json.dumps({"states": {"CT": ["004"]}}))
    monkeypatch.setattr(hsa_geo, "INDEX", idx)
    g = validate._hsa_map_gate(con)
    assert g.status == "warn" and "020" in g.detail
    idx.write_text(json.dumps({"states": {"CT": ["004", "020"]}}))
    assert validate._hsa_map_gate(con).status == "pass"


NSSP = """hsa_nci_id,week_end,percent_visits_covid,percent_visits_influenza,percent_visits_rsv,ed_covid_level,ed_flu_level,ed_rsv_level
94,2026-12-12T00:00:00.000,,,,Data Unavailable,Data Unavailable,Data Unavailable
81,2026-12-05T00:00:00.000,1.4,1.85,0.0,Moderate,Low,Very Low
81,2026-12-12T00:00:00.000,1.42,1.98,0.1,Moderate,High,Limited Data
7,2026-12-12T00:00:00.000,0.5,3.0,0.2,Low,Very High,Low
7,2026-12-12T00:00:00.000,0.5,3.1,0.2,Low,Very High,Low
"""


def _ed(tmp_path):
    p = tmp_path / "nssp_ed.csv"
    p.write_text(NSSP)
    con = store.connect(empty=True)
    n = stage.load_nssp_ed(con, p, date(2026, 12, 16), "t1")
    store.append(con)
    return con, n


def test_nssp_levels_coded_gaps_dropped_conflicts_dropped(tmp_path):
    con, _ = _ed(tmp_path)
    got = {(g, m, w.isoformat()): v for g, m, w, v in
           con.execute("SELECT geo, metric, target_week, value FROM obs").fetchall()}
    # CDC spells flu "influenza" in the percent column and "flu" in the level column
    assert got[("hsa:081", "ed_level_flu", "2026-12-12")] == 3.0  # High
    assert got[("hsa:081", "ed_pct_flu", "2026-12-12")] == 1.98
    assert got[("hsa:081", "ed_level_covid", "2026-12-05")] == 2.0
    assert ("hsa:081", "ed_level_rsv", "2026-12-12") not in got  # Limited Data: no level
    assert got[("hsa:081", "ed_pct_rsv", "2026-12-12")] == 0.1  # ...but the share is kept
    assert not any(g == "hsa:094" for g, _, _ in got)  # Data Unavailable throughout
    # area 007 came with two flu shares for one week: that value is dropped; agreeing values kept
    assert ("hsa:007", "ed_pct_flu", "2026-12-12") not in got
    assert got[("hsa:007", "ed_level_flu", "2026-12-12")] == 4.0


def test_hsa_ed_published_shape(tmp_path):
    con, _ = _ed(tmp_path)
    e = publish.hsa_ed(con)
    assert e["weeks"] == ["2026-12-05", "2026-12-12"]
    assert e["areas"]["081"]["flu"] == {"level": [1, 3], "pct": [1.85, 1.98]}
    assert e["areas"]["081"]["rsv"]["level"] == [0, None]


def test_map_gate_counts_ed_areas(tmp_path, monkeypatch):
    con, _ = _ed(tmp_path)
    idx = tmp_path / "index.json"
    idx.write_text(json.dumps({"states": {"NY": ["081"]}}))
    monkeypatch.setattr(hsa_geo, "INDEX", idx)
    g = validate._hsa_map_gate(con)
    assert g.status == "warn" and "007" in g.detail


NSSP_STATE = """hsa_nci_id,week_end,percent_visits_covid,percent_visits_influenza,percent_visits_rsv,ed_covid_level,ed_flu_level,ed_rsv_level,fips
All,2026-12-12T00:00:00.000,0.9,2.5,0.2,Low,Moderate,Low,42000
All,2026-12-12T00:00:00.000,0.4,2.8,0.1,Low,Low,Data Unavailable,2000
"""


def test_statewide_ed_rows_fall_back_by_state(tmp_path):
    con, _ = _ed(tmp_path)
    p = tmp_path / "nssp_ed_state.csv"
    p.write_text(NSSP_STATE)
    assert stage.load_nssp_ed(con, p, date(2026, 12, 16), "t1", source="nssp_ed_state") == 11
    store.append(con)
    e = publish.hsa_ed(con)
    assert e["states"]["PA"]["flu"] == {"level": [None, 2], "pct": [None, 2.5]}  # fips 42000 -> PA
    assert "level" not in e["states"]["AK"]["rsv"]  # Data Unavailable: no level, share kept
    assert e["states"]["AK"]["rsv"]["pct"] == [None, 0.1]
    assert "PA" not in e["areas"]
