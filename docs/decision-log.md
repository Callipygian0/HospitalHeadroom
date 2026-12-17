# Decision log

Dated record of design and method choices, and what was tried and rejected.
Entries marked **Proposed** were drafted with an AI coding assistant and await
Maria's review; she changes the status to **Accepted** or **Rejected** (with a
reason) when she has decided.

| Date | Decision | Status | Detail |
|---|---|---|---|
| 2026-12-17 | Static site + weekly batch pipeline; no server or database | **Accepted** (Maria, 2026-12-17) | [ADR 0001](adr/0001-data-orchestration.md) |
| 2026-12-17 | Bitemporal, append-only store so backtests see data "as known then" | **Accepted** (Maria, 2026-12-17) | ADR 0001 §1 |
| 2026-12-17 | GitHub Actions polling twice daily; raw snapshots as GitHub Releases | **Accepted** (Maria, 2026-12-17) | ADR 0001 §3 |
| 2026-12-17 | Compute every ratio from counts; don't use NHSN's percentage columns (mixed 0–1 / 0–100 scales) | **Accepted** (Maria, 2026-12-17) | [Findings](findings/2026-12-17-phase0-data.md) |
| 2026-12-17 | Weekly gate: our occupancy must match CDC's published figure within 0.5 pt | **Accepted** (Maria, 2026-12-17) | `validate.py`; passes for all states on first live run |
| 2026-12-17 | Use beds from a week 2 weeks old as capacity: the newest week is under-reported by ~8–15% | **Accepted, amended** (Maria, 2026-12-17): stays the default; see next entry | Findings, coverage table |
| 2026-12-17 | Opt-in "Experimental: latest data" switch: newest week's capacity scaled up for hospitals not yet reporting, with a clear accuracy warning. Each estimate is saved and later compared with the matured figure; the error record is published beside the switch | **Accepted** (Maria's proposal, 2026-12-17); built 2026-12-17 (`nowcast.py`, `outlook_experimental.json`, site toggle) | Uses the versioned store (entry 2) to score itself |
| 2026-12-17 | Stage the preliminary NHSN release as a separate source (one week fresher) | **Accepted** (Maria, 2026-12-17): used only by the experimental switch until its track record earns default use | Findings |
| 2026-12-17 | Forecasts treated as known from their Saturday reference date (conservative by a few days) | **Accepted** (Maria, 2026-12-17) | `forecasts.py` docstring |
| 2026-12-17 | M1 non-flu baseline: centred on today, with its own uncertainty (sd 2–3 pt over 1–3 weeks) | **Accepted** (Maria, 2026-12-17) for M1. Known gaps: no seasonality (holiday dip / January rebound) — first thing the calibration backtest tests; COVID-19/RSV sit inside non-flu until their ensembles are added | `model.py`. **Rejected alternative:** holding it fixed made almost every state read "1%" and badly understated risk near thresholds (WA at 89% read 32% for >90%) |
| 2026-12-17 | "Within N weeks" reported as bounds: max of weekly P (headline) to min(1, sum) | **Accepted** (Maria, 2026-12-17); map colour uses the low end | Ensemble publishes quantiles only, no trajectories; these bounds need no assumption |
| 2026-12-17 | Outputs labelled `calibrated: false` until backtest calibration exists | **Accepted** (Maria, 2026-12-17). Label is removed only after a 2023–26 as-of backtest, published calibration results, and Maria's sign-off recorded here | `outlook.json` |
| 2026-12-17 | Bug fix to entry 10: "within N weeks" is counted from the forecast's current week (its reference date), not from the last week of hospital data. The data can lag the forecast by 2+ weeks, which left the 1-week window empty for every state on the live site | Fix; for Maria to confirm | `model.StateOutlook.window_end`; site `within()` |
| 2026-12-17 | First calibration backtest (pseudo-real-time, 90 rounds 2023–26): keep the "Not yet calibrated" label. Week-by-week chances roughly right; only +1.8% skill over a naive baseline; headline understates risk above ~40%; 80% band covers 64% in Dec and Jan (seasonality, as feared in entry 9); 90% threshold passed in only 10 state-weeks | Proposed, for Maria | [Report](backtest/2026-12-17-calibration.md) |
| 2026-12-17 | Seasonal holiday calendar for the non-flu baseline (follow-up to entry 9): skill vs naive +1.8% → +11.4%, median error 0.22 → 0.15 pt; Dec/Jan band coverage still only 65–68%, so the "Not yet calibrated" label stays | **Accepted** (Maria, 2026-12-17) | [Report](backtest/2026-12-17-seasonal.md) |
| 2026-12-17 | Wider ranges around Thanksgiving and Christmas: add the between-year spread of the holiday move to forecasts touching those weeks. 80% range coverage 78.7% → 80.8% overall, Dec 65% → 71%, Jan 68% → 74%, skill unchanged. Tried and rejected: a calendar that includes the winter COVID-19/RSV rise. Label stays | **Accepted** (Maria, 2026-12-17) | [Report](backtest/2026-12-17-holiday-bands.md) |
| 2026-12-17 | Headline window chance: tested a blend of the bounds and logistic recalibration on held-out seasons; gains ~2% and season-dependent (worse in the calm 2026-27 start), so no model change. Wording only: show "At least X%" (outcomes were at or above the lower end in every backtest bin), upper end as "could be as high as Y%". Revisit after 2026-27 | **Accepted** (Maria, 2026-12-17) | [Report](backtest/2026-12-17-headline.md) |
