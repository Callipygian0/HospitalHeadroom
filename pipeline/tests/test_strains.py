import json
from datetime import date

import pytest

from surge import publish, stage, store

# Shaped like PostPhase02WHOGetData + GetPhase02InitApp, cut down to two weeks,
# two states, New York City (folded into NY) and one empty region entry.
VIRUSES = [
    {"virusid": 3, "description": "AH3N2", "labtypeid": 1},
    {"virusid": 4, "description": "AH1SWINE", "labtypeid": 1},
    {"virusid": 5, "description": "A-Unk", "labtypeid": 1},
    {"virusid": 6, "description": "B", "labtypeid": 1},
    {"virusid": 8, "description": "BVic", "labtypeid": 1},
    {"virusid": 12, "description": "AH5", "labtypeid": 1},
    {"virusid": 10, "description": "Total_A", "labtypeid": 2},
]
STATES = [
    {"stateid": 32, "statename": "New York", "statefips": "36        "},
    {"stateid": 58, "statename": "New York City", "statefips": "57        "},
    {"stateid": 48, "statename": "Washington", "statefips": "53        "},
]


def _region(rid, counts):
    return [rid, [[v, c, None, c] for v, c in counts.items()], 50.0, 50.0, 0, None, None, 0, 3.0, 1, 0]


def _week(mmwrid, ny, nyc, wa):
    phl = [1, [[5, [_region(32, ny), _region(58, nyc), _region(48, wa), []]]]]
    clin = [2, [[5, [_region(32, {10: 999})]]]]
    return [mmwrid, [phl, clin]]


DOC = {
    "season": 66,
    "viruslist": VIRUSES,
    "states": STATES,
    "mmwr": [{"mmwrid": 1, "weekend": "2026-11-28T00:00:00"}, {"mmwrid": 2, "weekend": "2026-12-05T00:00:00"}],
    "data": {
        "data_structure": ["mmwrid", "..."],
        "data": [
            _week(1, {4: 1}, {4: 1}, {4: 1}),
            _week(2, {4: 10, 3: 2, 6: 1, 8: 1}, {4: 5, 5: 3}, {4: 20, 12: 4}),
        ],
    },
}


def _load(tmp_path, doc=DOC):
    p = tmp_path / "fluview_strains.json"
    p.write_text(json.dumps(doc))
    con = store.connect(empty=True)
    n = stage.load_fluview(con, p, date(2026, 12, 12), "t")
    store.append(con)
    return con, n


def test_load_fluview_uses_last_week_and_folds_cities(tmp_path):
    con, _ = _load(tmp_path)
    got = {
        (g, m): v
        for g, m, v in con.execute("SELECT geo, metric, value FROM obs WHERE target_week = DATE '2026-12-05'").fetchall()
    }
    assert got[("NY", "strain_h1n1pdm09")] == 15  # 10 state + 5 New York City
    assert got[("NY", "strain_b")] == 2  # B + BVic pooled
    assert got[("NY", "strain_a_unsubtyped")] == 3
    assert got[("WA", "strain_h5")] == 4
    assert got[("US", "strain_h1n1pdm09")] == 35
    assert con.execute("SELECT count(*) FROM obs WHERE target_week <> DATE '2026-12-05'").fetchone()[0] == 0
    assert con.execute("SELECT count(*) FROM obs WHERE metric LIKE '%total%'").fetchone()[0] == 0  # clinical labs skipped


def test_load_fluview_rejects_new_layout(tmp_path):
    with pytest.raises(stage.SchemaError):
        _load(tmp_path, {**DOC, "data": {"rows": []}})


def test_strains_latest_counts_and_staleness(tmp_path):
    con, _ = _load(tmp_path)
    s = publish.strains_latest(con, as_of=date(2026, 12, 17))
    assert s["week"] == "2026-12-05"
    assert s["counts"]["NY"] == {"h1n1pdm09": 15, "h3": 2, "b": 2, "h5": 0, "a_unsubtyped": 3}
    assert publish.strains_latest(con, as_of=date(2027, 2, 1)) is None
