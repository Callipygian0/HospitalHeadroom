"""Paths and constants shared across pipeline stages."""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

ROOT = Path(os.environ.get("SURGE_ROOT", Path(__file__).resolve().parents[2]))
DATA = ROOT / "data"
RAW = DATA / "raw"  # one folder per snapshot: raw/<snapshot_id>/
STAGED = DATA / "staged"
OBSERVATIONS = STAGED / "observations.parquet"  # the bitemporal store
MARTS = DATA / "marts"  # site-ready files
LATEST = DATA / "LATEST.json"  # committed each run: audit trail + cron keep-alive

# 50 states + DC. PR and territories are reported too, but coverage is uneven;
# they are staged (geo kept) but not required by quality gates.
STATES = (
    "AK AL AR AZ CA CO CT DC DE FL GA HI IA ID IL IN KS KY LA MA MD ME MI MN MO "
    "MS MT NC ND NE NH NJ NM NV NY OH OK OR PA RI SC SD TN TX UT VA VT WA WI WV WY"
).split()

# Known reporting gap: hospital reporting was voluntary between the end of the
# HHS mandate and the start of NHSN mandatory reporting (1 Nov 2024). Dates are
# the week-ending dates where median state coverage is below 80% in the data
# itself (checked against the 2026-12-17 snapshot), not the policy dates.
VOLUNTARY_GAP = (date(2024, 5, 11), date(2024, 11, 2))

# Below this share of hospitals reporting, a state-week is flagged as low coverage.
MIN_REPORTING_SHARE = 0.80

TRENDS = STAGED / "trends.parquet"  # FluSight rate-trend probabilities (see forecasts.py)
FORECASTS = STAGED / "forecasts.parquet"  # forecast-hub quantiles, versioned by reference date

# Forecast hubs use FIPS codes; NHSN uses postal abbreviations.
FIPS_TO_ABBR = dict(
    pair.split(":")
    for pair in (
        "01:AL 02:AK 04:AZ 05:AR 06:CA 08:CO 09:CT 10:DE 11:DC 12:FL 13:GA 15:HI 16:ID 17:IL "
        "18:IN 19:IA 20:KS 21:KY 22:LA 23:ME 24:MD 25:MA 26:MI 27:MN 28:MS 29:MO 30:MT 31:NE "
        "32:NV 33:NH 34:NJ 35:NM 36:NY 37:NC 38:ND 39:OH 40:OK 41:OR 42:PA 44:RI 45:SC 46:SD "
        "47:TN 48:TX 49:UT 50:VT 51:VA 53:WA 54:WV 55:WI 56:WY 72:PR US:US"
    ).split()
)
