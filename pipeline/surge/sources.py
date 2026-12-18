"""Source registry.

Each source knows how to (a) cheaply ask "has anything changed?" and (b) fetch
its full contents as bytes. Parsing lives in stage.py; this module never
interprets data, so raw snapshots stay byte-for-byte what the source served.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlencode

import httpx

log = logging.getLogger(__name__)

SOCRATA = "https://data.cdc.gov"
TIMEOUT = httpx.Timeout(60.0, connect=20.0)
USER_AGENT = "hospitalheadroom-pipeline (+open-source public-health tool)"


@dataclass(frozen=True)
class Source:
    name: str
    filename: str
    url: str
    freshness_url: str | None
    required: bool  # a required source failing to fetch fails the run

    def freshness(self, client: httpx.Client) -> str | None:
        """An opaque token that changes when the source's data changes."""
        if self.freshness_url is None:
            return None
        meta = client.get(self.freshness_url).raise_for_status().json()
        # Socrata: rowsUpdatedAt changes on data loads; viewLastModified also
        # changes on metadata edits, so prefer the former.
        ts = meta.get("rowsUpdatedAt") or meta.get("viewLastModified")
        return datetime.fromtimestamp(int(ts), UTC).isoformat() if ts else None

    def fetch(self, client: httpx.Client) -> bytes:
        return client.get(self.url).raise_for_status().content


def _socrata(name: str, dataset_id: str, required: bool) -> Source:
    # The /resource/ endpoint returns API field names (e.g. "numinptbeds");
    # the /api/views/.../rows.csv export uses display names, which change.
    return Source(
        name=name,
        filename=f"{name}.csv",
        url=f"{SOCRATA}/resource/{dataset_id}.csv?$limit=1000000&$order=weekendingdate,jurisdiction",
        freshness_url=f"{SOCRATA}/api/views/{dataset_id}.json",
        required=required,
    )


FLUVIEW = "https://gis.cdc.gov/flu2"

NSSP_SINCE = "2026-08-01"  # area-level ED history kept from here (popup shows the last 12 weeks)
NSSP_COLUMNS = ("hsa_nci_id,week_end,percent_visits_covid,percent_visits_influenza,percent_visits_rsv,"
                "ed_covid_level,ed_flu_level,ed_rsv_level")


@dataclass(frozen=True)
class FluViewSource(Source):
    """CDC FluView public health laboratory results by state, season to date:
    influenza A(H1N1)pdm09, A(H3), B and A(H5) counts. FluView has no public
    API document; these are the endpoints its own dashboard calls. Saved as one
    JSON file holding the current season's metadata and the state data."""

    def fetch(self, client: httpx.Client) -> bytes:
        init = client.get(f"{FLUVIEW}/GetPhase02InitApp", params={"appVersion": "Public"}).raise_for_status().json()
        season = max((x for x in init["seasons"] if x.get("enabled")), key=lambda x: x["seasonid"])
        data = client.post(
            f"{FLUVIEW}/PostPhase02WHOGetData",
            json={"AppVersion": "Public", "SeasonID": season["seasonid"], "RegionTypeID": 5, "RegionID": 0},
        ).raise_for_status().json()
        out = {
            "season": {k: season[k] for k in ("seasonid", "label")},
            "viruslist": init["viruslist"],
            "states": [{k: x[k] for k in ("stateid", "statename", "statefips")} for x in init["states"]],
            "mmwr": data.get("mmwr", []),
            "data": data["WHO_Virus_Counts_Summary_Cumulative"],
        }
        return json.dumps(out).encode()


