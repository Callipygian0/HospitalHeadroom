# Length of stay by virus (M2 step 2)

*2026-12-17. Drafted with an AI coding assistant; for Maria's review.*

To turn forecast **admissions** into **beds occupied**, we need how long patients stay.
M1 estimates this for flu with Little's law; M2 uses the same rule for COVID-19 and RSV
(`model.los_by_virus`).

**Rule (unchanged from M1):** over the 8 weeks to each state's newest data week,
L = Σ(weekly mean inpatients) / Σ(weekly admissions). Small states are pulled
towards the national figure with a pseudo-count of 400 admissions, then clamped to
2–14 days. For flu, the new function reproduces M1's numbers exactly (checked live
and in a test).

## National stay by season (NHSN, July–June seasons)

| Season | Flu (days) | COVID-19 (days) | RSV (days) |
|---|---|---|---|
| 2022-23 | 5.1 | 6.1 | n/a |
| 2023-24 | 5.1 | 5.5 | 5.4* |
| 2024-25 | 4.7 | 5.7 | 4.6 |
| 2025-26 | 4.9 | 6.0 | 5.2 |
| 2026-27 so far | 4.7 | 5.6 | 4.9 |

\* NHSN RSV reporting began partway through the season.

**Now (8 weeks to the latest data):**

| | National | State range after shrinking (median) | Median state admissions in 8 weeks |
|---|---|---|---|
| Flu | 4.6 d | 2.9–8.3 (4.6) | 895 |
| COVID-19 | 5.7 d | 3.9–9.5 (5.7) | 496 |
| RSV | 4.1 d | 3.0–9.3 (4.1) | 72 |

## What this means

- **COVID-19 patients stay about a day longer than flu patients**, consistently, in
  every season. So a COVID-19 admission costs ~20% more bed-weeks than a flu one.
- **RSV is close to flu** nationally. But RSV admissions are small: the median state
  sees about 9 a week, so almost every state's RSV stay is simply the national
  figure. Before shrinking, state values ranged from 0.8 to 17 days, which is noise.
  This is the shrinkage doing its job.
- **The ratios are stable from season to season** (within about ±0.5 day), so
  short-window noise matters more than drift.

## Caveats

- **Little's law assumes a steady state.** In a fast rise, the census lags
  admissions and the ratio reads low; in a fall, it reads high. M1 has the same
  bias for flu; the M2 backtest will show whether it matters.
- **RSV mixes very different patients:** infants (short stays, high volume) and
  older adults (longer stays). A shift in the age mix moves the average, and NHSN
  does not split census by age. We accept this for now.
- **The COVID-19 census includes incidental cases** (patients admitted for something
  else who test positive). The admissions count is defined in the same way, so the
  ratio is consistent, but these are not all beds *caused* by COVID-19.
- **Comparison with prior art:** ForecastHospBurden (JHU) fits a time-varying stay
  by optimisation over a 90-day window, rather than taking a ratio. One of their
  sample scripts quotes "All Time CDC Mean LoS Estimate: 3.9" days for COVID-19,
  shorter than our 5.5–6. We haven't traced where that figure comes from: it may
  date from a different era, or use daily rather than weekly counts. Worth asking
  when we contact the team.

## Not done here

The model and site still use flu only. Step 3 moves COVID-19 and RSV out of the
"everything else" share, and step 4 combines the three viruses.
