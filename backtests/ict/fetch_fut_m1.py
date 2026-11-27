"""Read-only: MNQ/MES 1-min TRADES bars, Z5 -> Z6 spliced at the bot's roll (8 days before expiry),
back-adjusted additively onto the current contract. Requests bars only; places NOTHING. Client 96."""
import sys, threading, time, os
from datetime import datetime, timedelta, timezone
sys.path.insert(0, r'C:\TWS API\source\pythonclient')
from ibapi.client import EClient
from ibapi.wrapper import EWrapper
from ibapi.contract import Contract
import pandas as pd
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data'); os.makedirs(OUT, exist_ok=True)

class A(EWrapper, EClient):
    def __init__(s): EClient.__init__(s, s); s.rows = {}; s.done = {}; s.err = {}
    def historicalData(s, r, b): s.rows.setdefault(r, []).append(b)
    def historicalDataEnd(s, r, a, b): s.done[r] = True
    def error(s, r, *a):
        if r > 0: s.err[r] = a[:2]; s.done[r] = True

def con(sym, month):
    c = Contract(); c.symbol = sym; c.secType = 'FUT'; c.exchange = 'CME'; c.currency = 'USD'
    c.lastTradeDateOrContractMonth = month; c.includeExpired = True; return c

app = A(); app.connect('127.0.0.1', 4002, 96)
threading.Thread(target=app.run, daemon=True).start(); time.sleep(2)
rid = [100]
def pull(sym, month, start, end):
    out, t = [], end
    while t > start:
        rid[0] += 1; r = rid[0]
        app.reqHistoricalData(r, con(sym, month), t.strftime('%Y%m%d-%H:%M:%S'), '1 W', '1 min', 'TRADES', 0, 2, False, [])
        for _ in range(240):
            if app.done.get(r): break
            time.sleep(0.5)
        if r in app.err: print(sym, month, t, 'ERR', app.err[r], flush=True)
        bars = app.rows.get(r, [])
        out += [(int(b.date), b.open, b.high, b.low, b.close, float(b.volume)) for b in bars]
        print(sym, month, t.date(), len(bars), flush=True)
        t -= timedelta(days=7); time.sleep(3)
    df = pd.DataFrame(out, columns=['epoch', 'o', 'h', 'l', 'c', 'volume']).drop_duplicates('epoch')
    return df[(df.epoch >= start.timestamp()) & (df.epoch < end.timestamp())].sort_values('epoch')

U = timezone.utc
now = datetime.now(U).replace(second=0, microsecond=0)
# (contract, front from, front until) -- roll 8 days before 3rd-Friday expiry, 21:00 UTC
legs = [('202512', datetime(2025, 11, 17, tzinfo=U), datetime(2025, 12, 11, 21, tzinfo=U)),
        ('202603', datetime(2025, 12, 11, 21, tzinfo=U), datetime(2026, 3, 12, 21, tzinfo=U)),
        ('202606', datetime(2026, 3, 12, 21, tzinfo=U), datetime(2026, 6, 11, 21, tzinfo=U)),
        ('202609', datetime(2026, 6, 11, 21, tzinfo=U), datetime(2026, 9, 10, 21, tzinfo=U)),
        ('202612', datetime(2026, 9, 10, 21, tzinfo=U), now)]
for sym in ('MNQ', 'MES'):
    parts = [pull(sym, m, a, b).assign(contract=m) for m, a, b in legs]
    # back-adjust: walk from newest leg backwards, shift older leg by (new open - old close) at the splice
    for i in range(len(parts) - 2, -1, -1):
        new, old = parts[i + 1], parts[i]
        off = new.iloc[0].o - old.iloc[-1].c
        for k in 'ohlc': parts[i][k] = old[k] + off
        print(sym, legs[i][0], '->', legs[i + 1][0], 'offset', round(off, 2), flush=True)
    df = pd.concat(parts).reset_index(drop=True)
    p = os.path.join(OUT, f'{sym}_M1_{now:%Y%m%d}.csv')
    df.to_csv(p + '.tmp', index=False); os.replace(p + '.tmp', p)
    print(sym, 'bars', len(df), '->', p, flush=True)
app.disconnect()
