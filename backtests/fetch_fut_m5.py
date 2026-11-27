"""Read-only: MNQ/MES 5-min TRADES bars from the paper Gateway (client 97), U6 + Z6 spliced
(back-adjusted at the roll), cached to backtests\data. Requests bars only; places NOTHING."""
import sys, threading, time, os
from datetime import datetime, timedelta, timezone
sys.path.insert(0, r'C:\TWS API\source\pythonclient')
from ibapi.client import EClient
from ibapi.wrapper import EWrapper
from ibapi.contract import Contract
import pandas as pd
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data')

class A(EWrapper, EClient):
    def __init__(s):
        EClient.__init__(s, s); s.rows = {}; s.done = {}; s.err = {}
    def historicalData(s, rid, b): s.rows.setdefault(rid, []).append(b)
    def historicalDataEnd(s, rid, a, b): s.done[rid] = True
    def error(s, rid, *a):
        if rid > 0: s.err[rid] = a[:2]; s.done[rid] = True

def con(sym, month):
    c = Contract(); c.symbol = sym; c.secType = 'FUT'; c.exchange = 'CME'; c.currency = 'USD'
    c.lastTradeDateOrContractMonth = month; c.includeExpired = True; return c

app = A(); app.connect('127.0.0.1', 4002, 97)
threading.Thread(target=app.run, daemon=True).start(); time.sleep(2)
rid = [100]
def pull(sym, month, start, end):
    out, t = [], end
    while t > start:
        rid[0] += 1; r = rid[0]
        app.reqHistoricalData(r, con(sym, month), t.strftime('%Y%m%d-%H:%M:%S'), '1 W', '5 mins',
                              'TRADES', 0, 2, False, [])
        for _ in range(120):
            if app.done.get(r): break
            time.sleep(0.5)
        if r in app.err: print(sym, month, t, 'ERR', app.err[r])
        bars = app.rows.get(r, [])
        out += [(int(b.date), b.open, b.high, b.low, b.close, float(b.volume)) for b in bars]
        print(sym, month, t.date(), len(bars), flush=True)
        t -= timedelta(days=7); time.sleep(2)
    df = pd.DataFrame(out, columns=['epoch', 'o', 'h', 'l', 'c', 'volume']).drop_duplicates('epoch')
    return df[(df.epoch >= start.timestamp()) & (df.epoch < end.timestamp())].sort_values('epoch')

now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
roll = datetime(2026, 9, 11, 21, 0, tzinfo=timezone.utc)      # 8 days before U6 expiry (bot RollDays=8)
start = datetime(2026, 6, 15, 0, 0, tzinfo=timezone.utc)      # U6 front after the M6 roll
for sym in ('MNQ', 'MES'):
    z = pull(sym, '202612', roll, now)
    u = pull(sym, '202609', start, roll + timedelta(hours=1))
    zc = z.iloc[0]; uc = u[u.epoch <= zc.epoch].iloc[-1]
    off = zc.o - uc.c                                       # back-adjust U6 onto Z6 prices
    u = u[u.epoch < zc.epoch].copy()
    for k in 'ohlc': u[k] = u[k] + off
    df = pd.concat([u, z]).reset_index(drop=True)
    p = os.path.join(OUT, f'{sym}_M5_{now:%Y%m%d}.csv')
    df.to_csv(p + '.tmp', index=False); os.replace(p + '.tmp', p)
    print(sym, 'bars', len(df), 'roll offset', round(off, 2), '->', p)
app.disconnect()
