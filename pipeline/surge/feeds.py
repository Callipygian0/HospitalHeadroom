"""Atom feeds: one per state (and the US), plus one for notable moves anywhere.

Built from the forecast ledger, so every entry is what the site actually showed.
An entry is one *update*: the last outlook published from a given pair of inputs
(CDC forecast round, newest hospital week). Re-runs on the same inputs are not
new entries. Static files, written to marts/feeds/ and served at /data/feeds/.

Figures are the site's headline: the "at least" chance that occupancy passes a
threshold within N weeks (the largest single-week chance in the window, with the
window counted from the forecast's reference date, as on the site).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

import duckdb

from . import config, model

SITE = "https://hospitalheadroom.org/"
TAG = "tag:hospitalheadroom.org,2026:"
KEEP = 26  # entries per feed (about six months of weekly updates)
HEAD_THR, HEAD_WIN = 0.90, 2  # the feed title's figure, as on the site by default
TABLE_THRS, TABLE_WINS = (0.85, 0.90, 0.95), (1, 2, 3)
MOVE = 0.05  # all-states feed: moves of 5 points or more, as in "What changed"
DISCLAIMER = "Experimental. Not official guidance. Not for clinical or operational use without local judgement."

NAMES = dict(pair.split(":") for pair in (
    "US:United States|AL:Alabama|AK:Alaska|AZ:Arizona|AR:Arkansas|CA:California|CO:Colorado|CT:Connecticut|"
    "DE:Delaware|DC:District of Columbia|FL:Florida|GA:Georgia|HI:Hawaii|ID:Idaho|IL:Illinois|IN:Indiana|IA:Iowa|"
    "KS:Kansas|KY:Kentucky|LA:Louisiana|ME:Maine|MD:Maryland|MA:Massachusetts|MI:Michigan|MN:Minnesota|"
    "MS:Mississippi|MO:Missouri|MT:Montana|NE:Nebraska|NV:Nevada|NH:New Hampshire|NJ:New Jersey|NM:New Mexico|"
    "NY:New York|NC:North Carolina|ND:North Dakota|OH:Ohio|OK:Oklahoma|OR:Oregon|PA:Pennsylvania|RI:Rhode Island|"
    "SC:South Carolina|SD:South Dakota|TN:Tennessee|TX:Texas|UT:Utah|VT:Vermont|VA:Virginia|WA:Washington|"
    "WV:West Virginia|WI:Wisconsin|WY:Wyoming").split("|"))


def _pct(p: float | None) -> str:
    if p is None:
        return "–"
    if p <= model.P_FLOOR:
        return "<1%"
    if p >= model.P_CEIL:
        return ">99%"
    return f"{round(100 * p)}%"


def _date(d: date) -> str:
    return f"{d:%b} {d.day}, {d.year}"


def _stamp(t: datetime) -> str:
    t = t if t.tzinfo else t.replace(tzinfo=UTC)
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def updates(con: duckdb.DuckDBPyConnection, kind: str = "default") -> list[dict]:
    """Each distinct-input update, oldest first:
    {recorded_at, ref, observed, states: {geo: {occ, observed, weeks: [(date, [p per threshold])]}}, thresholds}."""
    picks = con.execute("""
        SELECT recorded_at, content_sha256, ref, obs FROM (
            SELECT recorded_at, content_sha256, forecast_reference_date AS ref, max(observed_week) AS obs,
                   row_number() OVER (PARTITION BY forecast_reference_date, max(observed_week)
                                      ORDER BY recorded_at DESC) AS rn
            FROM ledger WHERE kind = ? GROUP BY recorded_at, content_sha256, forecast_reference_date)
        WHERE rn = 1 ORDER BY recorded_at""", [kind]).fetchall()
    out = []
    for rec, sha, ref, obs in picks:
        rows = con.execute("""
            SELECT geo, observed_week, occupancy_now, target_week, thresholds, exceed FROM ledger
            WHERE kind = ? AND recorded_at = ? AND content_sha256 = ? ORDER BY geo, target_week""",
                           [kind, rec, sha]).fetchall()
        states, ths = {}, None
        for geo, o, occ, wk, t, ex in rows:
            ths = t
            s = states.setdefault(geo, {"occ": occ, "observed": o, "weeks": []})
            s["weeks"].append((wk, ex))
        out.append({"recorded_at": rec, "ref": ref, "observed": obs, "states": states, "thresholds": ths})
    return out


def within(u: dict, geo: str, thr: float, n: int) -> float | None:
    """The site's headline "at least" chance (see `within` in site/index.html)."""
    s = u["states"].get(geo)
    if not s or not u["thresholds"]:
        return None
    try:
        t = next(i for i, x in enumerate(u["thresholds"]) if abs(x - thr) < 1e-9)
    except StopIteration:
        return None
    anchor = u["ref"] or (s["observed"] + timedelta(days=7))
    end = anchor + timedelta(days=7 * (n - 1))
    ps = [ex[t] for wk, ex in s["weeks"] if wk <= end]
    return max(ps) if ps else None


