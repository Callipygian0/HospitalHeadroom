"""Replays backtest.run for the live default (M1, dynamic stay, seasonal calendar) and keeps, per
state-round-week, P(occupancy > x) on a fine grid so any later shift of the forecast can be scored."""
import pickle, sys, time
from datetime import timedelta
from surge import store, forecasts, backtest, model, config
GRID = [round(0.55 + 0.005 * i, 3) for i in range(111)]  # 0.55 .. 1.10
con = store.connect(); forecasts.load_into(con)
con.execute("CREATE OR REPLACE TEMP TABLE obs_all AS SELECT * FROM obs WHERE source = 'nhsn'")
con.execute("ALTER TABLE obs RENAME TO obs_store")
truth = {(g, w): o for g, w, o in con.execute(backtest._truth_sql()).fetchall()}
newest = con.execute("SELECT max(target_week) FROM obs_all").fetchone()[0]
last_truth = newest - timedelta(days=backtest.MATURE_DAYS)
rounds = [r[0] for r in con.execute("SELECT DISTINCT reference_date FROM fc WHERE source='flusight' ORDER BY 1").fetchall()]
rows = []; t = time.time()
for ref in rounds:
    t0 = ref - timedelta(days=backtest.DATA_LAG_DAYS)
    if backtest._in_gap(t0) or backtest._in_gap(t0 - timedelta(days=7 * model.CAPACITY_LAG_WEEKS)) or ref > last_truth:
        continue
    con.execute("CREATE OR REPLACE TEMP VIEW obs AS SELECT source, metric, geo, target_week, DATE '1900-01-01' AS issue_date, "
                f"value, snapshot_id FROM obs_all WHERE target_week <= DATE '{t0}'")
    sig = {r[0]: r[1:] for r in con.execute(backtest._total_sigma_sql(t0)).fetchall()}
    out = model.outlook(con, as_of=ref)
    for geo in config.STATES:
        s = out.get(geo)
        if not s or not s.weeks or s.occupancy_now is None or s.observed_week != t0:
            continue
        g = [s.p_exceed(x) for x in GRID]
        p10, p50, p90 = s.band(0.1), s.band(0.5), s.band(0.9)
        for i, wk in enumerate(s.weeks):
            k = (wk - t0).days // 7
            sd = (sig.get(geo) or (None,) * 4)[min(k, 4) - 1] or 0.02
            rows.append(dict(geo=geo, ref=ref, t0=t0, wk=wk, k=k, horizon=(wk - ref).days // 7,
                             y=truth.get((geo, wk)), scored=wk <= last_truth and not backtest._in_gap(wk),
                             now=s.occupancy_now, sd_naive=max(sd, model.SIGMA_FLOOR),
                             p10=p10[i], p50=p50[i], p90=p90[i], grid=[gg[i] for gg in g],
                             win_end={n: s.window_end(n) for n in model.WINDOWS}))
    print(ref, len(rows), round(time.time() - t), flush=True)
pickle.dump(dict(rows=rows, grid=GRID, last_truth=last_truth), open(sys.argv[1], "wb"))
