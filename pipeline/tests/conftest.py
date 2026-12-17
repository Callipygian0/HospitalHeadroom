import csv
import json
from pathlib import Path

import pytest

FIXTURE = Path(__file__).parent / "fixtures" / "nhsn_page_delphi.json"


@pytest.fixture
def nhsn_rows() -> list[dict]:
    return json.loads(FIXTURE.read_text())


def write_snapshot(root: Path, snap_id: str, rows: list[dict], updated: str) -> Path:
    """Write a raw snapshot folder exactly as snapshot.take() would."""
    folder = root / snap_id
    folder.mkdir(parents=True)
    cols = sorted({k for r in rows for k in r})
    with open(folder / "nhsn.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    manifest = {
        "snapshot_id": snap_id,
        "files": {
            "nhsn": {
                "filename": "nhsn.csv",
                "sha256": "x",
                "fetched_at": updated,
                "source_updated_at": updated,
            }
        },
    }
    (folder / "manifest.json").write_text(json.dumps(manifest))
    return folder
