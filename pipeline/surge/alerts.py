"""Personal alerts: a short note to the site's owner when a state or local area newly trips a rule.

Read from the published files after a run (`surge alerts`), and sent as an issue in a private
repository, so GitHub emails and pushes it. Nothing is collected about anyone.

Rules (each fires only on a new crossing, never every day a place stays over the line):
- reached:  a state's observed bed occupancy passes 85% or 90% (last week below, this week at or above);
- building: the chance of passing 90% within 2 weeks goes over 50%, or jumps by 15+ points,
            compared with the last outlook made from different inputs;
- local:    a health service area's emergency department visits for a virus have been at CDC's High or
            Very High level for two weeks after being lower, the share of visits rose both weeks, and
            CDC's trend estimate says the virus is growing there (sustained, so one-week blips in
            small areas don't fire).

Every alert has a key; keys already sent are read back from the alert repository's recent issues,
so re-runs on the same data never send the same alert twice. (GitHub's issue list can lag a few
seconds behind a new issue, so two sends seconds apart could both go out; scheduled runs are hours apart.)
"""

from __future__ import annotations

import json
import logging
import re
from datetime import date, timedelta
from pathlib import Path

import httpx

log = logging.getLogger(__name__)

SITE = "https://hospitalheadroom.org/"
REPO = "Callipygian0/headroom-alerts"
API = "https://api.github.com"

REACHED = (0.85, 0.90)
BUILD_THRESHOLD, BUILD_WEEKS, BUILD_CHANCE, BUILD_JUMP = 0.90, 2, 0.50, 0.15
ED_HIGH = 3  # CDC levels 0..4: Very low, Low, Moderate, High, Very high
ED_LEVELS = ["Very low", "Low", "Moderate", "High", "Very high"]
GROWING = ("Growing", "Likely growing")
VIRUSES = {"flu": "flu", "covid": "COVID-19", "rsv": "RSV"}
LOW_REPORTING = 0.80
MAX_LOCAL = 20  # listed in full; the rest are counted


def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


def _week(s: str) -> str:
    d = date.fromisoformat(s)
    return f"{d:%b} {d.day}"


def chance_within(doc: dict, geo: str, thr: float = BUILD_THRESHOLD, n: int = BUILD_WEEKS) -> float | None:
    """The site's headline "at least" chance of passing thr within n weeks (see `within` in index.html)."""
    s = (doc or {}).get("states", {}).get(geo)
    ths = (doc or {}).get("thresholds") or []
    t = next((i for i, x in enumerate(ths) if abs(x - thr) < 1e-9), None)
    if not s or t is None or not s.get("weeks"):
        return None
    anchor = date.fromisoformat(doc.get("forecast_reference_date") or s["weeks"][0])
    end = anchor + timedelta(days=7 * (n - 1))
    ps = [s["exceed"][t][i] for i, wk in enumerate(s["weeks"])
          if date.fromisoformat(wk) <= end and s["exceed"][t][i] is not None]
    return max(ps) if ps else None


def reached(states: dict[str, dict]) -> list[dict]:
    out = []
    for geo, s in sorted(states.items()):
        occ, weeks, rep = s.get("occupancy") or [], s.get("weeks") or [], s.get("reporting_share") or []
        if len(occ) < 2 or occ[-1] is None or occ[-2] is None:
            continue
        crossed = [t for t in REACHED if occ[-2] < t <= occ[-1]]
        if crossed:
            t = max(crossed)
            out.append({"key": f"reached:{geo}:{t:.2f}:{weeks[-1]}", "geo": geo, "threshold": t, "week": weeks[-1],
                        "now": occ[-1], "before": occ[-2], "low_reporting": bool(rep and rep[-1] is not None
                                                                                    and rep[-1] < LOW_REPORTING)})
    return out


