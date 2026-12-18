"""Map files for the "local trends by area" popup: one SVG-ready file per state.

CDC's area-level Rt estimates are published per health service area (HSA), a
group of counties whose residents mostly use the same hospitals. This module
draws each state's counties, coloured later in the browser by their HSA's
trend, from two public inputs:

- CDC's county -> HSA assignment, read from the Rt dataset itself (ahfs-x44r);
- county outlines from the us-atlas package (Census cartographic boundaries,
  simplified), pinned by version and checked against its published hash.

The output is static and committed under site/hsa/. Re-run `surge hsa-geo`
only if CDC changes its HSA assignment (the `hsa_map_current` gate warns).
"""

from __future__ import annotations

import base64
import hashlib
import io
import itertools
import json
import logging
import math
import tarfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode

import httpx

from . import config
from .sources import SOCRATA

log = logging.getLogger(__name__)

SITE_DIR = config.ROOT / "site" / "hsa"
INDEX = SITE_DIR / "index.json"
ATLAS_VERSION = "3.0.1"
ATLAS_URL = f"https://registry.npmjs.org/us-atlas/-/us-atlas-{ATLAS_VERSION}.tgz"
ATLAS_FILE = "package/counties-10m.json"
WIDTH, PAD = 600, 12
MIN_H, MAX_H = 260, 560
GRID = 40  # label search grid per area
WIDE_SQUEEZE = 0.3  # text labels need room side to side: squeeze x when measuring


def fetch_assignment(client: httpx.Client) -> list[dict]:
    """County -> HSA rows from CDC's newest area-level estimate."""
    base = f"{SOCRATA}/resource/ahfs-x44r.json"
    latest = client.get(base, params={
        "$select": "max(origin_date) AS d", "$where": "estimate_level='HSA' AND horizon='0'",
    }).raise_for_status().json()[0]["d"]
    rows = client.get(base + "?" + urlencode({
        "$select": "county_code,county_name,hsa_code,hsa_name,state_code",
        "$where": f"estimate_level='HSA' AND horizon='0' AND origin_date='{latest}' AND disease='Influenza'",
        "$limit": 10000,
    })).raise_for_status().json()
    log.info("CDC HSA assignment: %d counties, %d areas, origin date %s",
             len(rows), len({r["hsa_code"] for r in rows}), latest[:10])
    return rows


def fetch_atlas(client: httpx.Client) -> dict:
    meta = client.get(f"https://registry.npmjs.org/us-atlas/{ATLAS_VERSION}").raise_for_status().json()
    algo, want = meta["dist"]["integrity"].split("-", 1)
    blob = client.get(ATLAS_URL).raise_for_status().content
    got = base64.b64encode(hashlib.new(algo, blob).digest()).decode()
    if got != want:
        raise RuntimeError(f"us-atlas {ATLAS_VERSION}: integrity mismatch")
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
        return json.load(tar.extractfile(ATLAS_FILE))


def short_name(hsa_name: str, abbr: str) -> str:
    """CDC's area name without this state's suffix: 'Albany (Albany), NY - Rensselaer, NY'
    -> 'Albany – Rensselaer'; a differing city stays: 'Kings (New York) – Queens'."""
    parts = []
    for p in hsa_name.split(" - "):
        p = p.strip().removesuffix(f", {abbr}")
        county, _, city = p.partition(" (")
        parts.append(county if city.rstrip(")") == county else p)  # 'Hartford (Hartford)' -> 'Hartford'
    return " – ".join(parts)


# --- geometry -----------------------------------------------------------------

def _decode_arcs(topo: dict) -> list[list[tuple[float, float]]]:
    (sx, sy), (tx, ty) = topo["transform"]["scale"], topo["transform"]["translate"]
    out = []
    for a in topo["arcs"]:
        x = y = 0
        pts = []
        for dx, dy in a:
            x += dx
            y += dy
            pts.append((x * sx + tx, y * sy + ty))
        out.append(pts)
    return out


def _seg_dist(p, a, b, squeeze=1.0) -> float:
    ax, ay, bx, by, px, py = a[0] * squeeze, a[1], b[0] * squeeze, b[1], p[0] * squeeze, p[1]
    dx, dy = bx - ax, by - ay
    t = 0.0 if dx == dy == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _inside_ring(p, ring) -> bool:
    x, y = p
    c = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            c = not c
    return c


def inside(p, rings) -> bool:
    """Even-odd over all of a county's rings, so holes count as outside."""
    return sum(_inside_ring(p, r) for r in rings) % 2 == 1


def _label_point(rings_by_county: list[list], segs: list, squeeze: float):
    """A coarse pole of inaccessibility: the grid point inside the area farthest
    from the area's outer boundary."""
    pts = [p for rs in rings_by_county for r in rs for p in r]
    x0, x1 = min(p[0] for p in pts), max(p[0] for p in pts)
    y0, y1 = min(p[1] for p in pts), max(p[1] for p in pts)
    best, bd = None, -1.0
    for gx in range(GRID + 1):
        for gy in range(GRID + 1):
            q = (x0 + (x1 - x0) * gx / GRID, y0 + (y1 - y0) * gy / GRID)
            if not any(inside(q, rs) for rs in rings_by_county):
                continue
            d = min(_seg_dist(q, a, b, squeeze) for a, b in segs)
            if d > bd:
                best, bd = q, d
    if best is None:  # sliver smaller than a grid cell: take a vertex-mean of the largest ring
        ring = max((r for rs in rings_by_county for r in rs), key=len)
        best = (sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring))
    return best


