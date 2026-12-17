# Flu strains: shown for context, not used in the model

*2026-12-17. Data: CDC FluView, public health laboratories (`gis.cdc.gov/flu2`), seasons 2022-23 to 2026-27.*

## Question

Some flu strains are thought to be harder on hospitals (A(H3N2) seasons are often
described as worse for older adults). Should the strain mix change Headroom's
bed forecast, for example through length of stay or admissions per bed?

## What the data say

Season-to-date shares of typed specimens (subtyped A plus B), all states:

| Season | Typed | A(H1N1)pdm09 | A(H3N2) | B | A(H5) |
|---|---|---|---|---|---|
| 2022-23 | 26,956 | 29% | 66% | 6% | 0 |
| 2023-24 | 36,825 | 48% | 27% | 25% | 13 |
| 2024-25 | 92,153 | 50% | 44% | 7% | 79 |
| 2025-26 | 51,750 | 14% | 69% | 17% | 2 |
| 2026-27 (to Dec 5) | 11,858 | 97% | 1% | 2% | 6 (WA 4, OR 2) |

Puerto Rico (not on the map) is the exception this season: 41% A(H3N2).

State H3N2 shares vary a lot within a season, which gives a natural test.
Across 231 state-seasons:

- H3N2 share vs Headroom's flu length of stay: r = 0.03 overall; within single
  seasons, −0.17 to 0.14.
- H3N2 share vs admissions per staffed bed within a season: no relationship.

So at the state level, with these data, strain mix does not predict how long
flu patients stay or how hard a state's beds are hit, once you know the season.
Any severity effect is already in CDC's admission forecasts (which see the
same lab data) and in the observed census the dynamic stay model starts from.

Caveats: public health lab counts are a convenience sample (not all states
type the same share of specimens); four-and-a-bit seasons is not many;
age-specific severity (H3N2 in over-65s) may matter more than this test can see.

## Decision

Show the strain mix as context: a "Flu strains" map mode and a row in the
state panel, labelled "Context, not forecast". Do not feed it into the model.
Re-test if a season brings a clearly different mix (e.g. a new subtype).

A(H5) detections are shown as counts with a link to CDC's bird flu page and
no further comment: Headroom has nothing to add to CDC's risk assessment.
