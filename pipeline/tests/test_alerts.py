"""Personal alerts: rules fire on new crossings only, and nothing is sent twice."""
import json

import httpx

from surge import alerts


def _outlook(chances, ref="2026-12-19"):
    """chances: geo -> chance of passing 90% in each of two weeks."""
    return {"forecast_reference_date": ref, "thresholds": [0.85, 0.90],
            "states": {g: {"observed_week": "2026-12-12", "occupancy_now": 0.8, "low_coverage": False,
                           "weeks": ["2026-12-19", "2026-12-26", "2027-01-02"],
                           "exceed": [[0.9, 0.9, 0.9], [c[0], c[1], 0.99]]} for g, c in chances.items()}}


def test_reached_only_on_crossing():
    st = {"VT": {"weeks": ["a", "b"], "occupancy": [0.84, 0.91], "reporting_share": [0.9, 0.7]},
          "NY": {"weeks": ["a", "b"], "occupancy": [0.86, 0.88], "reporting_share": [0.9, 0.9]},  # already over
          "CA": {"weeks": ["a", "b"], "occupancy": [0.80, None], "reporting_share": [0.9, None]}}
    r = alerts.reached(st)
    assert [(a["geo"], a["threshold"], a["low_reporting"]) for a in r] == [("VT", 0.90, True)]


def test_building_over_and_jump_within_two_weeks():
    prev = _outlook({"AA": (0.3, 0.4), "BB": (0.1, 0.1), "CC": (0.6, 0.6), "DD": (0.1, 0.1)})
    now = _outlook({"AA": (0.3, 0.55), "BB": (0.2, 0.26), "CC": (0.7, 0.7), "DD": (0.1, 0.1)})
    got = {a["geo"]: a["kind"] for a in alerts.building(now, prev)}
    # week 3 (0.99) is outside "within 2 weeks"; CC was already over 50% and rose only 10 points
    assert got == {"AA": "over", "BB": "jump"}
    assert alerts.building(now, None) == []


def _trends(level, pct, trend):
    return {"areas": {"001": {"flu": [None, trend]}}, "ed": {"weeks": ["w1", "w2", "w3"],
            "areas": {"001": {"flu": {"level": level, "pct": pct}, "rsv": {"pct": [1, 2, 3]}}}}}


def test_local_needs_two_high_weeks_rising_and_growing():
    names = {"001": ("Somewhere – Else", ["NY"])}
    hit = alerts.local(_trends([1, 3, 4], [1.0, 2.0, 3.0], "Growing"), names)
    assert [(a["name"], a["states"], a["pct_before"]) for a in hit] == [("Somewhere – Else", ["NY"], 1.0)]
    assert alerts.local(_trends([1, 2, 4], [1.0, 2.0, 3.0], "Growing"), names) == []   # one week only
    assert alerts.local(_trends([3, 3, 4], [1.0, 2.0, 3.0], "Growing"), names) == []   # not new
    assert alerts.local(_trends([1, 3, 4], [1.0, 3.0, 2.0], "Growing"), names) == []   # share fell
    assert alerts.local(_trends([1, 3, 4], [1.0, 2.0, 3.0], "Not changing"), names) == []


def _found():
    return {"reached": [{"key": "reached:VT:0.90:b", "geo": "VT", "threshold": 0.9, "week": "2026-12-12",
                         "now": 0.91, "before": 0.84, "low_reporting": False}],
            "building": [], "local": [], "outlook": {}}


def test_send_skips_what_was_sent(monkeypatch):
    posted = []

    def handler(req):
        if req.method == "GET":
            return httpx.Response(200, json=[{"body": "x <!-- keys: reached:VT:0.90:b -->"}] if posted else [])
        posted.append(json.loads(req.content))
        return httpx.Response(201, json={"html_url": "https://github.com/o/r/issues/1"})

    monkeypatch.setattr(alerts, "_client", lambda token: httpx.Client(
        base_url=alerts.API, transport=httpx.MockTransport(handler)))
    assert alerts.send(_found(), "t", "o/r") == "https://github.com/o/r/issues/1"
    assert alerts.send(_found(), "t", "o/r") is None  # the same alert again: already sent
    assert len(posted) == 1 and posted[0]["title"] == "Headroom alert: 1 state (VT)"
    assert "reached:VT:0.90:b" in posted[0]["body"] and "not official guidance" in posted[0]["body"]
