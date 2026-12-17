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

from . import config, publish, snapshot, stage, store, validate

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
    folder = snapshot.take(force=args.force)
    if folder is None:
        _gh_output(changed="false")
        return 0
    return _stage_validate_publish(folder, today=datetime.now(UTC).date())


def cmd_stage(args) -> int:
    return _stage_validate_publish(Path(args.folder), today=args.today or datetime.now(UTC).date())


def _stage_validate_publish(folder: Path, today: date) -> int:
    manifest = json.loads((folder / "manifest.json").read_text())
    con = store.connect()
    added = sum(stage.apply_snapshot(con, folder).values())
    result = validate.summarise(validate.run(con, added, today))
    for g in result["gates"]:
        log.info("gate %-20s %-4s %s", g["name"], g["status"], g["detail"])

    _gh_output(changed="true", snapshot_id=manifest["snapshot_id"], gate_status=result["status"])
    if result["status"] == "fail":
        # Raw snapshot is kept (it is evidence); the store and site are not updated.
        (folder / "gates.json").write_text(json.dumps(result, indent=2) + "\n")
        log.error("quality gate failed; store and site left unchanged")
        return 2

    store.save(con)
    publish.build(con, meta={"snapshot_id": manifest["snapshot_id"], "gate_status": result["status"]})
    _write_latest(manifest, result)
    return 0


def _write_latest(manifest: dict, gates: dict) -> None:
    latest = {
        "snapshot_id": manifest["snapshot_id"],
        "published_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "sources": {
            name: {k: e.get(k) for k in ("sha256", "bytes", "source_updated_at", "fetched_at", "error")}
            for name, e in manifest["files"].items()
        },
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
    out = publish.build(con, out=Path(args.out) if args.out else None, as_of=args.as_of)
    log.info("marts written to %s", out)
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

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