def building(outlook: dict, previous: dict | None) -> list[dict]:
    if not outlook or not previous:
        return []
    out = []
    for geo, s in sorted(outlook.get("states", {}).items()):
        now, before = chance_within(outlook, geo), chance_within(previous, geo)
        if now is None or before is None:
            continue
        if before < BUILD_CHANCE <= now:
            kind = "over"
        elif now - before >= BUILD_JUMP - 1e-9:
            kind = "jump"
        else:
            continue
        key = f"building:{geo}:{outlook.get('forecast_reference_date')}:{s.get('observed_week')}"
        out.append({"key": key, "geo": geo, "kind": kind, "now": now, "before": before,
                    "occupancy": s.get("occupancy_now"), "low_coverage": bool(s.get("low_coverage"))})
    return out


def _last(xs: list, back: int = 0):
    """The (back+1)-th latest non-null value."""
    vals = [x for x in xs if x is not None]
    return vals[-1 - back] if len(vals) > back else None


def local(trends: dict | None, names: dict[str, tuple[str, list[str]]]) -> list[dict]:
    """names: area code -> (name, states it touches)."""
    if not trends or not trends.get("ed"):
        return []
    ed, rt = trends["ed"], trends.get("areas", {})
    if len(ed.get("weeks", [])) < 2:
        return []
    week = ed["weeks"][-1]
    out = []
    for area, viruses in sorted(ed.get("areas", {}).items()):
        for v, e in viruses.items():
            lv, pct = e.get("level") or [], e.get("pct") or []
            if len(lv) < 3 or len(pct) != len(lv) or None in lv[-3:] or None in pct[-3:]:
                continue
            trend = _last(rt.get(area, {}).get(v) or [])
            # Sustained, not a blip: High or above for two weeks after being below, the share rising both
            # weeks, and CDC's trend estimate says growing.
            if lv[-1] >= ED_HIGH and lv[-2] >= ED_HIGH and lv[-3] < ED_HIGH and pct[-1] > pct[-2] > pct[-3] \
                    and trend in GROWING:
                name, sts = names.get(area, (f"Area {area}", []))
                out.append({"key": f"local:{area}:{v}:{week}", "area": area, "name": name, "states": sts,
                            "virus": v, "level": lv[-1], "pct": pct[-1], "pct_before": pct[-3], "trend": trend,
                            "week": week})
    out.sort(key=lambda a: (-(a["level"]), -(a["pct"] or 0)))
    return out


def area_names(hsa_dir: Path) -> dict[str, tuple[str, list[str]]]:
    names: dict[str, tuple[str, list[str]]] = {}
    for f in sorted(hsa_dir.glob("*.json")):
        if f.name == "index.json":
            continue
        d = json.loads(f.read_text())
        for code, name in (d.get("names") or {}).items():
            names.setdefault(code, (name, []))[1].append(d.get("geo", f.stem))
    return names


def collect(marts: Path, hsa_dir: Path) -> dict:
    def load(p: Path):
        return json.loads(p.read_text()) if p.exists() else None

    states = {f.stem: json.loads(f.read_text()) for f in sorted((marts / "states").glob("*.json"))}
    outlook = load(marts / "outlook.json")
    return {"reached": reached(states), "building": building(outlook, load(marts / "outlook_previous.json")),
            "local": local(load(marts / "hsa_trends.json"), area_names(hsa_dir)),
            "outlook": {k: (outlook or {}).get(k) for k in ("forecast_reference_date", "disclaimer")}}


def keys(found: dict) -> list[str]:
    return [a["key"] for k in ("reached", "building", "local") for a in found[k]]


def drop_sent(found: dict, sent: set[str]) -> dict:
    return {**found, **{k: [a for a in found[k] if a["key"] not in sent] for k in ("reached", "building", "local")}}


def title(found: dict) -> str:
    parts = []
    geos = {a["geo"] for k in ("reached", "building") for a in found[k]}
    if geos:
        parts.append(f"{len(geos)} state{'s' * (len(geos) != 1)} ({', '.join(sorted(geos)[:6])}{'…' * (len(geos) > 6)})")
    if found["local"]:
        n = len({a["area"] for a in found["local"]})
        parts.append(f"{n} local area{'s' * (n != 1)}")
    return "Headroom alert: " + " and ".join(parts)


