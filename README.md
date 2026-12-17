# Surge Countdown

An open tool that turns US hospital-pressure forecasts into pre-agreed, testable decisions.

> **Experimental. Not official guidance. Not for clinical or operational use without local judgement.**

- **Pressure Outlook** — state map of respiratory bed pressure (COVID-19, flu, RSV) with a 3-week occupancy projection.
- **Trigger Designer** — write surge-plan rules and backtest them on data *as it was known at the time*.
- **Countdown** — live probability each plan fires in the next 1–3 weeks.

Built only from free, public US data. No accounts, no server, no money.

## Layout

```
pipeline/   Python pipeline: fetch → snapshot → stage → validate → model → publish
site/       Static front end (GitHub Pages)
data/       LATEST.json manifest only; raw snapshots live in GitHub Releases
docs/       Methods page and architecture decision records (docs/adr/)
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

In production this runs on a schedule via `.github/workflows/pipeline.yml`.

See [docs/adr/0001-data-orchestration.md](docs/adr/0001-data-orchestration.md) for the data architecture.

## Licence

MIT — see [LICENSE](LICENSE).
