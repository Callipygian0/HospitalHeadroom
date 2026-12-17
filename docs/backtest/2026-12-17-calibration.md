# Calibration backtest of the M1 flu outlook, 2026-12-17

Decision log entry 11 keeps the "Not yet calibrated" label until a backtest
is done, the results are published and Maria signs off. This is the first
backtest. **Recommendation: keep the label for now** (reasons at the end).

Full numbers: [`2026-12-17-calibration.json`](2026-12-17-calibration.json).
Code: `pipeline/surge/backtest.py`; rerun with `uv run surge backtest`.

## What was tested

- **90 forecast rounds**, 14 Oct 2023 to 21 Nov 2026, for 50 states + DC.
  - Every archived CDC FluSight ensemble round, used exactly as published.
  - Skipped: 2 rounds whose inputs fell in the 2024 voluntary-reporting gap, and 3 recent rounds whose outcomes aren't known yet.
- **Truth:** final NHSN occupancy (occupied ÷ staffed beds) in each target week.
- **Pseudo-real-time, not fully as-of.** The forecasts are genuinely real-time. The hospital data are *today's* final values, cut off two weeks before each round's reference date, the lag seen live. Revisions to the newest weeks are not replayed: our versioned store only began in December 2026. The default model avoids the freshest weeks for capacity, so this should matter little, but it is a real difference.
- **Thresholds 75, 80, 85, 90 and 95%,** each scored separately.
- **Naive baseline:** today's occupancy plus the state's own usual week-to-week wobble, ignoring CDC's flu forecast entirely. If M1 can't beat this, the flu forecast isn't adding much.
- **Target weeks inside the voluntary-reporting gap are excluded.** In May 2024 West Virginia showed "100% full" from 5 of its 58 hospitals.

## Findings

### 1. Week-by-week probabilities are roughly right, slightly overconfident in the middle

| Said | n | Happened |
|---|---:|---:|
| 1–5% | 72,718 | 0.6% |
| 5–10% | 3,096 | 6.5% |
| 10–20% | 3,096 | 11% |
| 20–40% | 3,914 | 24% (said 29%) |
| 40–60% | 2,679 | 49% |
| 60–80% | 2,800 | 79% (said 70%) |
| 80–95% | 3,114 | 88% |
| 95–99% | 5,228 | 98% |

Low and middling chances run a little high and 60–80% runs low, but nothing is wildly off.

### 2. It barely beats the naive baseline

- **Overall:** Brier score 0.0331 against 0.0337 for the baseline, a **skill of +1.8%**.
- **By horizon:** skill grows from −3% for this week to **+6% at three weeks ahead**.
- **By season:** 2023–24 +3.8%, 2024–25 +2.0%, 2025–26 +0.6%.

Why: flu is a small slice of beds (about 2–5% even in a bad week), so occupancy is mostly everything else. The flu forecast matters more the further ahead you look. **Honest summary: today, the map is mostly a careful read of "how full now, and how much does this state usually wobble", with a modest flu adjustment.** Adding COVID-19 and RSV forecasts, and modelling the non-flu calendar (finding 4), are the obvious ways to earn more skill.

### 3. The headline "within 2 weeks" (low end of the range) is right up to 40%, then too low

| Headline said | n | Happened |
|---|---:|---:|
| 1–5% | 16,756 | 0.8% |
| 10–20% | 756 | 14% |
| 20–40% | 942 | 30% |
| **40–60%** | 630 | **64%** |
| **60–80%** | 629 | **88%** |
| **80–95%** | 680 | **97%** |

The upper end of the range is far too high: when it said 80–95%, it happened 52% of the time. So the truth sits near the low end, but once the risk is real, the low end understates it. **When the map shows 50%, read it as about 65%.** This is fixable with a recalibration step (see below).

### 4. The 80% band is right on average, and wrong in December and January

- **Overall,** 80.9% of outcomes fell inside the 80% band. Textbook.
- **By month:**

| Month | Inside band | Below | Above |
|---|---:|---:|---:|
| October | 94% | 3% | 3% |
| November | 84% | 13% | 3% |
| **December** | **64%** | **21%** | **15%** |
| **January** | **64%** | 6% | **31%** |
| February | 83% | 3% | 15% |
| March–May | 88–91% | | |

This is the seasonality gap predicted in decision log entry 9. **The holiday dip, then the January rebound,** as postponed care returns. In January, occupancy came in *above* the band nearly a third of the time. **The live map is entering exactly that window now.** For the next 4–6 weeks, its "chance" figures likely understate risk.

### 5. The 90% threshold almost never happened

- In three seasons, state-wide occupancy passed **90% in only 10 state-weeks** (Rhode Island and Minnesota, 2023–24), and **95% never**.
- The evidence above comes almost entirely from the 75–85% thresholds.
- The site's default slider setting (90%) can't be calibrated from history. It also explains why the default map is nearly all "<1%".

## Recommendation

**Keep "Not yet calibrated".** The method holds up on average, but:

1. it understates risk in December–January, which is right now;
2. the headline understates risk once it passes about 40%;
3. the 90% default can't be verified.

**Proposed next steps, in order:**

1. **Seasonal baseline:** let the non-flu share follow its usual calendar (holiday dip, January rebound), learned from past seasons. Target: December and January band coverage near 80%.
2. **Recalibrate the headline:** map raw chances to observed rates (isotonic regression fitted on past seasons, checked on a held-out season), and show the recalibrated figure.
3. **Default threshold:** consider 85% as the default, the highest level with enough history to check.
4. **Rerun this backtest** after each change, and when vintage (as-of) data are available.
