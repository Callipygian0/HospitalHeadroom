# A better stay model: start from today's census (follow-up to the M2 backtest)

*2026-12-17. Drafted with an AI coding assistant; for Maria's review.*
Data: `2026-12-17-dynamic-stay.json`. Code: `model.census_dynamics`, `model.project_census`, `outlook(stay_model="dynamic")`.

**Verdict: better in three of four seasons, including the current one, with no
new tuning knobs. Proposal: make it the default for the live (flu-only) model.**

## The problem with the current method

M1 estimates beds in a future week as **average stay × that week's admissions**
(Little's law). That ignores the patients already in hospital, and it assumes a
steady state. In a rising season the census lags admissions, so the average-stay
ratio reads short. The M2 backtest found flu beds projected about 0.25 pt too low
on average, and 0.5 pt too low in 2024-25.

## The new method

Each week's flu census is part of this week's admissions plus whatever is left of
last week's census:

    C_t = α · A_t + ρ · C_{t−1}

- **α** is how much of a week's admissions shows up in that week's average census.
- **ρ** is how much of last week's census is still there.

Both are fitted on each state's last 26 weeks of NHSN data and pulled towards the
national fit for small states (the same shrinkage as before). The projection
**starts from today's observed census** and lets it drain while new forecast
admissions arrive. Flu forecasts start two weeks after the data, so the week
between is filled halfway between today's admissions and the first forecast.
Quantiles are carried level by level across weeks.

Today's national fits: flu α 0.33, ρ 0.64; COVID-19 0.45, 0.49; RSV 0.25, 0.69.

This is the same idea as JHU's ForecastHospBurden (a stay *distribution* rather than
an average), in its simplest form: a geometric drain, fitted rather than assumed.

## Results

**Offline check** (medians only, 2023–26): bias in projected flu beds fell from
−0.26 pt to −0.10 pt. Absolute error improved at 0–1 weeks ahead and was about level
at 2–3 weeks.

**Full backtest, M1, 90 rounds (2023–26):**

| | Average stay (now) | Dynamic |
|---|---|---|
| Brier skill vs naive, weekly | +11.4% | **+12.2%** |
| … 2023-24 | +3.8% | **+5.7%** |
| … 2024-25 | +19.4% | **+21.1%** |
| … 2025-26 | **+13.4%** | +12.3% |
| … 2026-27 so far | −4.8% | **−3.8%** |
| … by horizon 0 / 1 / 2 / 3 | 11.9 / 13.2 / 9.3 / **14.1%** | **13.7 / 14.4 / 9.6** / 13.7% |
| Median error | +0.15 pt | **+0.04 pt** |
| Mean absolute error | 1.95 pt | **1.93 pt** |
| 80% range coverage (Dec / Jan / Feb) | 80.8% (70.6 / 73.9 / 83.6) | 81.4% (70.4 / 74.6 / 84.7) |
| 2-week "at least" headline, Brier | 0.0298 | **0.0288** (−3.7%) |

**From 2024-11 (60 rounds):**

| | M1 | M1 dynamic | M2 | M2 dynamic |
|---|---|---|---|---|
| Brier skill, weekly | +15.1% | **+15.4%** | +13.4% | +15.0% |
| Median error | +0.27 | **+0.12** | +0.46 | +0.26 |
| 2-week headline, Brier | 0.0305 | **0.0295** | 0.0317 | 0.0299 |

## Reading

- **A broad win, not a lucky one:** better in 2023-24, 2024-25 and the current
  season; slightly worse in 2025-26. The bias almost disappears and the headline
  improves 3.7%. Unlike the bias correction, it **helps the calm current season**
  instead of hurting it.
- **It wins most where it should:** in the first weeks, where today's census still
  matters most. At 3 weeks it is about level.
- **M2 gains the most** (+13.4% → +15.0%), nearly closing its gap with M1. It still
  doesn't beat M1, so M2 stays parked.
- **No new knobs:** 26 weeks and the existing shrinkage. Shrinkage strength and a
  52-week window were tried offline and changed little.

## Proposal (for Maria)

1. **Switch the live model to the dynamic stay** (one-line default change). Update
   the Methods page's "From admissions to beds" section and the state panel's
   "Estimated flu stay" row, which would show the fitted model's implied stay instead.
2. **The "Not yet calibrated" label stays.** December coverage is still about 70%.
3. **Re-test in February,** with the bias correction and M2 as planned.