def build_state(topo: dict, arcs: list, fips: str, abbr: str, rows: list[dict]) -> dict:
    """SVG paths for one state's counties, HSA borders and label points."""
    hsa_of = {r["county_code"]: r["hsa_code"] for r in rows}
    names = {r["hsa_code"]: short_name(r["hsa_name"], abbr) for r in rows}
    geoms = [g for g in topo["objects"]["counties"]["geometries"] if g["id"] in hsa_of]
    missing = set(hsa_of) - {g["id"] for g in geoms}
    if missing:
        raise RuntimeError(f"{abbr}: counties missing from us-atlas: {sorted(missing)}")
    wrap = fips == "02"  # the Aleutians cross the antimeridian

    def arc(i):
        a = arcs[i] if i >= 0 else arcs[~i][::-1]
        return [((x - 360 if wrap and x > 0 else x), y) for x, y in a]

    rings, use = {}, {}
    for g in geoms:
        polys = g["arcs"] if g["type"] == "MultiPolygon" else [g["arcs"]]
        rs = []
        for poly in polys:
            for ring in poly:
                pts: list = []
                for i in ring:
                    p = arc(i)
                    pts += p if not pts else p[1:]
                    use.setdefault(i if i >= 0 else ~i, []).append(g["id"])
                rs.append(pts)
        rings[g["id"]] = (g["properties"]["name"], rs)

    allp = [p for _, rs in rings.values() for r in rs for p in r]
    lon0 = sum(p[0] for p in allp) / len(allp)
    lat0 = sum(p[1] for p in allp) / len(allp)
    cosl = math.cos(math.radians(lat0))
    xs = [(p[0] - lon0) * cosl for p in allp]
    ys = [-(p[1] - lat0) for p in allp]
    spanx, spany = max(xs) - min(xs), max(ys) - min(ys)
    height = round(min(MAX_H, max(MIN_H, (WIDTH - 2 * PAD) * spany / spanx + 2 * PAD)))
    sc = min((WIDTH - 2 * PAD) / spanx, (height - 2 * PAD) / spany)
    ox = PAD - min(xs) * sc + ((WIDTH - 2 * PAD) - spanx * sc) / 2
    oy = PAD - min(ys) * sc + ((height - 2 * PAD) - spany * sc) / 2

    def proj(p):
        return (round((p[0] - lon0) * cosl * sc + ox, 1), round(-(p[1] - lat0) * sc + oy, 1))

    def path(pts, close=True):
        q = []
        for p in map(proj, pts):  # drop repeats left by rounding
            if not q or q[-1] != p:
                q.append(p)
        return "M" + "L".join(f"{x:g},{y:g}" for x, y in q) + ("Z" if close else "")

    pr = {fid: [[proj(p) for p in r] for r in rs] for fid, (_, rs) in rings.items()}
    counties = {fid: {"name": name, "hsa": hsa_of[fid], "d": "".join(path(r) for r in rs)}
                for fid, (name, rs) in sorted(rings.items())}
    hsa_borders, state_edge = [], []
    for i, ids in sorted(use.items()):
        pts = arcs[i] if not wrap else arc(i)
        if len(ids) == 1:
            state_edge.append(path(pts, False))
        elif hsa_of[ids[0]] != hsa_of[ids[1]]:
            hsa_borders.append(path(pts, False))

    labels, labels_wide = {}, {}
    for h in sorted(set(hsa_of.values())):
        members = [f for f in rings if hsa_of[f] == h]
        edge_arcs = [i for i, ids in use.items() if sum(hsa_of[x] == h for x in ids) == 1]
        segs = [(a, b) for i in edge_arcs for pts in [[proj(p) for p in (arcs[i] if not wrap else arc(i))]]
                for a, b in itertools.pairwise(pts)]
        member_rings = [pr[f] for f in members]
        for out, squeeze in ((labels, 1.0), (labels_wide, WIDE_SQUEEZE)):
            x, y = _label_point(member_rings, segs, squeeze)
            out[h] = [round(x, 1), round(y, 1)]
    return {"geo": abbr, "w": WIDTH, "h": height, "names": dict(sorted(names.items())), "counties": counties,
            "hsaBorders": hsa_borders, "stateEdge": state_edge, "labels": labels, "labelsWide": labels_wide}


def build(rows: list[dict], topo: dict, out_dir: Path | None = None) -> dict:
    out_dir = out_dir or SITE_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    arcs = _decode_arcs(topo)
    by_state: dict[str, list[dict]] = {}
    for r in rows:
        by_state.setdefault(r["state_code"].zfill(2), []).append(r)
    index = {}
    for fips, rs in sorted(by_state.items()):
        abbr = config.FIPS_TO_ABBR.get(fips)
        if abbr is None:
            continue
        doc = build_state(topo, arcs, fips, abbr, rs)
        (out_dir / f"{abbr}.json").write_text(json.dumps(doc, separators=(",", ":")))
        index[abbr] = sorted(doc["names"])
    meta = {
        "built_at": datetime.now(UTC).date().isoformat(),
        "assignment": "CDC Rt (ahfs-x44r), county to health service area",
        "outlines": f"us-atlas {ATLAS_VERSION} counties-10m (US Census Bureau cartographic boundaries)",
        "states": index,
    }
    (out_dir / "index.json").write_text(json.dumps(meta, indent=1) + "\n")
    return meta


def known_codes(path: Path | None = None) -> set[str] | None:
    """Every HSA code the committed map files draw, or None if they are absent."""
    path = path or INDEX
    if not path.exists():
        return None
    return {h for codes in json.loads(path.read_text())["states"].values() for h in codes}