def _new_inputs(u: dict, prev: dict | None) -> str:
    parts = []
    if prev is None or u["observed"] != prev["observed"]:
        parts.append(f"CDC hospital data to the week ending {_date(u['observed'])}")
    if prev is None or u["ref"] != prev["ref"]:
        parts.append(f"CDC's flu forecast for the week of {_date(u['ref'])}")
    return " and ".join(parts)


def _state_entry(geo: str, u: dict, prev: dict | None) -> str | None:
    s = u["states"].get(geo)
    if not s:
        return None
    now = within(u, geo, HEAD_THR, HEAD_WIN)
    was = within(prev, geo, HEAD_THR, HEAD_WIN) if prev else None
    name = NAMES.get(geo, geo)
    change = f" (was {_pct(was)})" if was is not None and _pct(was) != _pct(now) else (" (unchanged)" if was is not None else "")
    title = f"{name}: {_pct(now)} chance beds pass {round(HEAD_THR * 100)}% within {HEAD_WIN} weeks{change}"
    head = "".join(f"<th>Within {n} week{'s' if n > 1 else ''}</th>" for n in TABLE_WINS)
    body = "".join(
        f"<tr><th>Above {round(t * 100)}%</th>" + "".join(f"<td>{_pct(within(u, geo, t, n))}</td>" for n in TABLE_WINS) + "</tr>"
        for t in TABLE_THRS)
    occ = f"{100 * s['occ']:.1f}%" if s["occ"] is not None else "–"
    html = (f"<p>New: {escape(_new_inputs(u, prev))}.</p>"
            f"<p>Beds occupied: {occ} of staffed beds, week ending {_date(s['observed'])}.</p>"
            f"<table><thead><tr><th>Chance, at least</th>{head}</tr></thead><tbody>{body}</tbody></table>"
            f"<p><a href=\"{SITE}#{geo}\">Open {escape(name)} on Headroom</a>. {DISCLAIMER}</p>")
    return _entry(f"{TAG}{geo}:{u['ref']}:{u['observed']}", title, u["recorded_at"], f"{SITE}#{geo}", html)


