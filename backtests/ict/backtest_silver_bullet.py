"""ICT NY-AM Silver Bullet (+ optional SMT divergence) backtest on MNQ / MES 1-min bars.

Pure research: reads cached CSVs from fetch_fut_m1.py, places nothing.

Model (bearish shown; bullish is the mirror):
  Liquidity   buy-side levels = prior RTH high (PDH), overnight high (ONH), 09:30-10:00 high (ORH).
              PDH only counts if the overnight session did not already take it. ORH exists from 10:00.
  Sweep       price trades above a live level after 09:30. The running high since then = sweep peak.
  MSS         a 1-min CLOSE below the last confirmed 2-bar fractal low before the peak,
              on a bar inside 10:00-11:00 ET.
  Displace    some bar between peak and MSS has |body| >= DISP x ATR14 (1-min). DISP=0 disables.
  FVG         newest bearish 3-candle gap (low[i-2] > high[i]) formed after the peak, by MSS bar+1.
  Entry       sell limit at the FVG near edge ('edge') or its midpoint ('ce'), live until 11:00.
              Cancelled if price trades through the stop before filling (setup then re-arms).
  Stop        sweep peak + 1 tick.
  Target      'rr2' = 2R; 'liq' = nearest sell-side level (PDL/ONL/ORL/intraday low) >= 1R away
              (2R if none, capped at 5R).
  SMT         (optional) the OTHER index, up to the MSS bar, failed to take at least one of the
              same level types this one swept.
  Flat        16:00 ET at the 15:59 bar close. One filled trade per symbol per day.

Fill realism: limits need a 1-tick trade-through, stops slip 1 tick, a bar that touches both
stop and target counts as a stop, no target on the fill bar, $0.62/side commission.
"""
import itertools, os, sys
import numpy as np
import pandas as pd

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..')))
import ict_signals as ict  # noqa: E402  (the rules, shared with ICT-Silver-Bullet.py)

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, 'data')
TICK = ict.TICK
PV = {'MNQ': 2.0, 'MES': 5.0}
COMM = 0.62          # per side, per contract
IS_FRAC = 0.70


def load(sym):
    f = sorted(p for p in os.listdir(DATA) if p.startswith(f'{sym}_M1_'))[-1]
    return ict.prepare(pd.read_csv(os.path.join(DATA, f)))


def build_days(df):
    return ict.build_days(df, min_rth_bars=300)


def find_setups(D, other, disp, entry_mode, tgt_mode, use_smt):
    fill, _ = ict.scan(D, other, ict.Params(disp, entry_mode, tgt_mode, use_smt))
    return fill


def manage(D, tr, sym):
    h, l, c = D['h'], D['l'], D['c']
    sgn = -1 if tr['side'] == 'short' else 1
    e, sl, tp = tr['entry'], tr['stop'], tr['target']
    ex, why = None, None
    for t in range(tr['fill'], len(h)):
        if (sgn < 0 and h[t] >= sl) or (sgn > 0 and l[t] <= sl):
            ex, why = sl - sgn * TICK, 'stop'; break
        if t > tr['fill'] and ((sgn < 0 and l[t] <= tp - TICK) or (sgn > 0 and h[t] >= tp + TICK)):
            ex, why = tp, 'target'; break
    if ex is None: ex, why = c[-1] - sgn * TICK, 'flat1600'
    pts = sgn * (ex - e)
    return dict(tr, exit=ex, why=why, pts=pts, R=pts / tr['risk'],
                usd=pts * PV[sym] - 2 * COMM, risk_usd=tr['risk'] * PV[sym])


def run(days, disp, entry_mode, tgt_mode, use_smt):
    rows = []
    for sym, oth in (('MNQ', 'MES'), ('MES', 'MNQ')):
        for d, D in days[sym].items():
            tr = find_setups(D, days[oth].get(d), disp, entry_mode, tgt_mode, use_smt)
            if tr:
                r = manage(D, tr, sym); r.update(sym=sym, date=d, t_fill=int(D['m'][tr['fill']]))
                rows.append(r)
    return pd.DataFrame(rows)


def stats(t):
    if t is None or not len(t): return dict(n=0, win=np.nan, avgR=np.nan, usd=0.0, pf=np.nan, mdd=0.0)
    w = t.usd[t.usd > 0].sum(); ls = -t.usd[t.usd < 0].sum()
    eq = t.sort_values('date').usd.cumsum()
    return dict(n=len(t), win=round((t.R > 0).mean() * 100, 1), avgR=round(t.R.mean(), 3),
                usd=round(t.usd.sum(), 0), pf=round(w / ls, 2) if ls else np.inf,
                mdd=round((eq - eq.cummax()).min(), 0))


def main():
    days = {s: build_days(load(s)) for s in ('MNQ', 'MES')}
    all_d = sorted(set(days['MNQ']) & set(days['MES']))
    cut = all_d[int(len(all_d) * IS_FRAC)]
    print(f'days {len(all_d)}  {all_d[0]} .. {all_d[-1]}   IS < {cut} <= OOS')
    grid = list(itertools.product([0.0, 1.0, 1.5], ['edge', 'ce'], ['rr2', 'liq'], [True, False]))
    res, trades = [], {}
    for g in grid:
        t = run(days, *g)
        trades[g] = t
        isx = t[t.date < cut] if len(t) else t; oos = t[t.date >= cut] if len(t) else t
        row = dict(disp=g[0], entry=g[1], target=g[2], smt=g[3])
        for tag, part in (('IS', isx), ('OOS', oos), ('ALL', t)):
            row.update({f'{tag}_{k}': v for k, v in stats(part).items()})
        res.append(row)
        print({k: row[k] for k in ('disp', 'entry', 'target', 'smt', 'IS_n', 'IS_avgR', 'IS_usd',
                                    'OOS_n', 'OOS_avgR', 'OOS_usd')}, flush=True)
    res = pd.DataFrame(res)
    stamp = pd.Timestamp.now().strftime('%Y%m%d')
    res.to_csv(os.path.join(HERE, f'silver_bullet_{stamp}_grid.csv'), index=False)
    # pick on IS only (best IS avg R with >= 40 IS trades), report its OOS
    cand = res[res.IS_n >= 40].sort_values('IS_avgR', ascending=False)
    best = cand.iloc[0]
    g = (best.disp, best.entry, best.target, bool(best.smt))
    print('\nIS-selected:', g)
    print(best.to_string())
    bt = trades[g]
    bt.to_csv(os.path.join(HERE, f'silver_bullet_{stamp}_trades_selected.csv'), index=False)
    for sym in ('MNQ', 'MES'):
        for tag, part in (('IS', bt[bt.date < cut]), ('OOS', bt[bt.date >= cut])):
            print(sym, tag, stats(part[part.sym == sym]))
    bt['month'] = pd.to_datetime(bt.date).dt.to_period('M')
    print(bt.groupby('month').agg(n=('usd', 'size'), usd=('usd', 'sum'), avgR=('R', 'mean')).round(2))
    print(bt.why.value_counts())
    # SMT vs no-SMT, same other params, OOS
    g2 = (g[0], g[1], g[2], not g[3])
    print('\nSame params, smt flipped ->', g2, 'OOS', stats(trades[g2][trades[g2].date >= cut]),
          'ALL', stats(trades[g2]))


if __name__ == '__main__':
    main()
