"""Read-only probe: does the Gateway serve 1-min bars for 1 W on an expired MNQ contract? Places nothing."""
import sys, threading, time
sys.path.insert(0, r'C:\TWS API\source\pythonclient')
from ibapi.client import EClient
from ibapi.wrapper import EWrapper
from ibapi.contract import Contract
class A(EWrapper, EClient):
    def __init__(s): EClient.__init__(s, s); s.rows={}; s.done={}; s.err={}
    def historicalData(s, r, b): s.rows.setdefault(r, []).append(b)
    def historicalDataEnd(s, r, a, b): s.done[r]=True
    def error(s, r, *a):
        if r > 0: s.err[r]=a[:2]; s.done[r]=True
app=A(); app.connect('127.0.0.1', 4002, 96); threading.Thread(target=app.run, daemon=True).start(); time.sleep(2)
for r,(m,end,dur) in enumerate([('202512','20251205-21:00:00','1 W'),('202512','20251205-21:00:00','1 D'),('202603','20260306-21:00:00','1 W')],1):
    c=Contract(); c.symbol='MNQ'; c.secType='FUT'; c.exchange='CME'; c.currency='USD'; c.lastTradeDateOrContractMonth=m; c.includeExpired=True
    app.reqHistoricalData(r, c, end, dur, '1 min', 'TRADES', 0, 2, False, [])
    for _ in range(120):
        if app.done.get(r): break
        time.sleep(0.5)
    b=app.rows.get(r,[]); print(m, dur, len(b), app.err.get(r), (b[0].date, b[-1].date) if b else '')
app.disconnect()
