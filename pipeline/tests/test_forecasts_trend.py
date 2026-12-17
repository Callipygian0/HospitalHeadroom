from datetime import date

from surge import forecasts

CSV = b"""reference_date,target,horizon,target_end_date,location,output_type,output_type_id,value
2025-01-11,wk inc flu hosp,0,2025-01-11,53,quantile,0.5,120
2025-01-11,wk flu hosp rate change,0,2025-01-11,53,pmf,increase,0.4
2025-01-11,wk flu hosp rate change,0,2025-01-11,53,pmf,large_increase,0.1
2025-01-11,wk flu hosp rate change,0,2025-01-11,53,pmf,stable,0.5
2025-01-11,wk flu hosp rate change,0,2025-01-11,99,pmf,stable,0.5
2025-01-11,peak week inc flu hosp,0,2025-01-11,53,pmf,2025-01-18,0.5
"""


def test_parse_trend_keeps_only_rate_change_pmf():
    hub = forecasts.HUBS[0]
    rows = forecasts.parse_trend(hub, CSV, "sha")
    assert [(r[1], r[5], r[6]) for r in rows] == [("WA", "increase", 0.4), ("WA", "large_increase", 0.1), ("WA", "stable", 0.5)]
    assert rows[0][2] == date(2025, 1, 11)
    assert len(forecasts.parse(hub, CSV, "sha")) == 1  # quantiles unaffected


class _Http:
    def __init__(self):
        self.asked = []

    def get(self, url):
        self.asked.append(url)

        class R:
            status_code = 200
            content = CSV

            def raise_for_status(self):
                return self
        return R()


def test_backfill_fills_rounds_missing_trends_and_saves(tmp_path, monkeypatch):
    monkeypatch.setattr(forecasts.config, "RAW", tmp_path / "raw")
    con = forecasts.connect(tmp_path / "forecasts.parquet")
    con.executemany(f"INSERT INTO fc VALUES ({', '.join('?' * 10)})",
                    forecasts.parse(forecasts.HUBS[0], CSV, "sha"))
    http = _Http()
    assert forecasts.backfill_trends(con, http) == 1
    assert forecasts.backfill_trends(con, http) == 0 and len(http.asked) == 1
    forecasts.save(con, tmp_path / "forecasts.parquet")
    again = forecasts.connect(tmp_path / "forecasts.parquet")
    assert again.execute("SELECT count(*) FROM fct").fetchone()[0] == 3
