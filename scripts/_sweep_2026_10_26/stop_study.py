"""Universe-wide event study: what happens after a stop-style trigger fires?

If names that just fell X% from their recent peak go on to beat SPY, a
trailing stop / cut-from-cost rule sells into short-term reversal.
Base = close on the trigger day (a 5-min synthetic stop sells near it).
Excess = name fwd return − SPY fwd return; baseline = same for ALL name-days.
t-stats clustered by date (events averaged per date first).
"""
import sys
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2]))  # repo root
import numpy as np, pandas as pd
from bot import quant

m = quant.model()
close = m["close"]
names = [t for t in quant.SCORED if t in close.columns]
px, spy = close[names], close["SPY"]
print("panel", px.index[0].date(), "→", px.index[-1].date(), "names", len(names))

def fwd(h, lag=0):
    a = px.shift(-lag); b = px.shift(-lag - h)
    sa, sb = spy.shift(-lag), spy.shift(-lag - h)
    return (b / a - 1).sub(sb / sa - 1, axis=0)

def clustered(ev: pd.DataFrame, f: pd.DataFrame):
    vals = f.where(ev).stack().dropna()
    if vals.empty:
        return None
    by_date = vals.groupby(level=0).mean().dropna()
    t = by_date.mean() / (by_date.std(ddof=1) / np.sqrt(len(by_date))) if len(by_date) > 2 else np.nan
    return dict(events=len(vals), dates=len(by_date), mean=round(vals.mean() * 100, 2),
                hit=round((vals > 0).mean(), 2), t_date=round(t, 2))

def cooldown(trig: pd.DataFrame, k=20) -> pd.DataFrame:
    """First trigger per name, then ignore that name for k sessions."""
    out = pd.DataFrame(False, index=trig.index, columns=trig.columns)
    for c in trig.columns:
        last = -10**9
        for i, v in enumerate(trig[c].to_numpy()):
            if v and i - last > k:
                out.iat[i, out.columns.get_loc(c)] = True
                last = i
    return out

valid = px.notna() & spy.notna().to_numpy()[:, None]
for h in (5, 10, 20):
    f = fwd(h)
    print(f"\n== horizon {h} sessions ==  baseline all name-days:", clustered(valid & f.notna(), f))
    for lb in (20, 60):
        peak = px.rolling(lb, min_periods=lb // 2).max()
        for trail in (0.07, 0.10, 0.14):
            trig = (px < peak * (1 - trail)) & (px.shift(1) >= peak.shift(1) * (1 - trail))  # first cross
            ev = cooldown(trig.fillna(False)) & f.notna()
            print(f"  drawdown ≥{trail:.0%} from {lb}d peak:", clustered(ev, f))
    for k, dd in ((10, 0.07), (10, 0.10), (20, 0.10)):
        r = px / px.shift(k) - 1
        trig = (r <= -dd) & (r.shift(1) > -dd)
        ev = cooldown(trig.fillna(False)) & f.notna()
        print(f"  fell ≥{dd:.0%} over {k}d:", clustered(ev, f))
# robustness: one-bar lag (sell at next close instead of trigger close)
f = fwd(10, lag=1)
peak = px.rolling(20, min_periods=10).max()
trig = (px < peak * 0.9) & (px.shift(1) >= peak.shift(1) * 0.9)
print("\nlag-1 10d, ≥10% from 20d peak:", clustered(cooldown(trig.fillna(False)) & f.notna(), f))
# split halves
for lo, hi in ((None, "2025-10-31"), ("2025-11-01", None)):
    f = fwd(10).loc[lo:hi]
    tr = trig.loc[lo:hi]
    print(f"half {lo}..{hi}:", clustered(cooldown(tr.fillna(False)) & f.notna(), f), "baseline", clustered(valid.loc[lo:hi] & f.notna(), f))
