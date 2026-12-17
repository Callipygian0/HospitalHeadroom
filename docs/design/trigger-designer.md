# Trigger Designer (M3): design note

*2026-12-17. All four decisions accepted by Maria on 2026-12-17.*

## What it is (plan v0.3, §3–4, §6)

A planner writes a rule such as *"start Plan B when occupancy is at least 85%
and the chance of passing 90% within 2 weeks is over 40%, for 2 weeks in a
row"*, and sees how it would have performed in past seasons for any state: lead
time, false alarms, missed surges, weeks in effect. Plans live in the browser
and are shared by link (no accounts, no server). The live countdown (M4)
comes later.

## Signals: what can honestly be backtested now

| Signal | History we hold | Backtestable from | v1? |
|---|---|---|---|
| Occupancy now (CDC NHSN, all beds) | Aug 2020 → | 2022 | Yes |
| Admissions growth, week on week (flu / COVID-19 / RSV / all three) | Aug 2020 → | 2022 | Yes |
| Headroom's chance of passing X% within 1–3 weeks | FluSight archive Oct 2023 → | 2023-24 season | Yes |
| CDC Rt trend (growing / declining) | Our copy starts Sep 2026 | not yet | Shown, marked "live only, can't backtest yet" |
| CDC admission level (Very Low – Very High) | not ingested | – | v1.1 |
| FluSight rate-trend probabilities ("likely increase") | in the hub files, not ingested | 2023-24 | v1.1 |

All backtests skip the voluntary-reporting gap (May–Nov 2024).

## Decisions needed

1. **What counts as a surge** (what plans are scored against).
2. **Rule shape**: how conditions combine, minimum duration, stand-down.
3. **How honest the replay is**: pseudo-real-time now, or wait for true data vintages.
4. **Where it runs**: precomputed signals, rules evaluated in the browser.

### 1. What counts as a surge — **Accepted** (Maria, 2026-12-17): surge line, default 90%
The user sets a **surge line** (default: occupancy 90%). A *surge* is a run of
weeks at or above it. For each plan:
- **Lead time**: weeks from the plan firing to the first week of the surge.
- **Missed surge**: a surge with no firing in the 4 weeks before it starts.
- **False alarm**: a firing with no surge starting within 4 weeks.
- **Weeks in effect**: weeks between firing and stand-down, out of the season.

**Amended** (Maria, 2026-12-17), after building it: statewide occupancy almost
never reaches 90% (7 surges since Oct 2022, in 2 states; the median state's
highest week was 82%). Default is now each state's own busiest 10% of weeks
since October 2022, with a fixed level as an option. Runs separated by a dip of
1–2 weeks count as one surge; a plan on for more than 8 weeks before a surge
counts as "already on", not as warning time; stand-down is set in points below
the surge line.

Alternative: score against each season's peak. Rejected: every season has a
peak, even a mild one, so plans would be rewarded for firing in calm years.

### 2. Rule shape — **Accepted** (Maria, 2026-12-17)
- Up to 4 conditions, joined by **all of** (AND) or **any of** (OR). No nesting in v1.
- **Minimum duration**: "true for N weeks in a row" (1–3).
- **Stand-down**: its own rule (default: occupancy below the surge line minus
  5 points for 2 weeks in a row). The plan's notion of "Plan A / B / C" is
  just several plans side by side.

### 3. Honesty of the replay — **Accepted** (Maria, 2026-12-17): ship pseudo-real-time, labelled; switch to Delphi vintages when the key arrives
Each week is replayed with the data that *would* have been available then
(hospital data 14 days behind, forecasts as published), as the calibration
backtest already does. But it uses today's settled values, not the first,
often revised, figures. True vintages need the Delphi API (free key, Maria's
to request). Ship now with a clear label; switch to vintages when the key
arrives and say so in the decision log.

### 4. Where it runs — **Accepted** (Maria, 2026-12-17)
The pipeline precomputes each state's weekly signal series, as known at the
time, into `data/signals/<state>.json` (about 100 KB per state). The browser
evaluates rules and scores them instantly, so users can change thresholds and
see results immediately. Plans are encoded in the URL and kept in the browser.

## Not in v1
Nested logic, hospital- or county-level rules, anything about community
measures (closures, mandates). Triggers are framed around hospital operations
only (plan §8).
