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
# HHS mandate and the start of NHSN mandatory reporting (1 Nov 2024).
VOLUNTARY_GAP = (date(2024, 5, 1), date(2024, 10, 31))

# Below this share of hospitals reporting, a state-week is flagged as low coverage.
MIN_REPORTING_SHARE = 0.80
