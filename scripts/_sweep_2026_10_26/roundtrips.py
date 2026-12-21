"""FIFO round-trip attribution of filled trades, with SPY-relative excess and earnings-in-hold flag."""
import sqlite3, sys
from collections import defaultdict, deque
import pandas as pd

DB = sys.argv[1] if len(sys.argv) > 1 else "data/trading.db"
c = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
# Filled rows only: 332 Apr 20 – May 7 rows (retired quant era) never left
# 'submitted'; counting them adds phantom lots. Prices are submission quotes.
STATUSES = "('filled','partially_filled','submitted')" if "--with-submitted" in sys.argv else "('filled','partially_filled')"
sys.argv = [a for a in sys.argv if a != "--with-submitted"]
t = pd.read_sql(f"select * from trades where dry_run=0 and status in {STATUSES} and price is not null order by coalesce(filled_at,submitted_at), id", c)
t["when"] = pd.to_datetime(t.filled_at.fillna(t.submitted_at))
t["sleeve"] = t.sleeve.fillna("llm")
px = pd.read_sql("select ticker,trade_date,close from price_history", c)
px["d"] = pd.to_datetime(px.trade_date.str[:10])
px = px.pivot_table(index="d", columns="ticker", values="close").sort_index().ffill()
earn = pd.read_sql("select ticker,report_date from earnings_calendar", c)
earn["d"] = pd.to_datetime(earn.report_date.str[:10])
hist = pd.read_sql("select ticker,quarter from earnings_history", c)
pos = pd.read_sql("select ticker,qty,market_price from positions", c).set_index("ticker")

def close_on(tk, d):
    s = px[tk].loc[:d] if tk in px else None
    return None if s is None or s.dropna().empty else s.dropna().iloc[-1]

lots = defaultdict(deque)
rows = []
unmatched = []
for r in t.itertuples():
    if r.side == "buy":
        lots[r.ticker].append([r.qty, r.price, r.when, r.sleeve])
        continue
    q = r.qty
    while q > 1e-9 and lots[r.ticker]:
        lot = lots[r.ticker][0]
        m = min(q, lot[0])
        rows.append(dict(ticker=r.ticker, qty=m, buy=lot[1], sell=r.price, opened=lot[2], closed=r.when,
                         entry=lot[3], exit=r.sleeve, open_=False))
        lot[0] -= m; q -= m
        if lot[0] <= 1e-9:
            lots[r.ticker].popleft()
    if q > 1e-6:
        unmatched.append((r.ticker, round(q, 4), str(r.when)[:10]))
for tk, dq in lots.items():
    for lot in dq:
        if lot[0] > 1e-6 and tk in pos.index:
            rows.append(dict(ticker=tk, qty=lot[0], buy=lot[1], sell=pos.loc[tk, "market_price"], opened=lot[2],
                             closed=pd.Timestamp("2026-10-26 20:00"), entry=lot[3], exit="open", open_=True))

rt = pd.DataFrame(rows)
rt["pnl"] = (rt.sell - rt.buy) * rt.qty
rt["ret"] = rt.sell / rt.buy - 1
def spy_ret(o, cl):
    a, b = close_on("SPY", o.normalize() - pd.Timedelta(days=1)), close_on("SPY", cl.normalize())
    return (b / a - 1) if a and b else float("nan")
rt["spy"] = [spy_ret(o, cl) for o, cl in zip(rt.opened, rt.closed)]
rt["xsr"] = rt.ret - rt.spy
rt["xs_usd"] = rt.xsr * rt.buy * rt.qty
rt["days"] = (rt.closed - rt.opened).dt.days
def earn_in(tk, o, cl):
    e = earn[(earn.ticker == tk) & (earn.d >= o.normalize()) & (earn.d <= cl.normalize())]
    return not e.empty
rt["earn_in_hold"] = [earn_in(*x) for x in zip(rt.ticker, rt.opened, rt.closed)]
rt.to_csv(sys.argv[2] if len(sys.argv) > 2 else "roundtrips.csv", index=False)

pd.set_option("display.width", 250)
print("lots", len(rt), "open", rt.open_.sum(), "unmatched sells", len(unmatched), unmatched[-8:])
W = pd.Timestamp(sys.argv[3]) if len(sys.argv) > 3 else None
if W is not None:
    w = rt[rt.closed >= W].copy()
    base = [close_on(tk, W) if o < W else b for tk, o, b in zip(w.ticker, w.opened, w.buy)]
    w["wpnl"] = (w.sell - pd.Series(base, index=w.index)) * w.qty
    print("window", W.date(), "P/L by entry sleeve:", w.groupby("entry").wpnl.sum().round(0).to_dict(), "total", round(w.wpnl.sum()), "by ticker worst:", w.groupby("ticker").wpnl.sum().sort_values().head(12).round(0).to_dict(), "best:", w.groupby("ticker").wpnl.sum().sort_values().tail(6).round(0).to_dict())
rt["month"] = rt.closed.dt.to_period("M")
print("\n== by entry sleeve ==")
print(rt.groupby("entry").agg(n=("pnl", "size"), pnl=("pnl", "sum"), xs_usd=("xs_usd", "sum"), win=("ret", lambda s: (s > 0).mean())).round(2))
print("\n== by exit ==")
print(rt.groupby("exit").agg(n=("pnl", "size"), pnl=("pnl", "sum"), avg_ret=("ret", "mean"), xs_usd=("xs_usd", "sum")).round(3))
print("\n== llm entries by close month ==")
x = rt[rt.entry == "llm"]
print(x.groupby("month").agg(n=("pnl", "size"), pnl=("pnl", "sum"), xs_usd=("xs_usd", "sum"), avg_xs=("xsr", "mean")).round(3))
print("\n== llm entries: earnings inside holding window? ==")
print(x.groupby("earn_in_hold").agg(n=("pnl", "size"), pnl=("pnl", "sum"), avg_ret=("ret", "mean"), avg_xs=("xsr", "mean"), med_xs=("xsr", "median"), xs_usd=("xs_usd", "sum")).round(4))
print("\n== worst 15 llm round trips ==")
print(x.sort_values("pnl").head(15)[["ticker", "opened", "closed", "days", "ret", "xsr", "pnl", "exit", "earn_in_hold"]].round(3).to_string())
print("\n== best 10 ==")
print(x.sort_values("pnl").tail(10)[["ticker", "opened", "closed", "days", "ret", "xsr", "pnl", "exit", "earn_in_hold"]].round(3).to_string())
