# Adding the three viruses together (M2 step 4)

*2026-12-17. Drafted with an AI coding assistant; for Maria's review.*

`model.outlook(viruses=("flu", "covid", "rsv"))` now gives a full M2 outlook:

    occupancy = non-resp baseline + holiday shift
              + Σ_virus  stay_virus × admissions_virus / beds

CDC publishes each virus's forecast as quantiles, with no information on how the
three move together. So, as agreed, we compute two ways:

- **Moving together** (comonotone): add the quantiles level by level. This gives the
  widest spread. Stored in `occupancy_quantiles`, so the existing exceedance, band
  and "within N weeks" code uses it unchanged.
- **Independent:** each virus is cut into 100 equal-probability slices, the
  viruses are added slice against slice, and the quantiles are read back. This
  gives a narrower spread. Stored in `occupancy_quantiles_independent`; pass
  `independent=True` to `p_exceed`, `within` and `band`.

Both add the baseline's own uncertainty on top, as M1 does. A virus with no census
stays inside the baseline. A virus with a census but no forecast for that week is
held at today's share and flagged `<virus>_forecast_missing`.

**Checks:**
- With two normal distributions, "together" gives exactly 2σ and "independent"
  gives √2·σ (to within 0.05).
- The default (flu-only) output is identical to before, live and to the last decimal.
- Speed: 2.1 s for all states, against 1.7 s for flu only.

## Live, as of the 2026-12-19 forecast round

| | Median beds, 3 wks out | 90th pct | Chance >85% within 3 wks (lower end) |
|---|---|---|---|
| US, M1 | 76.0% | 78.2% | 1% |
| US, M2 | 76.5% | 79.1% | 1% |
| VT, M1 / M2 | 84.3 / 85.8% | 91.3 / 93.6% | 29 / 34% |
| WA, M1 / M2 | 87.2 / 87.6% | 91.4 / 92.3% | 89 / 90% |
| NY, M1 / M2 | 79.9 / 80.9% | 83.1 / 85.0% | 3 / 5% |

Across states, M2's median is about 0.5 pt higher and its 90th percentile about
1 pt higher. COVID-19 and RSV forecasts expect a winter rise; M1's "everything
else" assumed it would stay put. M2's chances run from 2.5 pt lower to 7 pt higher
than M1's.

## A wrinkle in the agreed headline

We agreed that the headline uses "moving together" because it is the cautious
case. **That is true only for thresholds above where a state is likely to be.**
When a state is probably *already* over the line, a wider spread *lowers* the
chance (more room to dip under). Live, "independent" came out higher in 15 of 636
state × threshold × window cells, by at most 1.3 pt.

**Proposal:** the headline is the **higher of the two**. That is truly the cautious
reading, and it costs nothing. The lower of the two is the other end of the range.
The difference is small today, but it would matter in a big COVID-19 year.

## Not done yet

- The site and `outlook.json` still show M1. Publishing waits for the step 5
  backtest and the step 6 wording.
- **Step 5:** backtest M2 against M1. COVID-19 covers 2024-11 onwards and RSV
  2025-09 onwards, so the evidence for RSV is about one season.
