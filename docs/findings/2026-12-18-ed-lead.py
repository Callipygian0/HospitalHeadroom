"""Does the NSSP ED share lead NHSN bed occupancy? (study, 2026-12-18)

Usage (from repo root):
  uv run --no-project --with numpy --with pandas --with duckdb --with httpx \\
    python -I -W ignore docs/findings/2026-12-18-ed-lead.py <observations.parquet> <ed_state.csv> [out.json]

observations.parquet: the latest release asset. ed_state.csv: CDC rdmq-nq56, trend_source=State,
columns fips, week_end, percent_visits_{covid,influenza,rsv}, from 2022-10-01.
"""
import json
import sys

import duckdb
import numpy as np
import pandas as pd

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2] / "pipeline"))
from surge import config  # noqa: E402

obs, ed_csv = sys.argv[1], sys.argv[2]
con = duckdb.connect()
con.sql(f"CREATE TABLE obs AS SELECT * FROM '{obs}'")
from surge import store  # noqa: E402

nhsn = con.sql(f"""
  SELECT geo, target_week AS wk,
    max(value) FILTER (metric='covid_inpatients') AS covid,
    max(value) FILTER (metric='flu_inpatients') AS flu,
    max(value) FILTER (metric='rsv_inpatients') AS rsv,
    max(value) FILTER (metric='inpatient_beds_occupied') AS occ,
    max(value) FILTER (metric='inpatient_beds') AS beds
  FROM ({store.as_of_sql(source='nhsn')}) GROUP BY 1,2""").df()
