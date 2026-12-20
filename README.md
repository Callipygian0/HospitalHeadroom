# HospitalHeadroom

Hospital bed pressure monitoring.

*Will US hospitals run out of room, and will your plan kick in in time?*

An open tool that turns CDC's official forecasts into beds-occupied projections, threshold probabilities and testable trigger decisions.

> **Experimental. Not official guidance. Not for clinical or operational use without local judgement.**

- **Outlook** (live, flu only) — per state, the chance beds pass a user-chosen threshold within 1–3 weeks. COVID-19 and RSV are next.
- **Trigger Designer** (live, experimental) — write surge-plan rules on CDC signals and Headroom's outlook, and replay them over past seasons with the data a planner would have had then (later-corrected figures for now; first-reported vintages planned).
- **Countdown** (planned) — live probability each plan fires in the next 1–3 weeks.

Live at [hospitalheadroom.org](https://hospitalheadroom.org); see the [Methods](https://hospitalheadroom.org/methods.html) page.

Headroom makes no admissions forecasts of its own: it builds on CDC's official FluSight, CovidHub and RSV ensembles.

Built only from free, public US data. No accounts, no server, no money.

## Layout

```
pipeline/   Python pipeline: fetch → snapshot → stage → validate → model → publish
site/       Static front end (GitHub Pages)
data/       LATEST.json manifest only; raw snapshots live in GitHub Releases
docs/       Methods, decision log, ADRs (docs/adr/), data findings (docs/findings/)
```

## Running the pipeline

Requires [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run pytest -q              # tests, offline
uv run surge check            # has any source changed since the last snapshot?
uv run surge run --force      # snapshot -> stage -> validate -> publish (data/marts/)
uv run surge publish --as-of 2025-01-15 --out /tmp/then   # the site as it would have looked then
uv run surge rebuild          # replay every raw snapshot into a fresh store
```

Site tests (Node 20):

```bash
node --test site/tests/*.test.js                 # trigger engine, no browser
npm install --no-save playwright && npx playwright install chromium
node --test site/tests/smoke/smoke.browser.js    # pages in Chromium, on frozen data
node site/tests/smoke/refresh-fixtures.mjs       # re-snapshot that data from the live site
```

In production this runs on a schedule via `.github/workflows/pipeline.yml`.

See [docs/adr/0001-data-orchestration.md](docs/adr/0001-data-orchestration.md) for the data architecture.

## Licence

Code: MIT — see [LICENSE](LICENSE).

Published data (the files under `/data/` and the release assets Headroom produces): [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/); credit "Headroom (HospitalHeadroom.org)". The CDC source data is US public domain. See the [Open data page](https://hospitalheadroom.org/data.html).
