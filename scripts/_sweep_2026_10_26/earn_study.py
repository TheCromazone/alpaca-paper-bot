"""Does buying k sessions before an earnings reaction day and holding through
it earn anything vs SPY on our universe? Compared with the same-length hold
for the same names away from earnings (control)."""
import sys
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2]))  # repo root
import numpy as np, pandas as pd
from bot import quant

close, reports, _ = quant._load()
names = [t for t in quant.SCORED if t in close.columns]
spy, idx = close["SPY"], close.index
print("reports", len(reports), "in panel names", sum(1 for t, *_ in reports if t in names))

def tstat(s):
    s = pd.Series(s).dropna()
    return round(s.mean() / (s.std(ddof=1) / np.sqrt(len(s))), 2) if len(s) > 2 else None

rows = []
# One row per (ticker, report day): the calendar holds a few duplicates.
reports = sorted({(t, d): (t, d, tod) for t, d, tod in reports}.values())
for tk, day, tod in reports:
    if tk not in names:
        continue
    pos = idx.searchsorted(day)
    if pos >= len(idx):
        continue  # upcoming
    if idx[pos] == day and "pre" not in (tod or "").lower() and (tod or "").lower() != "bmo":
        pos += 1  # after-close / unknown → reaction next session
    r = pos
    if r + 5 >= len(idx) or r - 6 < 0:
        continue
    p = close[tk]
    for k in (3, 5):
        for h in (0, 5):
            a, b = r - k, r + h
            ex = (p.iloc[b] / p.iloc[a] - 1) - (spy.iloc[b] / spy.iloc[a] - 1)
            rows.append(dict(tk=tk, r=idx[r], k=k, h=h, ex=ex,
                             gap=(p.iloc[r] / p.iloc[r - 1] - 1) - (spy.iloc[r] / spy.iloc[r - 1] - 1)))
ev = pd.DataFrame(rows).dropna()
print("events", ev.groupby(["k", "h"]).size().to_dict())
for (k, h), g in ev.groupby(["k", "h"]):
    bd = g.groupby("r").ex.mean()
    print(f"buy {k} sessions before reaction, sell {h} after: n={len(g)} mean={g.ex.mean()*100:.2f}% "
          f"median={g.ex.median()*100:.2f}% sd={g.ex.std()*100:.1f}% hit={(g.ex>0).mean():.2f} "
          f"t={tstat(g.ex)} t_date={tstat(bd)} p5={g.ex.quantile(.05)*100:.1f}% p95={g.ex.quantile(.95)*100:.1f}%")
g = ev[(ev.k == 3) & (ev.h == 0)]
print("reaction-day abnormal gap: mean", round(g.gap.mean()*100, 2), "abs mean", round(g.gap.abs().mean()*100, 2),
      "sd", round(g.gap.std()*100, 2), "share |gap|>5%", round((g.gap.abs() > .05).mean(), 2))

# control: same names, (k+h)-session holds that contain no reaction day
rng = np.random.default_rng(0)
cal_start = int(idx.searchsorted(min(d for _, d, _ in reports)))
react = {(tk, r) for tk, r in zip(ev.tk, ev.r)}
rset = {}
for tk, r in react:
    rset.setdefault(tk, set()).add(idx.get_loc(r))
ctrl = {(3, 0): [], (3, 5): [], (5, 0): [], (5, 5): []}
for tk in set(ev.tk):
    p = close[tk]
    for _ in range(60):
        # only where the calendar has coverage, so a control never hides a print
        a = int(rng.integers(cal_start, len(idx) - 12))
        for (k, h) in ctrl:
            b = a + k + h
            if any(a < x <= b for x in rset.get(tk, ())):
                continue
            ex = (p.iloc[b] / p.iloc[a] - 1) - (spy.iloc[b] / spy.iloc[a] - 1)
            if np.isfinite(ex):
                ctrl[(k, h)].append(ex)
for kh, v in ctrl.items():
    v = pd.Series(v)
    print(f"control no-earnings hold {kh}: n={len(v)} mean={v.mean()*100:.2f}% sd={v.std()*100:.1f}% p5={v.quantile(.05)*100:.1f}%")
