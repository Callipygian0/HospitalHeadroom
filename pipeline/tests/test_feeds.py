import json
import xml.etree.ElementTree as ET
from datetime import UTC, datetime

from surge import feeds, ledger

NS = {"a": "http://www.w3.org/2005/Atom"}


def _doc(obs, ref, ex90, occ=0.88):
    # thresholds 0.85/0.90/0.95; weeks: ref week and the week after; exceed is [threshold][week]
    return {
        "generated_at": "x", "model": "flu-only M1", "forecast_reference_date": ref,
        "thresholds": [0.85, 0.9, 0.95],
        "states": {
            "VT": {"observed_week": obs, "occupancy_now": occ, "weeks": [ref, "2026-12-26"],
                   "p10": [0.8, 0.8], "p50": [0.86, 0.85], "p90": [0.92, 0.9],
                   "exceed": [[0.6, 0.7], ex90, [0.01, 0.01]]},
            "US": {"observed_week": obs, "occupancy_now": 0.77, "weeks": [ref, "2026-12-26"],
                   "p10": [0.7, 0.7], "p50": [0.77, 0.77], "p90": [0.8, 0.8],
                   "exceed": [[0.01, 0.01], [0.01, 0.01], [0.01, 0.01]]},
        },
    }


def _ledger(tmp_path):
    con = ledger.connect(path=tmp_path / "none.parquet")
    for i, (doc, t) in enumerate([
        (_doc("2026-12-05", "2026-12-19", [0.11, 0.05]), datetime(2026, 12, 17, 20, tzinfo=UTC)),
        (_doc("2026-12-05", "2026-12-19", [0.12, 0.05]), datetime(2026, 12, 17, 22, tzinfo=UTC)),  # re-run, same inputs
        (_doc("2026-12-12", "2026-12-19", [0.28, 0.4]), datetime(2026, 12, 18, 18, tzinfo=UTC)),
    ]):
        (tmp_path / "outlook.json").write_text(json.dumps(doc))
        ledger.record(con, tmp_path, f"s{i}", "abc", t)
    return con


def test_one_update_per_set_of_inputs_latest_version_wins(tmp_path):
    us = feeds.updates(_ledger(tmp_path))
    assert [u["observed"].isoformat() for u in us] == ["2026-12-05", "2026-12-12"]
    assert feeds.within(us[0], "VT", 0.9, 1) == 0.12  # the 22:00 re-run, not the 20:00 one
    assert feeds.within(us[1], "VT", 0.9, 1) == 0.28  # 1-week window: the reference week only
    assert feeds.within(us[1], "VT", 0.9, 2) == 0.4   # 2 weeks: the larger of the two weeks
    assert feeds.within(us[1], "XX", 0.9, 2) is None


def test_feeds_are_valid_atom_newest_first(tmp_path):
    con = _ledger(tmp_path)
    assert feeds.write(con, tmp_path) == 53
    vt = ET.parse(tmp_path / "feeds" / "VT.xml").getroot()
    entries = vt.findall("a:entry", NS)
    assert [e.find("a:title", NS).text for e in entries] == [
        "Vermont: 40% chance beds pass 90% within 2 weeks (was 12%)",
        "Vermont: 12% chance beds pass 90% within 2 weeks",
    ]
    assert entries[0].find("a:updated", NS).text == "2026-12-18T18:00:00Z"
    assert entries[0].find("a:id", NS).text == "tag:hospitalheadroom.org,2026:VT:2026-12-19:2026-12-12"
    html = entries[0].find("a:content", NS).text
    assert "CDC hospital data to the week ending Dec 12, 2026" in html and "88.0%" in html
    assert "Not official guidance" in html
    assert vt.find("a:link[@rel='self']", NS).get("href") == "https://hospitalheadroom.org/data/feeds/VT.xml"
    # a state with no outlook still gets a valid, empty feed
    assert ET.parse(tmp_path / "feeds" / "WY.xml").getroot().findall("a:entry", NS) == []


def test_all_states_feed_lists_moves_of_five_points(tmp_path):
    feeds.write(_ledger(tmp_path), tmp_path)
    root = ET.parse(tmp_path / "feeds" / "all.xml").getroot()
    first = root.find("a:entry", NS)
    assert first.find("a:title", NS).text == "1 state moved 5+ points (data to Dec 12, 2026)"
    html = first.find("a:content", NS).text
    assert "Vermont</a> 12% → 40%" in html and "Above 90% within 2 weeks" in html
    assert "Above 85% within 2 weeks" not in html  # 85%: 70% both times, no move
