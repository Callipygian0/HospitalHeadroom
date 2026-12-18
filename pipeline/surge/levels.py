"""CDC hospital admission levels (Very Low .. Very High) for COVID-19, flu and RSV.

CDC assigns each state a weekly level from its admission rate per 100,000
(CDC's own `totalconf<virus>newadmper100k`) using fixed cut-offs per virus and
state. CDC publishes the levels only from April 2026 (data.cdc.gov vdzy-6i9v),
so to replay past seasons we apply the cut-offs to the rate history.

The cut-offs (cdc_admission_level_thresholds.csv) were copied by hand from
https://www.cdc.gov/nhsn/psc/hospital-respiratory-reporting/data-methods.html
on 2026-12-18 (that page can't be fetched automatically). Each column is the
top of a level: a rate up to `very_low_max` is Very Low, above `high_max` is
Very High. Checked against every level CDC had published (5,607 state-weeks):
no mismatches other than 12 weeks whose rounded rate equals a cut-off exactly.
The `cdc_level_thresholds` gate repeats that check on each new week, so a
change to CDC's cut-offs shows up as a warning.
"""

from __future__ import annotations

import csv
from pathlib import Path

THRESHOLDS_FILE = Path(__file__).with_name("cdc_admission_level_thresholds.csv")
THRESHOLDS_COPIED = "2026-12-18"
NAMES = ("Very Low", "Low", "Moderate", "High", "Very High")
VIRUSES = ("flu", "covid", "rsv")
CDC_COLUMN = {"flu": "flu", "covid": "c19", "rsv": "rsv"}  # as in NHSN column names
TIE = 0.005  # published rates are rounded to 2 decimals; CDC compares the unrounded rate


def thresholds(path: Path = THRESHOLDS_FILE) -> dict[tuple[str, str], tuple[float, float, float, float]]:
    with path.open() as f:
        return {(r["virus"], r["geo"]): tuple(float(r[k]) for k in ("very_low_max", "low_max", "moderate_max", "high_max"))
                for r in csv.DictReader(f)}


def level(rate: float | None, cuts: tuple[float, ...] | None) -> int | None:
    """0 = Very Low .. 4 = Very High; None when the rate or the state's cut-offs are unknown."""
    if rate is None or cuts is None:
        return None
    return sum(rate > c for c in cuts)


def disagrees(rate: float, published: int, cuts: tuple[float, ...]) -> bool:
    """True if CDC's published level can't be explained by `cuts` (a rate within
    rounding of a cut-off may sit on either side)."""
    lo = sum(rate - TIE > c for c in cuts)
    hi = sum(rate + TIE > c for c in cuts)
    return not lo <= published <= hi
