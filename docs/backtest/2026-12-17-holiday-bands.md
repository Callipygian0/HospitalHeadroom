# Wider ranges around the holidays: backtest, 17 Dec 2026

This follows the [seasonal baseline](2026-12-17-seasonal.md) backtest, which left the 80% range covering only 65% of outcomes in December and 68% in January. Same setup: 90 rounds from 2023 to 2026, 19,329 scored state-weeks.

## Where the misses came from

The diagnostic below splits the December and January misses:

- **The forecast's middle ran low.** Outcomes landed about 1 point above the median, most of all for forecasts made at Thanksgiving for Christmas week (+1.5 points).
- **The range was too narrow.** Errors were about 1.5 times wider than the range assumed, against about 1.1 times in other months.
- **By season:**
  - 2024-25 was the worst, with 51% coverage. That was the record flu season, and the FluSight flu forecasts themselves missed. No baseline fix can cover that.
  - 2023-24 has no calendar at all: it has only one usable earlier season, and the calendar needs two.

## Tried and not adopted

The calendar was switched to learn from the non-flu share, so that it includes the usual winter COVID-19 and RSV rise, not only holiday effects. The results:

| | |
|---|---|
| December median error | improved, +0.8 → +0.4 points |
| February | got worse, 81% → 75% coverage |
| Overall median error | got worse, 0.15 → 0.25 points |
| Skill | fell, 11.4% → 10.3% |

This is kept as a setting (`CALENDAR_SERIES`) and left off.

## Adopted

Holidays differ in size from year to year. When a forecast starts or ends in a Thanksgiving or Christmas window, the baseline uncertainty now adds the between-year spread of that holiday move:

σ = √(σ_residual² + spread²)

Every other week is unchanged. This change was screened against alternatives first:

| | Before | After |
|---|---|---|
| 80% range coverage, all weeks | 78.7% | **80.8%** |
| December | 64.7% | **70.6%** |
| January | 68.4% | **73.9%** |
| February | 80.8% | 83.6% |
| Other months | unchanged | unchanged |
| Skill vs naive baseline | +11.4% | +11.4% |

By season, 2024-25 coverage rose from 76% to 79% and 2025-26 from 73% to 77%. Skill is unchanged at every horizon.

## Why not widen more

Doubling the holiday spread would raise December to 75%, but 2025-26 would then cover 92% of outcomes. That is too wide in a normal year, just to cover a record flu year. The rest of the December and January gap comes from two things this fix cannot touch:

- the flu forecasts in 2024-25;
- 2023-24, which had no calendar history.

The gap should shrink as more seasons accumulate.

**Recommendation:** adopt. Overall coverage is now on target at no cost to accuracy. Keep the "Not yet calibrated" label, because December and January are still at 71–74% and the headline number still understates risk above about 40%. That headline is the next fix.
