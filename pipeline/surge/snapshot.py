"""Fetch + snapshot: download each source byte-for-byte into a dated folder.

raw/<snapshot_id>/
    nhsn.csv
    nhsn_prelim.csv
    census_population.csv
    manifest.json   # url, sha256, size, fetched_at, source_updated_at per file
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime
from pathlib import Path

import httpx

from . import config
from .sources import SOURCES, Source, client

log = logging.getLogger(__name__)


def new_snapshot_id(now: datetime | None = None) -> str:
    return (now or datetime.now(UTC)).strftime("%Y%m%dT%H%MZ")


def read_latest() -> dict:
    if config.LATEST.exists():
        return json.loads(config.LATEST.read_text() or "{}")
    return {}


def check(http: httpx.Client, latest: dict) -> dict[str, dict]:
    """Ask every source whether it has changed since the last snapshot.

    Returns {source_name: {"token": ..., "changed": bool}}. Sources with no
    freshness endpoint report changed=None (decided by hash after fetching).
    """
    prev = latest.get("sources", {})
    out: dict[str, dict] = {}
    for src in SOURCES:
        try:
            token = src.freshness(http)
        except httpx.HTTPError as exc:
            log.warning("freshness check failed for %s: %s", src.name, exc)
            token = None
        if token is None:
            changed = None
        else:
            changed = token != prev.get(src.name, {}).get("source_updated_at")
        out[src.name] = {"token": token, "changed": changed}
    return out


def take(force: bool = False, now: datetime | None = None) -> Path | None:
    """Snapshot every source. Returns the snapshot folder, or None if nothing changed."""
    latest = read_latest()
    prev = latest.get("sources", {})
    with client() as http:
        status = check(http, latest)
        required_changed = [
            s["changed"] is not False for name, s in status.items() if SOURCE_BY_NAME[name].required
        ]
        if not force and not any(required_changed):
            log.info("no required source has changed; nothing to do")
            return None

        snap_id = new_snapshot_id(now)
        folder = config.RAW / snap_id
        folder.mkdir(parents=True, exist_ok=True)
        manifest: dict = {"snapshot_id": snap_id, "files": {}}

        for src in SOURCES:
            entry = _fetch_one(http, src, folder, status[src.name]["token"])
            if entry.get("error") and src.required:
                raise RuntimeError(f"required source {src.name} failed: {entry['error']}")
            if not entry.get("error") and entry["sha256"] == prev.get(src.name, {}).get("sha256"):
                entry["unchanged"] = True
            manifest["files"][src.name] = entry

    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    log.info("snapshot %s written", snap_id)
    return folder


SOURCE_BY_NAME = {s.name: s for s in SOURCES}


def _fetch_one(http: httpx.Client, src: Source, folder: Path, token: str | None) -> dict:
    fetched_at = datetime.now(UTC).isoformat(timespec="seconds")
    try:
        body = src.fetch(http)
    except httpx.HTTPError as exc:
        log.error("fetch failed for %s: %s", src.name, exc)
        return {"url": src.url, "fetched_at": fetched_at, "error": str(exc)}
    (folder / src.filename).write_bytes(body)
    return {
        "filename": src.filename,
        "url": src.url,
        "sha256": hashlib.sha256(body).hexdigest(),
        "bytes": len(body),
        "fetched_at": fetched_at,
        "source_updated_at": token,
    }