def body(found: dict) -> str:
    L: list[str] = []
    if found["reached"]:
        L += ["## Beds: reached", "", "Observed share of staffed beds in use (CDC NHSN), the latest reported week.", "",
              "| State | Week ending | Now | Week before | Passed |", "|---|---|---|---|---|"]
        for a in found["reached"]:
            note = " ⚠ under 80% of hospitals reporting" if a["low_reporting"] else ""
            L.append(f"| [{a['geo']}]({SITE}#{a['geo']}) | {_week(a['week'])} | **{_pct(a['now'])}** | {_pct(a['before'])} | "
                     f"{_pct(a['threshold'])}{note} |")
        L.append("")
    if found["building"]:
        L += ["## Beds: building", "",
              (f"Headroom's chance that beds pass {_pct(BUILD_THRESHOLD)} within {BUILD_WEEKS} weeks (an \"at least\" "
               "figure), against the last outlook made from different data."), "",
              "| State | Chance now | Before | Beds in use now | Why |", "|---|---|---|---|---|"]
        for a in found["building"]:
            why = f"over {_pct(BUILD_CHANCE)}" if a["kind"] == "over" else f"up {round((a['now'] - a['before']) * 100)} points"
            note = " ⚠ low reporting" if a["low_coverage"] else ""
            occ = _pct(a["occupancy"]) if a["occupancy"] is not None else "–"
            L.append(f"| [{a['geo']}]({SITE}#{a['geo']}) | **{_pct(a['now'])}** | {_pct(a['before'])} | {occ} | {why}{note} |")
        L.append("")
    if found["local"]:
        loc = found["local"]
        L += ["## Local areas", "",
              ("Emergency department visits at CDC's High or Very High level for two weeks running after being lower, "
               f"rising both weeks, and CDC estimates the virus is growing there (ED week ending {_week(loc[0]['week'])}; "
               "\"was\" is two weeks earlier)."), "",
              "| Area | Virus | ED level | Share of ED visits | Trend |", "|---|---|---|---|---|"]
        for a in loc[:MAX_LOCAL]:
            st = a["states"][0] if a["states"] else None
            link = f"[{a['name']}]({SITE}#{st}/areas/{a['virus']})" if st else a["name"]
            where = f" ({'/'.join(a['states'])})" if a["states"] else ""
            share = (f"{a['pct']:.1f}%" + (f" (was {a['pct_before']:.1f}%)" if a["pct_before"] is not None else "")
                     if a["pct"] is not None else "–")
            L.append(f"| {link}{where} | {VIRUSES.get(a['virus'], a['virus'])} | {ED_LEVELS[a['level']]} | {share} | {a['trend']} |")
        if len(loc) > MAX_LOCAL:
            L.append(f"\n…and {len(loc) - MAX_LOCAL} more.")
        L.append("")
    L += ["---", "",
          ("Sources: CDC NHSN Hospital Respiratory Data, CDC FluSight forecasts, CDC NSSP emergency department data, "
           "CDC Current Epidemic Trends. Headroom is independent and not affiliated with CDC; this is a statistical "
           "outlook, not official guidance."), "",
          f"<!-- keys: {' '.join(keys(found))} -->"]
    return "\n".join(L)


def _client(token: str) -> httpx.Client:
    return httpx.Client(base_url=API, timeout=30, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "hospitalheadroom-alerts"})


def sent_keys(client: httpx.Client, repo: str) -> set[str]:
    r = client.get(f"/repos/{repo}/issues", params={"state": "all", "per_page": 50, "sort": "created"})
    r.raise_for_status()
    found: set[str] = set()
    for issue in r.json():
        for m in re.finditer(r"<!-- keys: (.*?) -->", issue.get("body") or "", re.DOTALL):
            found.update(m.group(1).split())
    return found


def send(found: dict, token: str, repo: str = REPO) -> str | None:
    """Opens one issue with whatever has not been sent before. Returns its URL, or None if nothing new."""
    with _client(token) as c:
        new = drop_sent(found, sent_keys(c, repo))
        if not keys(new):
            return None
        r = c.post(f"/repos/{repo}/issues", json={"title": title(new), "body": body(new)})
        r.raise_for_status()
        return r.json()["html_url"]