SOURCES: tuple[Source, ...] = (
    # Weekly Hospital Respiratory Data (HRD): final weekly release.
    _socrata("nhsn", "ua7e-t2fy", required=True),
    # Preliminary mid-week release of the same data; snapshotted for its
    # vintage value, not yet used in marts.
    _socrata("nhsn_prelim", "mpgq-jmmr", required=False),
    # CDC's published admission levels (from April 2026, never revised). Used
    # only to check that our copy of CDC's cut-offs still reproduces them.
    _socrata("cdc_levels", "vdzy-6i9v", required=False),
    # CDC Current Epidemic Trends (Rt), from ED visits: state nowcasts (horizon 0)
    # for COVID-19, flu and RSV. Shown in the state panel, credited to CDC.
    Source(
        name="cdc_rt",
        filename="cdc_rt.csv",
        url=f"{SOCRATA}/resource/ahfs-x44r.csv?" + urlencode({
            "$limit": 1000000,
            "$where": "estimate_level='state' AND horizon='0'",
            "$order": "origin_date,state_code,disease",
        }),
        freshness_url=f"{SOCRATA}/api/views/ahfs-x44r.json",
        required=False,
    ),
    # The same estimates by health service area (HSA): groups of counties whose
    # residents mostly use the same hospitals. CDC repeats each area's value on
    # every county row, so the query collapses them to one row per area, virus
    # and date. The full history is fetched each time: the store tombstones keys
    # that vanish from a feed, so a "latest week only" query would look like
    # mass deletion. Context for the site only, in the area popup.
    Source(
        name="cdc_rt_hsa",
        filename="cdc_rt_hsa.csv",
        url=f"{SOCRATA}/resource/ahfs-x44r.csv?" + urlencode({
            "$select": "hsa_code,disease,category,origin_date",
            "$where": "estimate_level='HSA' AND horizon='0'",
            "$group": "hsa_code,disease,category,origin_date",
            "$order": "origin_date,hsa_code,disease",
            "$limit": 1000000,
        }),
        freshness_url=f"{SOCRATA}/api/views/ahfs-x44r.json",
        required=False,
    ),
    # CDC NSSP emergency department visits by health service area: the share of
    # ED visits for COVID-19, flu and RSV, and CDC's level for each (Very Low ..
    # Very High). Values are per area (repeated on its counties), so the query
    # collapses them. Fetched from a fixed start date, not "last N weeks", so
    # old weeks never vanish from the feed (the store would tombstone them).
    Source(
        name="nssp_ed",
        filename="nssp_ed.csv",
        url=f"{SOCRATA}/resource/rdmq-nq56.csv?" + urlencode({
            "$select": NSSP_COLUMNS,
            "$where": f"trend_source='HSA' AND week_end>='{NSSP_SINCE}'",
            "$group": NSSP_COLUMNS,
            "$order": "week_end,hsa_nci_id",
            "$limit": 1000000,
        }),
        freshness_url=f"{SOCRATA}/api/views/rdmq-nq56.json",
        required=False,
    ),
    # The same data for whole states. Some states (e.g. CA, PA, OH) release no
    # area-level ED data at all; their popup falls back to this statewide level.
    Source(
        name="nssp_ed_state",
        filename="nssp_ed_state.csv",
        url=f"{SOCRATA}/resource/rdmq-nq56.csv?" + urlencode({
            "$select": NSSP_COLUMNS + ",fips",
            "$where": f"trend_source='State' AND week_end>='{NSSP_SINCE}'",
            "$order": "week_end,fips",
            "$limit": 1000000,
        }),
        freshness_url=f"{SOCRATA}/api/views/rdmq-nq56.json",
        required=False,
    ),
    # CDC FluView: flu strain mix from state public health labs, season to
    # date. Context for the site only; not used by the model (decision log).
    FluViewSource(
        name="fluview_strains",
        filename="fluview_strains.json",
        url=f"{FLUVIEW}/PostPhase02WHOGetData",
        freshness_url=None,
        required=False,
    ),
    Source(
        name="census_population",
        filename="census_population.csv",
        url="https://www2.census.gov/programs-surveys/popest/datasets/2020-2024/state/totals/NST-EST2024-ALLDATA.csv",
        freshness_url=None,
        required=False,
    ),
)

# Not snapshotted weekly, by design:
# - CDC forecast hubs: they are git repos, so git history *is* their vintage
#   archive (plus the hubverse archive). Pulled in Phase 2.
# - Delphi Epidata: itself a versioned archive; queried for pre-launch vintages.


RETRY_STATUS = {429, 500, 502, 503, 504}
RETRY_WAITS = (2.0, 5.0, 15.0, 30.0)  # seconds; four retries, about a minute in all


class RetryTransport(httpx.BaseTransport):
    """Retry GETs on dropped connections, timeouts and transient server errors.

    One reset connection among the ~165 forecast files fetched on a fresh run
    must not sink the whole run. A 404 is an answer (an off-season forecast
    round), not a failure, so it is returned at once."""

    def __init__(self, inner: httpx.BaseTransport | None = None, waits=RETRY_WAITS, sleep=time.sleep):
        self.inner = inner or httpx.HTTPTransport()
        self.waits, self.sleep = waits, sleep

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        for wait in (*self.waits, None):
            try:
                resp = self.inner.handle_request(request)
            except httpx.TransportError as exc:
                if wait is None:
                    raise
                log.warning("%s: %s; retrying in %.0fs", request.url, exc.__class__.__name__, wait)
            else:
                if resp.status_code not in RETRY_STATUS or wait is None:
                    return resp
                resp.close()
                log.warning("%s: HTTP %d; retrying in %.0fs", request.url, resp.status_code, wait)
            self.sleep(wait)
        raise AssertionError("unreachable")

    def close(self) -> None:
        self.inner.close()


def client() -> httpx.Client:
    return httpx.Client(
        timeout=TIMEOUT, headers={"User-Agent": USER_AGENT}, follow_redirects=True, transport=RetryTransport()
    )
