"""Command line: `surge run` is what the scheduled job calls.

Exit codes: 0 = published or nothing to do, 2 = quality gate failed (site not updated).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import UTC, date, datetime
from pathlib import Path

from . import (
    alerts,
    backtest,
    feeds,
    config,
    forecasts,
    hsa_geo,
    ledger,
    publish,
    scorecard,
    signals,
    snapshot,
    stage,
    store,
    validate,
)

log = logging.getLogger("surge")


def _gh_output(**kv: str) -> None:
    """Expose values to later GitHub Actions steps (no-op locally)."""
    if path := os.environ.get("GITHUB_OUTPUT"):
        with open(path, "a") as f:
            for k, v in kv.items():
                f.write(f"{k}={v}\n")


def cmd_check(args) -> int:
    with snapshot.client() as http:
        status = snapshot.check(http, snapshot.read_latest())
    print(json.dumps(status, indent=2))
    return 0


def cmd_run(args) -> int:
    today = datetime.now(UTC).date()
    folder = snapshot.take(force=args.force)
    con = store.connect()
    forecasts.load_into(con)
    new_rounds = forecasts.update(con, today)
    if folder is None and new_rounds == 0:
        _gh_output(changed="false")
        return 0
    return _stage_validate_publish(con, folder, today, new_rounds)


def cmd_stage(args) -> int:
    con = store.connect()
    forecasts.load_into(con)
    return _stage_validate_publish(con, Path(args.folder), args.today or datetime.now(UTC).date(), 0)


def _stage_validate_publish(con, folder: Path | None, today: date, new_rounds: int) -> int:
    """Stage a new NHSN snapshot (if any), gate, then publish. Forecast-only
    updates re-run the gates on the existing store and republish."""
    if folder is not None:
        manifest = json.loads((folder / "manifest.json").read_text())
        added = stage.apply_snapshot(con, folder).get("nhsn", 0)
    else:
        manifest = None
        added = 0
    run_id = manifest["snapshot_id"] if manifest else snapshot.new_snapshot_id()
    result = validate.summarise(validate.run(con, added, today))
    for g in result["gates"]:
        log.info("gate %-22s %-4s %s", g["name"], g["status"], g["detail"])
    log.info("new forecast rounds: %d", new_rounds)

    _gh_output(changed="true", snapshot_id=run_id, gate_status=result["status"])
    if result["status"] == "fail":
        # Raw snapshot is kept (it is evidence); the store and site are not updated.
        if folder is not None:
            (folder / "gates.json").write_text(json.dumps(result, indent=2) + "\n")
        log.error("quality gate failed; store and site left unchanged")
        return 2

    store.save(con)
    forecasts.save(con)
    publish.build(con, meta={"snapshot_id": run_id, "gate_status": result["status"]})
    # Freeze what we just published, so it can be marked once the outcome is known.
    led = ledger.connect()
    log.info("ledger: %s rows added", ledger.record(led, config.MARTS, run_id, store_con=con))
    ledger.save(led)
    # What changed: the last outlook published from different inputs, for the site to compare against.
    log.info("previous outlook for comparison: %s", "written" if ledger.write_previous(led, config.MARTS) else "none yet")
    # Atom feeds per state and for notable moves, from the same ledger.
    log.info("feeds: %d written", feeds.write(led, config.MARTS))
    # Mark matured forecasts against what happened (the live track record).
    (config.MARTS / "track_record.json").write_text(json.dumps(scorecard.mark(con, led), separators=(",", ":")))
    # Trigger Designer: each state's signals as known at the time, for replaying rules in the browser.
    signals.build(con, config.MARTS / "signals", today)
    _write_latest(run_id, manifest, result, con)
    return 0


def _write_latest(run_id: str, manifest: dict | None, gates: dict, con) -> None:
    prev = snapshot.read_latest()
    sources = prev.get("sources", {})
    if manifest:
        sources = {
            name: {k: e.get(k) for k in ("sha256", "bytes", "source_updated_at", "fetched_at", "error")}
            for name, e in manifest["files"].items()
        }
    rounds = dict(con.execute("SELECT source, max(reference_date) FROM fc GROUP BY source").fetchall())
    latest = {
        "snapshot_id": run_id,
        "published_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "sources": sources,
        "forecast_rounds": {h.source: (rounds[h.source].isoformat() if rounds.get(h.source) else None)
                            for h in forecasts.HUBS},
        "gates": gates,
    }
    config.LATEST.write_text(json.dumps(latest, indent=2) + "\n")


def cmd_rebuild(args) -> int:
    con = stage.rebuild()
    store.save(con)
    n = con.execute("SELECT count(*) FROM obs").fetchone()[0]
    log.info("rebuilt store from raw snapshots: %d rows", n)
    return 0


def cmd_publish(args) -> int:
    con = store.connect()
    forecasts.load_into(con)
    out = publish.build(con, out=Path(args.out) if args.out else None, as_of=args.as_of)
    log.info("marts written to %s", out)
    return 0


def cmd_backtest(args) -> int:
    con = store.connect()
    forecasts.load_into(con)
    summary = backtest.summarise(backtest.run(con))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(summary, indent=1, default=str) + "\n")
    w = summary["weekly"]["all"]
    log.info("backtest: %d rounds, Brier %.4f vs baseline %.4f -> %s",
             summary["rounds_scored"], w["brier"], w["brier_baseline"], out)
    return 0


def cmd_hsa_geo(args) -> int:
    from .sources import client
    with client() as c:
        meta = hsa_geo.build(hsa_geo.fetch_assignment(c), hsa_geo.fetch_atlas(c))
    log.info("map files for %d states written to %s", len(meta["states"]), hsa_geo.SITE_DIR)
    return 0


def cmd_alerts(args) -> int:
    """Alert the owner about new crossings. Never fails the job: a missed alert is not worth a red run."""
    found = alerts.collect(Path(args.marts), hsa_geo.SITE_DIR)
    n = len(alerts.keys(found))
    if args.dry_run or not os.environ.get("ALERTS_TOKEN"):
        if not args.dry_run:
            log.info("alerts: no ALERTS_TOKEN set, printing instead of sending")
        print(f"{alerts.title(found)}\n\n{alerts.body(found)}" if n else "No alerts.")
        return 0
    try:
        url = alerts.send(found, os.environ["ALERTS_TOKEN"], os.environ.get("ALERTS_REPO", alerts.REPO))
        log.info("alerts: %s", "sent" if url else f"nothing new ({n} already sent)")
    except Exception as e:  # noqa: BLE001 - report and carry on
        log.warning("alerts: could not send (%s)", e)
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="surge")
    sub = p.add_subparsers(required=True)

    sub.add_parser("check", help="report whether sources changed").set_defaults(fn=cmd_check)

    r = sub.add_parser("run", help="snapshot -> stage -> validate -> publish")
    r.add_argument("--force", action="store_true", help="snapshot even if sources look unchanged")
    r.set_defaults(fn=cmd_run)

    s = sub.add_parser("stage", help="stage an existing raw snapshot folder, validate and publish")
    s.add_argument("folder")
    s.add_argument("--today", type=date.fromisoformat, help="override 'today' for the recency gate")
    s.set_defaults(fn=cmd_stage)

    sub.add_parser("rebuild", help="replay all raw snapshots into a fresh store").set_defaults(fn=cmd_rebuild)

    pub = sub.add_parser("publish", help="rebuild marts, optionally as of a past date")
    pub.add_argument("--as-of", type=date.fromisoformat)
    pub.add_argument("--out")
    pub.set_defaults(fn=cmd_publish)

    bt = sub.add_parser("backtest", help="calibration backtest over all archived forecast rounds")
    bt.add_argument("--out", default=str(config.DATA / "backtest" / "calibration.json"))
    bt.set_defaults(fn=cmd_backtest)

    sub.add_parser("hsa-geo", help="rebuild the per-state area map files in site/hsa/").set_defaults(fn=cmd_hsa_geo)

    al = sub.add_parser("alerts", help="send the owner new alerts (needs ALERTS_TOKEN), or print them")
    al.add_argument("--marts", default=str(config.MARTS))
    al.add_argument("--dry-run", action="store_true", help="print, don't send")
    al.set_defaults(fn=cmd_alerts)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
