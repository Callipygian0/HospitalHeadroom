# ADR 0001 — Data orchestration

- **Status:** Accepted (17 December 2026). Python; raw snapshots in GitHub Releases.
- **Decides:** how data gets from public sources to the static site, and how "as it was known at the time" is stored.

## Context

- Data is tiny: ~53 jurisdictions × ~350 weeks (2020→) × a few dozen metrics. Fits in RAM on a phone.
- Cadence is weekly, but sources publish on *different* days (NHSN mid/late week; hub ensembles mid-week; Delphi re-issues whenever revisions land). Release days have shifted before.
- The hard part is **time, not volume**: honest backtests need every value *as it was known on date t*, and US federal datasets have a habit of vanishing.
- No server, no database, no budget, one part-time maintainer.

## Decision

### 1. Bitemporal, append-only store

Every fact is one row:

```
source | metric | geo | target_week | issue_date | value | (quantile) | snapshot_id
```

- `target_week` = the epiweek the number is *about*; `issue_date` = when it became *known*.
- "Data as of t" = for each key, the row with the latest `issue_date <= t`. One DuckDB window query; the backtester and the live site use the same function, so there is no "backtest-only" code path to drift.
- Vintage sources, in order of preference:
  1. **Our own weekly snapshots** (authoritative from launch onward).
  2. **Delphi Epidata** versions (`as_of` / `issues`) for NHSN (Nov 2024→) and HHS hospital data (2020–24).
  3. **Hubverse archives** — forecasts are inherently vintaged by `reference_date`.
  4. Where no vintage exists, use the finalised value and **flag it** (`vintage_quality = 'revised'`) rather than pretend.

### 2. Three layers, all Parquet

| Layer | What | Mutability | Lives in |
|---|---|---|---|
| `raw/` | Byte-for-byte source downloads + `manifest.json` (URL, sha256, fetched_at, HTTP metadata) | Immutable, dated | GitHub Release per run (`data-YYYY-MM-DD`) |
| `staged/` | Long bitemporal table above, one canonical metric dictionary (HHS + NHSN field names mapped to one vocabulary) | Rebuilt from `raw/` deterministically | Release asset + local cache |
| `marts/` | Site-ready files: `current.json`, `state/{XX}.parquet` (history + forecast band), `vintage_window.parquet` for the in-browser backtester | Rebuilt each run | GitHub Pages |

`vintage_window`: for each (state, as_of week) only the last ~8 weeks *as known then* plus that week's forecast quantiles. ~50 × 250 × 8 × handful of metrics ≈ a few hundred k rows ≈ a few MB — small enough for the browser, so backtests need no server.

### 3. Orchestration: GitHub Actions + a plain Python DAG

- **Poll daily, build on change.** A cron job checks each source's freshness cheaply (Socrata `rowsUpdatedAt`, hub repo HEAD SHA, Delphi latest issue). Nothing changed → exit in seconds. Something changed → fetch → snapshot → stage → validate → model → publish.
- **No orchestration framework.** Stages are Python functions in `pipeline/surge/` with explicit inputs/outputs, run by one CLI (`surge run [--stage ...] [--as-of ...]`). At ~6 stages, Airflow/Dagster/Prefect would be more moving parts than pipeline.
- **Quality gates block publish.** Schema checks, row counts per state, max week-on-week jumps, coverage-gap flags. A failed gate keeps last week's site live and opens a GitHub issue — the site never shows half-updated data.
- **Keep-alive:** each successful run commits `data/LATEST.json` (snapshot id, hashes, gate results). This (a) gives a dated, human-readable audit trail in git history and (b) stops GitHub disabling the cron after 60 days of repo inactivity.

### 4. Tooling

- Python 3.12+, `uv` for env, **DuckDB** for joins/as-of queries, **polars** where dataframe code is clearer, `epidatpy` (Delphi client), `pyarrow`.
- Front end reads Parquet with DuckDB-WASM or pre-baked JSON (decide in Phase 1).

## Options considered

| Option | Verdict |
|---|---|
| Dagster / Prefect / Airflow | Rejected for now: needs a server for its main benefit (UI, sensors). Revisit only if sources exceed ~15. |
| dbt-duckdb for the staging layer | Tempting (SQL tests, lineage docs modellers like). Deferred: half the logic (LoS, quantile→occupancy) is not SQL-shaped. Easy to add later for `staged/` only. |
| Raw snapshots committed to git | Rejected: full NHSN file weekly ≈ hundreds of MB/year of churn in repo history. |
| Separate `surge-countdown-data` git repo | Viable alternative to Releases if we want diffable CSVs. |
| Cloudflare R2 (10 GB free) | Viable; adds an account + secret. Use as a *mirror* of Releases, not primary. |
| R + `targets` | Excellent DAG/caching story. Choose this instead if the maintainer is R-first. |

## Consequences

- + Zero infra, zero cost, reproducible: any past site state can be rebuilt from Release assets.
- + The as-of query is the backbone of both the backtest and the live view.
- − GitHub is a single point of failure → mirror Releases to R2 or Zenodo quarterly.
- − Pre-launch vintages depend on Delphi's archive; gaps must be labelled, not papered over.

## Open questions

1. ~~Python or R?~~ Python.
2. ~~Raw snapshots: Releases vs data repo?~~ Releases.
3. Does Delphi's HHS archive give usable vintages for 2022–24 occupancy, or only admissions? (Phase 0 spike.)
4. Front end: DuckDB-WASM vs pre-baked JSON?

## Implementation notes (added while building Phase 1)

- **NHSN's dataset already carries the HHS-era history** (real API pages contain 2021 weeks), under the same field names. The separate HHS time series may only be needed for 2020 or for cross-checks.
- **Counts only; ratios computed by us.** NHSN's precomputed percentage columns are not unit-consistent (the same column appears as `0.93` and `92.93`). The one exception, the share of hospitals reporting, is normalised explicitly (`metrics.py`).
- **Delta-encoded store.** A row is appended only when a key's value changes; a value that disappears from the feed is recorded as a tombstone (`value = NULL`). Replaying all raw snapshots reproduces the store exactly (tested).
- **Issue date** = the source's own `rowsUpdatedAt` where it reports one, else fetch time.
- **Gate failure** keeps the raw snapshot as a *pre-release* ("quarantined"): kept as evidence, never used as the restore point for the store.
- **Polls twice daily**; a no-change run costs one metadata request per source.
- Forecast hubs and Delphi are not snapshotted weekly: both are already versioned archives.
- **Forecast hubs moved into Phase 1** (plan v0.2/v0.3). Rounds are fetched from the hub repo by reference date and stored in `forecasts.parquet`, versioned by reference date. Raw files are kept and hashed; the hub's git history is the backup archive. A model dropdown (v0.3) means keying forecasts by (hub, model), which `Hub` already does.
- **Runs trigger on either source:** a new NHSN snapshot, or a new forecast round (usually Wednesday).
