"""CSV versions of the published files (site/data.html)."""
import csv

from surge import publish


def _doc():
    return {
        "forecast_reference_date": "2026-12-19",
        "thresholds": [0.6, 0.85, 1.0],
        "states": {
            "VT": {"observed_week": "2026-12-12", "occupancy_now": 0.8, "low_coverage": False,
                   "weeks": ["2026-12-19", "2026-12-26"], "p10": [0.7, 0.71], "p50": [0.8, 0.82],
                   "p90": [0.9, 0.93], "exceed": [[0.99, 0.99], [0.3, 0.4], [0.01, None]]},
            "AK": {"observed_week": "2026-12-12", "occupancy_now": None, "low_coverage": True,
                   "weeks": [], "p10": [], "p50": [], "p90": [], "exceed": [[], [], []]},
        },
    }


def test_outlook_csv_one_row_per_state_week():
    header, rows = publish.outlook_csv(_doc())
    assert header[-3:] == ["p_above_60", "p_above_85", "p_above_100"]
    assert [r[0] for r in rows] == ["VT", "VT"]  # a state with no forecast weeks has no rows
    second = dict(zip(header, rows[1]))
    assert second["target_week"] == "2026-12-26" and second["p50"] == 0.82 and second["p_above_85"] == 0.4


def test_write_csv_blanks_missing(tmp_path):
    header, rows = publish.outlook_csv(_doc())
    publish._write_csv(tmp_path / "o.csv", header, rows)
    with open(tmp_path / "o.csv", newline="") as f:
        got = list(csv.DictReader(f))
    assert got[1]["p_above_100"] == "" and got[0]["p_above_100"] == "0.01"
    assert got[0]["low_coverage"] == "False"