def _all_entry(u: dict, prev: dict | None) -> str:
    lines, movers = [], set()
    for thr in (0.85, 0.90):
        moves = []
        for geo in config.STATES:
            a = within(prev, geo, thr, HEAD_WIN) if prev else None
            b = within(u, geo, thr, HEAD_WIN)
            if a is not None and b is not None and abs(b - a) >= MOVE:
                moves.append((b - a, geo, a, b))
        movers |= {g for _, g, _, _ in moves}
        up = sorted((m for m in moves if m[0] > 0), reverse=True)
        down = sorted(m for m in moves if m[0] < 0)
        fmt = lambda ms: ", ".join(f'<a href="{SITE}#{g}">{escape(NAMES[g])}</a> {_pct(a)} → {_pct(b)}' for _, g, a, b in ms)
        if up or down:
            lines.append(f"<p><strong>Above {round(thr * 100)}% within {HEAD_WIN} weeks.</strong> "
                         + (f"Up: {fmt(up)}. " if up else "") + (f"Down: {fmt(down)}." if down else "") + "</p>")
    us = u["states"].get("US")
    nat = f" US beds occupied: {100 * us['occ']:.1f}%." if us and us["occ"] is not None else ""
    if prev is None:
        title, lines = f"Headroom outlook, data to {_date(u['observed'])}", [f"<p>First recorded outlook.{nat}</p>"]
    elif movers:
        title = f"{len(movers)} state{'s' if len(movers) != 1 else ''} moved 5+ points (data to {_date(u['observed'])})"
    else:
        title = f"No state moved 5+ points (data to {_date(u['observed'])})"
        lines = [f"<p>No state's chance of passing 85% or 90% within {HEAD_WIN} weeks moved by 5 points or more.</p>"]
    html = (f"<p>New: {escape(_new_inputs(u, prev))}.{nat}</p>" + "".join(lines)
            + f"<p><a href=\"{SITE}\">Open Headroom</a>. {DISCLAIMER}</p>")
    return _entry(f"{TAG}all:{u['ref']}:{u['observed']}", title, u["recorded_at"], SITE, html)


def _entry(id_: str, title: str, updated: datetime, link: str, html: str) -> str:
    return (f"<entry><id>{escape(id_)}</id><title>{escape(title)}</title><updated>{_stamp(updated)}</updated>"
            f"<link rel=\"alternate\" type=\"text/html\" href=\"{escape(link)}\"/>"
            f"<content type=\"html\">{escape(html)}</content></entry>")


def _feed(name: str, title: str, link: str, entries: list[tuple[datetime, str]]) -> str:
    entries = sorted(entries, key=lambda e: e[0], reverse=True)[:KEEP]
    updated = _stamp(entries[0][0]) if entries else _stamp(datetime.now(UTC))
    return ('<?xml version="1.0" encoding="utf-8"?>\n<feed xmlns="http://www.w3.org/2005/Atom">'
            f"<id>{TAG}feed:{name}</id><title>{escape(title)}</title>"
            f"<subtitle>{escape(DISCLAIMER)} Built on CDC data; not affiliated with CDC.</subtitle>"
            f"<updated>{updated}</updated><author><name>Headroom</name><uri>{SITE}</uri></author>"
            f'<link rel="self" type="application/atom+xml" href="{SITE}data/feeds/{name}.xml"/>'
            f'<link rel="alternate" type="text/html" href="{escape(link)}"/>'
            + "".join(e for _, e in entries) + "</feed>\n")


def write(con: duckdb.DuckDBPyConnection, marts: Path) -> int:
    """Write marts/feeds/<geo>.xml for every state and the US, and marts/feeds/all.xml. Returns feeds written."""
    us = updates(con)
    out = marts / "feeds"
    out.mkdir(parents=True, exist_ok=True)
    n = 0
    for geo in ("US", *config.STATES):
        entries = []
        for i, u in enumerate(us):
            e = _state_entry(geo, u, us[i - 1] if i else None)
            if e:
                entries.append((u["recorded_at"], e))
        name = NAMES.get(geo, geo)
        (out / f"{geo}.xml").write_text(_feed(geo, f"Headroom: {name} hospital bed outlook", f"{SITE}#{geo}", entries))
        n += 1
    entries = [(u["recorded_at"], _all_entry(u, us[i - 1] if i else None)) for i, u in enumerate(us)]
    (out / "all.xml").write_text(_feed("all", "Headroom: hospital bed outlook, all states", SITE, entries))
    return n + 1