ed = pd.read_csv(ed_csv)
ed["geo"] = (ed.fips // 1000).map(lambda f: config.FIPS_TO_ABBR.get(f"{f:02d}"))
ed["wk"] = pd.to_datetime(ed.week_end).dt.date
ed = ed.rename(columns={"percent_visits_covid": "ed_covid", "percent_visits_influenza": "ed_flu",
                        "percent_visits_rsv": "ed_rsv"})[["geo", "wk", "ed_covid", "ed_flu", "ed_rsv"]]
ed = ed.dropna(subset=["geo"])
nhsn["wk"] = pd.to_datetime(nhsn.wk).dt.date
df = ed.merge(nhsn, on=["geo", "wk"], how="left").sort_values(["geo", "wk"])
df = df[df.geo.isin([g for g in df.geo.unique() if len(g) == 2 and g not in ("US",)])]
df["occ_pct"] = 100 * df.occ / df.beds
df["resp"] = df.covid.fillna(0) + df.flu.fillna(0) + df.rsv.fillna(0)
df.loc[df[["covid", "flu"]].isna().any(axis=1), "resp"] = np.nan
df["ed_resp"] = df.ed_covid + df.ed_flu + df.ed_rsv
gap0, gap1 = config.VOLUNTARY_GAP
df["gap"] = df.wk.map(lambda d: (gap0 - pd.Timedelta(days=28).to_pytimedelta()) <= d <= gap1)
wk = pd.to_datetime(df.wk)
df["season"] = np.where(wk.dt.month >= 7, wk.dt.year, wk.dt.year - 1)
print("states", df.geo.nunique(), "weeks", df.wk.nunique(), df.wk.min(), df.wk.max())

PAIRS = {"covid": ("ed_covid", "covid"), "flu": ("ed_flu", "flu"), "rsv": ("ed_rsv", "rsv"),
         "resp_total": ("ed_resp", "resp"), "occupancy": ("ed_resp", "occ_pct")}
out = {}


def lg(x):
    return np.log(x + 1.0)


# ---- 1. Lead-lag cross-correlation of weekly changes, demeaned within state ----
xc = {}
for name, (e, y) in PAIRS.items():
    g = df.groupby("geo")
    ye = df[y] if name == "occupancy" else lg(df[y])
    dy = ye.groupby(df.geo).diff()
    de = lg(df[e]).groupby(df.geo).diff()
    row = {}
    for k in range(-3, 5):  # k>0: ED leads beds by k weeks
        sh = de.groupby(df.geo).shift(k)
        m = pd.concat([dy, sh, df.gap], axis=1).dropna()
        m = m[~m.gap.astype(bool)]
        row[k] = round(float(np.corrcoef(m.iloc[:, 0], m.iloc[:, 1])[0, 1]), 3)
    xc[name] = row
print("\nCorr(Δ beds at t, Δ ED at t−k):")
for n, r in xc.items():
    print(f"  {n:11s}", "  ".join(f"k={k:+d}:{v:+.2f}" for k, v in r.items()))
out["xcorr"] = xc

# ---- 2. Peak timing: ED peak vs inpatient peak, per state-season ----
peaks = {}
for name in ("covid", "flu", "rsv"):
    e, y = PAIRS[name]
    lags = []
    for (geo, s), grp in df[~df.gap].groupby(["geo", "season"]):
        grp = grp.dropna(subset=[e, y])
        if len(grp) < 30 or grp[y].max() < 20:
            continue
        sm_e = grp[e].rolling(3, center=True).mean()
        sm_y = grp[y].rolling(3, center=True).mean()
        pe, py = grp.wk.iloc[int(np.nanargmax(sm_e))], grp.wk.iloc[int(np.nanargmax(sm_y))]
        lags.append((py - pe).days / 7)
    lags = np.array(lags)
    peaks[name] = dict(n=len(lags), median=float(np.median(lags)), mean=round(float(lags.mean()), 2),
                       share_ed_first=round(float((lags > 0).mean()), 2),
                       share_same=round(float((lags == 0).mean()), 2),
                       share_beds_first=round(float((lags < 0).mean()), 2))
print("\nPeak timing (weeks the bed peak comes after the ED peak):")
for n, p in peaks.items():
    print(" ", n, p)
out["peaks"] = peaks

# ---- 3. Real-time forecast test ----
# Decision week W: ED known through W, NHSN through W-1. Target: y(W-1+h) - y(W-1).
fc = {}
for name, (e, y) in PAIRS.items():
    d = df.copy()
    d["y"] = d[y] if name == "occupancy" else lg(d[y])
    d["e"] = lg(d[e])
    g = d.groupby("geo")
    d["y_last"] = g.y.shift(1)                       # y(W-1)
    d["dy_last"] = d.y_last - g.y.shift(2)          # momentum known at W
    d["de0"] = d.e - g.e.shift(1)                   # ED change into W (the "extra week")
    d["de1"] = g.e.shift(1) - g.e.shift(2)          # ED change into W-1
    d["e_lvl"] = d.e - g.e.transform("mean")
    res = {}
    for h in (1, 2, 3):
        d["tgt"] = g.y.shift(1 - h) - d.y_last      # y(W-1+h) - y(W-1)
        tgt_wk = g.wk.shift(1 - h)
        m = d.dropna(subset=["tgt", "dy_last", "de0", "de1"]).copy()
        bad = m.gap | tgt_wk.loc[m.index].map(lambda x: x is not None and x == x and gap0 <= x <= gap1)
        m = m[~bad.astype(bool)]
        X0 = np.column_stack([np.ones(len(m)), m.dy_last])
        X1 = np.column_stack([X0, m.de0, m.de1])
        err = {"persist": [], "momentum": [], "momentum+ED": []}
        seasons = sorted(m.season.unique())
        per_season = {}
        for s in seasons:
            tr, te = (m.season != s).values, (m.season == s).values
            if te.sum() < 100:
                continue
            t = m.tgt.values
            p_m = X0[te] @ np.linalg.lstsq(X0[tr], t[tr], rcond=None)[0]
            p_e = X1[te] @ np.linalg.lstsq(X1[tr], t[tr], rcond=None)[0]
            err["persist"].append(t[te] ** 2)
            err["momentum"].append((t[te] - p_m) ** 2)
            err["momentum+ED"].append((t[te] - p_e) ** 2)
            per_season[int(s)] = float(round(1.0 - np.mean((t[te] - p_e) ** 2) / np.mean((t[te] - p_m) ** 2), 3))
        rm = {k: float(np.sqrt(np.mean(np.concatenate(v)))) for k, v in err.items()}
        coef = np.linalg.lstsq(X1, m.tgt.values, rcond=None)[0]
        res[h] = dict(n=len(m), rmse={k: round(v, 4) for k, v in rm.items()},
                      skill_momentum_vs_persist=round(1 - (rm["momentum"] / rm["persist"]) ** 2, 3),
                      ed_gain_vs_momentum=round(1 - (rm["momentum+ED"] / rm["momentum"]) ** 2, 3),
                      ed_gain_by_heldout_season=per_season,
                      coef=dict(zip(["c", "dy_last", "de0", "de1"], [round(float(c), 3) for c in coef])))
    fc[name] = res
print("\nForecast test, leave-one-season-out (MSE reduction):")
for n, r in fc.items():
    for h, v in r.items():
        print(f"  {n:11s} h={h} n={v['n']:5d} momentum vs persist {v['skill_momentum_vs_persist']:+.3f}"
              f"  +ED vs momentum {v['ed_gain_vs_momentum']:+.3f}  by season {v['ed_gain_by_heldout_season']}")
out["forecast"] = fc
json.dump(out, open(sys.argv[3] if len(sys.argv) > 3 else "/dev/null", "w"), indent=1, default=str)
