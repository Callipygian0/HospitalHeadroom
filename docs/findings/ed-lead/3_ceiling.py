import pickle, sys, numpy as np
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[3] / "pipeline"))
from surge import store
D = pickle.load(open(sys.argv[1], "rb")); con = store.connect()
H = {(g, w): (f, c, r, b) for g, w, f, c, r, b in con.execute(f"""
  SELECT geo, target_week, max(value) FILTER (metric='flu_inpatients'), max(value) FILTER (metric='covid_inpatients'),
         max(value) FILTER (metric='rsv_inpatients'), max(value) FILTER (metric='inpatient_beds')
  FROM ({store.as_of_sql(source='nhsn')}) GROUP BY 1,2""").fetchall()}
def sh(g, w, i):
    h = H.get((g, w)); return None if not h or not h[3] else (h[i] or 0) / h[3]
for k in (1, 2, 3, 4):
    X, y = [], []
    for r in D["rows"]:
        if r["k"] != k or r["y"] is None or not r["scored"]: continue
        a = [sh(r["geo"], r["wk"], i) for i in range(3)]; b = [sh(r["geo"], r["t0"], i) for i in range(3)]
        if None in a or None in b: continue
        X.append([a[0] - b[0], (a[1] + a[2]) - (b[1] + b[2])]); y.append(r["y"] - r["p50"])
    X, y = np.array(X), np.array(y); beta = np.linalg.lstsq(X, y, rcond=None)[0]
    print(f"k={k} n={len(y)} oracle R2 of model error from actual change in flu / COVID+RSV bed share: "
          f"{1 - np.var(y - X @ beta) / np.var(y):.3f}  (flu only {1 - np.var(y - X[:, :1] @ np.linalg.lstsq(X[:, :1], y, rcond=None)[0]) / np.var(y):.3f})")
