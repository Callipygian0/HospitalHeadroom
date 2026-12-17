from datetime import date

from surge import forecasts

HUBS = {h.source: h for h in forecasts.HUBS}

BODY = b"""reference_date,location,horizon,target,target_end_date,output_type,output_type_id,value
2026-12-19,53,0,wk inc covid hosp,2026-12-19,quantile,0.5,120
2026-12-19,53,0,wk inc covid prop ed visits,2026-12-19,quantile,0.5,0.01
2026-12-19,53,0,wk inc rsv hosp,2026-12-19,quantile,0.5,80
2026-12-19,US,1,wk inc covid hosp,2026-12-26,quantile,0.9,9000
"""


def test_three_hubs_registered():
    assert set(HUBS) == {"flusight", "covidhub", "rsvhub"}
    assert HUBS["rsvhub"].url(date(2026, 12, 19)).endswith("/RSVHub-ensemble/2026-12-19-RSVHub-ensemble.csv")


def test_each_hub_keeps_only_its_admissions_target():
    covid = forecasts.parse(HUBS["covidhub"], BODY, "sha")
    assert [(r[1], r[2], r[4], r[7]) for r in covid] == [("covid_admissions", "WA", 0, 120.0), ("covid_admissions", "US", 1, 9000.0)]
    rsv = forecasts.parse(HUBS["rsvhub"], BODY, "sha")
    assert [(r[1], r[2], r[7]) for r in rsv] == [("rsv_admissions", "WA", 80.0)]
