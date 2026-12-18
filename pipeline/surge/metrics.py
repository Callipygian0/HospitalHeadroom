"""Canonical metric dictionary.

Every source column we use is mapped to one vocabulary here, so HHS-era and
NHSN-era data (and any future source) land under the same metric names.

Rule: we store only *counts* from sources and compute every ratio ourselves.
NHSN's precomputed percentage columns are not unit-consistent (the same column
appears as both 0.93 and 93.0 in real API pages), so they are not used.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Metric:
    name: str
    column: str
    description: str
    # "auto_fraction": source mixes 0-1 and 0-100 scales; values > 1.5 are divided by 100.
    scale: str | None = None


NHSN_METRICS: tuple[Metric, ...] = (
    # Capacity and census (weekly averages of daily values, hence fractional)
    Metric("inpatient_beds", "numinptbeds", "Staffed inpatient beds, weekly mean"),
    Metric("inpatient_beds_occupied", "numinptbedsocc", "Occupied inpatient beds, weekly mean"),
    Metric("icu_beds", "numicubeds", "Staffed ICU beds, weekly mean"),
    Metric("icu_beds_occupied", "numicubedsocc", "Occupied ICU beds, weekly mean"),
    Metric("covid_inpatients", "totalconfc19hosppats", "Confirmed COVID-19 inpatients, weekly mean"),
    Metric("flu_inpatients", "totalconffluhosppats", "Confirmed influenza inpatients, weekly mean"),
    Metric("rsv_inpatients", "totalconfrsvhosppats", "Confirmed RSV inpatients, weekly mean"),
    Metric("covid_icu_patients", "totalconfc19icupats", "Confirmed COVID-19 ICU patients, weekly mean"),
    Metric("flu_icu_patients", "totalconffluicupats", "Confirmed influenza ICU patients, weekly mean"),
    Metric("rsv_icu_patients", "totalconfrsvicupats", "Confirmed RSV ICU patients, weekly mean"),
    # Flows (weekly totals)
    Metric("covid_admissions", "totalconfc19newadm", "New confirmed COVID-19 admissions, weekly total"),
    Metric("flu_admissions", "totalconfflunewadm", "New confirmed influenza admissions, weekly total"),
    Metric("rsv_admissions", "totalconfrsvnewadm", "New confirmed RSV admissions, weekly total"),
    # Second exception to "counts only": CDC's admission rates per 100,000, the
    # exact figures CDC's admission levels are defined on (levels.py). Plain
    # rates, one scale; used only to replay CDC's levels, never in the model.
    Metric("covid_admission_rate", "totalconfc19newadmper100k", "CDC rate of new COVID-19 admissions per 100,000"),
    Metric("flu_admission_rate", "totalconfflunewadmper100k", "CDC rate of new influenza admissions per 100,000"),
    Metric("rsv_admission_rate", "totalconfrsvnewadmper100k", "CDC rate of new RSV admissions per 100,000"),
    # Reporting coverage (counts of hospitals)
    Metric("hospitals_reporting_beds", "numinptbedshosprep", "Hospitals reporting inpatient beds"),
    # The one exception to "counts only": NHSN publishes no count of hospitals
    # expected to report, so the reporting share is taken as given, after
    # normalising its mixed scale.
    Metric(
        "share_hospitals_reporting_beds",
        "numinptbedsperchosprep",
        "Share of hospitals reporting inpatient beds (0-1)",
        scale="auto_fraction",
    ),
    # CDC's own published occupancy %, staged only to cross-check our computed
    # ratio every week (validate.py); never used in models.
    Metric(
        "cdc_published_inpatient_occupancy",
        "pctinptbedsocc",
        "CDC-published share of inpatient beds occupied (0-1), cross-check only",
        scale="auto_fraction",
    ),
)

NHSN_GEO_COLUMN = "jurisdiction"
NHSN_WEEK_COLUMN = "weekendingdate"
NHSN_REQUIRED_COLUMNS = (NHSN_GEO_COLUMN, NHSN_WEEK_COLUMN) + tuple(m.column for m in NHSN_METRICS)
