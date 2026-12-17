# Non-respiratory baseline (M2 step 3)

*2026-12-17. Drafted with an AI coding assistant; for Maria's review.*

In M1, "everything else" (the baseline) is every occupied bed except flu, so COVID-19
and RSV patients sit inside it. M2 takes them out:

    baseline = (occupied − flu − COVID-19 − RSV) / beds

Their beds will then come from their own CDC forecasts (step 4).
`model.outlook(viruses=("flu", "covid", "rsv"))` switches this on. The default is
still M1, and its output is unchanged (checked live: identical to the last decimal).

## How big are COVID-19 and RSV? (national peak share of beds)

| Season | COVID-19 | RSV | Flu |
|---|---|---|---|
| 2022-23 | 6.0% | n/a* | 2.3% |
| 2023-24 | 4.4% | n/a* | 2.1% |
| 2024-25 | 2.5% | 1.1% | 4.9% |
| 2025-26 | 1.2% | 0.8% | 3.7% |
| 2026-27 so far | 1.0% | 0.2% | 2.4% |

\* NHSN RSV census starts in late 2024. Earlier weeks count RSV as zero, so it
stays in the baseline there.

**Now (week of 2026-12-05, national):** flu 2.4%, COVID-19 1.0%, RSV 0.2% of beds.
The baseline falls from 74.8% to 73.6%.

## Does the baseline get steadier? Barely.

Residual wobble after the holiday calendar (pooled state-weeks, 2023 on):

| Start month | Baseline | 1-week drift (pt) | 1-week sd (pt) | 3-week drift (pt) | 3-week sd (pt) |
|---|---|---|---|---|---|
| Nov–Jan | M1 (non-flu) | +0.12 | 3.00 | +0.18 | 3.53 |
| | M2 (non-resp) | +0.09 | 2.98 | +0.09 | 3.59 |
| Feb–Apr | M1 | −0.16 | 2.22 | −0.45 | 2.75 |
| | M2 | −0.03 | 2.23 | −0.06 | 2.75 |
| May–Oct | M1 | −0.03 | 2.52 | +0.03 | 3.03 |
| | M2 | −0.03 | 2.54 | −0.00 | 3.05 |

The median state's live baseline sd is also the same to two decimals: 2.9, 3.6 and
2.8 pt for weeks 1–3, under either baseline.

**Reading:** the week-to-week wobble is almost all non-respiratory (reporting noise,
elective care, holidays). COVID-19 and RSV were adding a **drift**, not noise: their
spring decline pulled the M1 baseline down by about 0.4 pt over 3 weeks, which a
"centred on today" baseline can't see. M2 removes that drift.

## So why do M2 at all?

1. **Big COVID-19 years.** At 4–6% of beds (2022–24), a COVID-19 wave is larger than
   most flu seasons. Carried inside the baseline, a wave like that would only show up
   as unexplained wobble. With its own forecast it becomes a projected rise.
2. **Honest attribution:** the site can say what is filling the beds.
3. **Uncertainty moves to where it belongs:** into the COVID-19 and RSV forecasts,
   which know when a wave is coming; the baseline's history doesn't.

**Expectation for the step 5 backtest:** in calm years like this one, M2 should score
about the same as M1. It should help in the 2024-25 COVID-19 and RSV seasons and in
spring. If it doesn't help there, we should say so.
