"""Silver Bullet (selected variant) with the IBKR bots' DOLLAR trail added. Research only.
Trail rule (dollar_trail.py): once MFE >= arm $, a trail of dist $ behind the best price joins
the hard stop and target; first to fill wins. 1-min bars, conservative: the stop/trail level
from the previous bars is checked first, then MFE/trail updated with this bar."""
import os, sys
import numpy as np, pandas as pd
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.abspath(os.path.join(HERE, '..', '..')))
import ict_signals as ict
TICK, PV, COMM = ict.TICK, {'MNQ': 2.0, 'MES': 5.0}, 0.62
P = ict.Params(1.0, 'edge', 'liq', True)

def load(sym):
    f = sorted(p for p in os.listdir(os.path.join(HERE, 'data')) if p.startswith(f'{sym}_M1_'))[-1]
    return ict.build_days(ict.prepare(pd.read_csv(os.path.join(HERE, 'data', f))), 300)

def manage(D, tr, sym, arm, dist, use_tp=True):
    h, l, c = D['h'], D['l'], D['c']; sgn = -1 if tr['side'] == 'short' else 1
    e, sl, tp = tr['entry'], tr['stop'], tr['target']
    best, trail = e, None
    for t in range(tr['fill'], len(h)):
        stop_lv = sl if trail is None else (max(sl, trail) if sgn > 0 else min(sl, trail))
        if (sgn < 0 and h[t] >= stop_lv) or (sgn > 0 and l[t] <= stop_lv):
            why = 'stop' if trail is None or stop_lv == sl else 'trail'
            ex = stop_lv - sgn * TICK; break
        if use_tp and t > tr['fill'] and ((sgn < 0 and l[t] <= tp - TICK) or (sgn > 0 and h[t] >= tp + TICK)):
            ex, why = tp, 'target'; break
        if arm is not None:
            best = max(best, h[t]) if sgn > 0 else min(best, l[t])
            if sgn * (best - e) * PV[sym] >= arm:
                trail = best - sgn * dist / PV[sym]
    else:
        ex, why = c[-1] - sgn * TICK, 'flat1600'
    pts = sgn * (ex - e)
    return dict(sym=sym, why=why, R=pts / tr['risk'], usd=pts * PV[sym] - 2 * COMM)

days = {s: load(s) for s in ('MNQ', 'MES')}
cut = sorted(set(days['MNQ']) & set(days['MES']))
cut = cut[int(len(cut) * 0.7)]
fills = []
for sym, oth in (('MNQ', 'MES'), ('MES', 'MNQ')):
    for d, D in days[sym].items():
        f, _ = ict.scan(D, days[oth].get(d), P)
        if f: fills.append((sym, d, D, f))
print('trades', len(fills))
variants = [('no trail (current)', None, None, None, None, True),
            ('$200/$100 both, TP kept', 200, 100, 200, 100, True),
            ('MNQ $200/$100, MES $100/$50, TP kept', 200, 100, 100, 50, True),
            ('$200/$100 both, NO TP', 200, 100, 200, 100, False),
            ('MNQ $200/$100, MES $100/$50, NO TP', 200, 100, 100, 50, False),
            ('$100/$50 both, TP kept', 100, 50, 100, 50, True)]
rows = []
for name, a1, d1, a2, d2, tp in variants:
    r = pd.DataFrame([dict(manage(D, f, sym, *( (a1, d1) if sym == 'MNQ' else (a2, d2)), use_tp=tp), date=d)
                      for sym, d, D, f in fills])
    eq = r.sort_values('date').usd.cumsum()
    w, ls = r.usd[r.usd > 0].sum(), -r.usd[r.usd < 0].sum()
    rows.append(dict(variant=name, usd=round(r.usd.sum()), MNQ=round(r[r.sym == 'MNQ'].usd.sum()),
                     MES=round(r[r.sym == 'MES'].usd.sum()), OOS=round(r[r.date >= cut].usd.sum()),
                     avgR=round(r.R.mean(), 3), pf=round(w / ls, 2), mdd=round((eq - eq.cummax()).min()),
                     trail_exits=int((r.why == 'trail').sum()), tp_exits=int((r.why == 'target').sum())))
print(pd.DataFrame(rows).to_string(index=False))
