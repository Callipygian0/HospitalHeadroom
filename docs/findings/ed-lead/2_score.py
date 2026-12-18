"""Does ED improve the live headline model? Learn a shift of the forecast from ED growth
(weighted by each virus's current share of beds) on past rounds only, then score."""
import bisect, json, pickle, sys
from collections import defaultdict
from datetime import timedelta
from math import log
from statistics import NormalDist
import duckdb, numpy as np, pandas as pd
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[3] / "pipeline"))
from surge import config, model, backtest, store

D = pickle.load(open(sys.argv[1], "rb")); GRID = D["grid"]; rows = D["rows"]
N = NormalDist(); THR = backtest.THRESHOLDS

# ---- features known at each round: hospital data to t0, ED to t0+7 ----
ed = pd.read_csv(sys.argv[2]); ed["geo"] = (ed.fips // 1000).map(lambda f: config.FIPS_TO_ABBR.get(f"{f:02d}"))
ed["wk"] = pd.to_datetime(ed.week_end).dt.date
E = {(r.geo, r.wk): (r.percent_visits_influenza, r.percent_visits_covid, r.percent_visits_rsv) for r in ed.itertuples()}
con = store.connect()
H = {(g, w): (f, c, r, b) for g, w, f, c, r, b in con.execute(f"""
  SELECT geo, target_week, max(value) FILTER (metric='flu_inpatients'), max(value) FILTER (metric='covid_inpatients'),
         max(value) FILTER (metric='rsv_inpatients'), max(value) FILTER (metric='inpatient_beds')
  FROM ({store.as_of_sql(source='nhsn')}) GROUP BY 1,2""").fetchall()}

def lg(x): return log(x + 0.05)
import os
FEAT = os.environ.get("FEAT","flu_x0,flu_x1,oth_x0,oth_x1").split(",")
HOL = os.environ.get("HOL") == "1"
def feats(geo, t0):
    h = H.get((geo, t0)); e0, e1, em = E.get((geo, t0 + timedelta(7))), E.get((geo, t0)), E.get((geo, t0 - timedelta(7)))
    if not h or not h[3] or None in (e0, e1, em) or any(pd.isna(v) for v in (*e0, *e1, *em)):
        return None
    sh = [(v or 0) / h[3] for v in h[:3]]  # share of staffed beds, per virus
    x = {}
    g0 = [lg(a) - lg(b) for a, b in zip(e0, e1)]; g1 = [lg(a) - lg(b) for a, b in zip(e1, em)]
    x["flu_x0"], x["flu_x1"] = sh[0] * g0[0], sh[0] * g1[0]
    x["oth_x0"], x["oth_x1"] = sh[1] * g0[1] + sh[2] * g0[2], sh[1] * g1[1] + sh[2] * g1[2]
    if HOL and ((t0.month == 11 and t0.day >= 14) or t0.month == 12 or (t0.month == 1 and t0.day <= 10)):
        x = {k: 0.0 for k in x}  # holiday weeks: ED share moves because other visits fall
    return x
FC = {}
for r in rows:
    key = (r["geo"], r["t0"])
    if key not in FC: FC[key] = feats(*key)
    r["x"] = FC[key]
    r["season"] = f"{r['ref'].year if r['ref'].month >= 8 else r['ref'].year - 1}"
print("rows", len(rows), "with ED features", sum(r["x"] is not None for r in rows))

def p_at(r, th, d):  # P(occ + d > th) = P_orig(occ > th - d), linear interp on the grid
    x = th - d; i = bisect.bisect_left(GRID, x)
    if i <= 0: return r["grid"][0]
    if i >= len(GRID): return r["grid"][-1]
    a, b = GRID[i - 1], GRID[i]; w = (x - a) / (b - a)
    return r["grid"][i - 1] * (1 - w) + r["grid"][i] * w

KMAX = 6
def fit(train, ridge):
    beta = {}
    for k in range(1, KMAX + 1):
        tr = [r for r in train if r["k"] == k]
        if len(tr) < 300: continue
        X = np.array([[r["x"][f] for f in FEAT] for r in tr]); y = np.array([r["y"] - r["p50"] for r in tr])
        beta[k] = np.linalg.solve(X.T @ X + ridge * len(tr) * np.eye(len(FEAT)), X.T @ y)
    return beta

def shifts(scheme, ridge=0.0):
    """delta per row id; trained only on what the round could know (expanding) or other seasons (loso)."""
    ok = [r for r in rows if r["x"] is not None and r["y"] is not None and r["scored"]]
    delta = {}
    if scheme == "loso":
        for s in sorted({r["season"] for r in rows}):
            beta = fit([r for r in ok if r["season"] != s], ridge)
            for r in rows:
                if r["season"] == s and r["x"] is not None and r["k"] in beta:
                    delta[id(r)] = float(np.array([r["x"][f] for f in FEAT]) @ beta[r["k"]])
    else:
        by_ref = defaultdict(list)
        for r in rows: by_ref[r["ref"]].append(r)
        for ref in sorted(by_ref):
            t0 = ref - timedelta(days=backtest.DATA_LAG_DAYS)
            beta = fit([r for r in ok if r["wk"] <= t0], ridge)
            for r in by_ref[ref]:
                if r["x"] is not None and r["k"] in beta:
                    delta[id(r)] = float(np.array([r["x"][f] for f in FEAT]) @ beta[r["k"]])
    return delta

def score(delta, label):
    sc = [r for r in rows if r["scored"] and r["y"] is not None and r["x"] is not None]
    out = {"label": label}
    def brier_rows(sub):
        a = b = c = 0.0; n = 0
        for r in sub:
            d = delta.get(id(r), 0.0)
            for th in THR:
                y = r["y"] > th
                p0 = r["grid"][GRID.index(th)] if th in GRID else p_at(r, th, 0)
                p1 = min(model.P_CEIL, max(model.P_FLOOR, p_at(r, th, d)))
                base = min(model.P_CEIL, max(model.P_FLOOR, 1 - N.cdf((th - r["now"]) / r["sd_naive"])))
                a += (p0 - y) ** 2; b += (p1 - y) ** 2; c += (base - y) ** 2; n += 1
        return dict(skill_model=round(1 - a / c, 4), skill_model_ed=round(1 - b / c, 4), n=n)
    out["all"] = brier_rows(sc)
    out["by_season"] = {s: brier_rows([r for r in sc if r["season"] == s]) for s in sorted({r["season"] for r in sc})}
    out["by_horizon"] = {h: brier_rows([r for r in sc if r["horizon"] == h]) for h in range(4)}
    e0 = [r["y"] - r["p50"] for r in sc]; e1 = [r["y"] - r["p50"] - delta.get(id(r), 0) for r in sc]
    out["mae_pt"] = (round(100 * np.mean(np.abs(e0)), 3), round(100 * np.mean(np.abs(e1)), 3))
    out["median_err_pt"] = (round(100 * float(np.median(e0)), 3), round(100 * float(np.median(e1)), 3))
    out["inside80"] = (round(np.mean([r["p10"] <= r["y"] <= r["p90"] for r in sc]), 3),
                       round(np.mean([r["p10"] <= r["y"] - delta.get(id(r), 0) <= r["p90"] for r in sc]), 3))
    out["mean_abs_shift_pt"] = round(100 * np.mean([abs(delta.get(id(r), 0)) for r in sc]), 3)
    # 2-week headline ("at least" = lower bound of within-window chance)
    grp = defaultdict(list)
    for r in rows: grp[(r["geo"], r["ref"])].append(r)
    h0 = h1 = 0.0; n = 0
    for (geo, ref), rs in grp.items():
        idx = [r for r in rs if r["wk"] <= r["win_end"][2]]
        if not idx or any(r["y"] is None or not r["scored"] or r["x"] is None for r in idx): continue
        for th in THR:
            y = any(r["y"] > th for r in idx)
            lo0, _ = model.within_bounds([p_at(r, th, 0) for r in idx])
            lo1, _ = model.within_bounds([min(model.P_CEIL, max(model.P_FLOOR, p_at(r, th, delta.get(id(r), 0)))) for r in idx])
            h0 += (lo0 - y) ** 2; h1 += (lo1 - y) ** 2; n += 1
    out["brier_2wk_headline"] = (round(h0 / n, 5), round(h1 / n, 5), n)
    return out

ok = [r for r in rows if r["x"] is not None and r["y"] is not None and r["scored"]]
res = {"corr_resid_vs_feature": {k: {f: round(float(np.corrcoef([r["x"][f] for r in ok if r["k"] == k], [r["y"] - r["p50"] for r in ok if r["k"] == k])[0, 1]), 3) for f in FEAT} for k in range(1, 5)},
       "beta_all_data": {k: [round(float(b), 3) for b in v] for k, v in fit(ok, 0.0).items()}}
for scheme in ("expanding", "loso"):
    for ridge in (0.0, 1e-5, 1e-4):
        res[f"{scheme}_ridge{ridge}"] = score(shifts(scheme, ridge), f"{scheme} ridge {ridge}")
json.dump(res, open(sys.argv[3], "w"), indent=1, default=str)
print(json.dumps(res, indent=1, default=str))
