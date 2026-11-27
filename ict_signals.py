"""ict_signals.py — the ICT NY-AM Silver Bullet + SMT rules, shared by the backtest
(backtests\\ict\\backtest_silver_bullet.py) and the live bot (ICT-Silver-Bullet.py), so both run
the SAME code. Pure functions on 1-minute bars; no IBKR, no orders.

Model (bearish shown; bullish is the mirror):
  Liquidity   buy-side levels = prior RTH high (PDH), overnight high (ONH), 09:30-10:00 high (ORH).
              PDH only counts if the overnight session did not already take it. ORH exists from 10:00.
  Sweep       price trades above a live level after 09:30. The running high since then = sweep peak.
  MSS         a 1-min CLOSE below the last confirmed 2-bar fractal low before the peak,
              on a bar inside 10:00-11:00 ET.
  Displace    some bar between peak and MSS has |body| >= disp x ATR14 (1-min). disp=0 disables.
  FVG         newest bearish 3-candle gap (low[i-2] > high[i]) formed after the peak, by MSS bar+1.
  Entry       sell limit at the FVG near edge ('edge') or its midpoint ('ce'), live until 11:00.
              Cancelled if price trades through the stop before filling (the setup then re-arms).
  Stop        sweep peak + 1 tick.
  Target      'rr2' = 2R; 'liq' = nearest sell-side level (PDL/ONL/ORL/intraday low) >= 1R away
              (2R if none, capped at 5R).
  SMT         (optional) the OTHER index, up to the MSS bar, failed to take at least one of the
              same level types this one swept.
"""
from dataclasses import dataclass

import numpy as np
import pandas as pd

TICK = 0.25                             # MNQ / MES; the default for Params.tick
RTH_OPEN, RTH_CLOSE = 570, 960          # 09:30, 16:00 ET (minutes)
WIN_OPEN, WIN_CLOSE = 600, 660          # Silver Bullet window 10:00-11:00 ET


@dataclass
class Params:
    disp: float = 1.0
    entry: str = 'edge'                  # edge | ce
    target: str = 'liq'                  # liq | rr2
    smt: bool = True
    tick: float = TICK                   # the contract's minTick (E-nano NES / NNQ = 0.5)


def prepare(df):
    """df with epoch,o,h,l,c (1-min, oldest first) -> + date (ET), mins (ET), atr (TR SMA14)."""
    df = df.reset_index(drop=True).copy()
    t = pd.to_datetime(df.epoch, unit='s', utc=True).dt.tz_convert('America/New_York')
    df['date'] = t.dt.date
    df['mins'] = t.dt.hour * 60 + t.dt.minute
    tr = np.maximum(df.h - df.l, np.maximum((df.h - df.c.shift()).abs(), (df.l - df.c.shift()).abs()))
    df['atr'] = tr.rolling(14).mean()
    return df


def day_context(df, d, min_rth_bars=1, min_on_bars=60):
    """The day dict for ET date d (RTH bars so far + PDH/PDL of the previous RTH session + ONH/ONL
    between them), or None if any part is missing. df from prepare()."""
    rth = (df.mins >= RTH_OPEN) & (df.mins < RTH_CLOSE)
    r = df[(df.date == d) & rth]
    if len(r) < min_rth_bars:
        return None
    prev_dates = df.loc[rth & (df.date < d), 'date']
    if prev_dates.empty:
        return None
    p = df[(df.date == prev_dates.iloc[-1]) & rth]
    on = df[(df.epoch > p.epoch.values[-1]) & (df.epoch < r.epoch.values[0])]
    if len(on) <= min_on_bars:
        return None
    return dict(m=r.mins.values, o=r.o.values, h=r.h.values, l=r.l.values, c=r.c.values,
                atr=r.atr.values, epoch=r.epoch.values, pdh=p.h.max(), pdl=p.l.min(),
                onh=on.h.max(), onl=on.l.min())


def build_days(df, min_rth_bars=300):
    """Every complete day (backtest). Half days (< min_rth_bars RTH bars) are skipped."""
    rth = (df.mins >= RTH_OPEN) & (df.mins < RTH_CLOSE)
    out = {}
    for d in sorted(df.loc[rth, 'date'].unique()):
        D = day_context(df, d, min_rth_bars=min_rth_bars)
        if D is not None:
            out[d] = D
    return out


def levels(D, side):
    """Live liquidity levels at 09:30 for the side that gets SWEPT ('hi' = buy-side)."""
    if side == 'hi':
        lv = {'ONH': D['onh']}
        if D['onh'] < D['pdh']: lv['PDH'] = D['pdh']
    else:
        lv = {'ONL': D['onl']}
        if D['onl'] > D['pdl']: lv['PDL'] = D['pdl']
    return lv


def or_level(D, side):
    k = D['m'] < WIN_OPEN
    return (D['h'][k].max() if side == 'hi' else D['l'][k].min())


def swept_names(D, side, upto):
    """Level names this symbol has traded through between 09:30 and bar index `upto` (incl.)."""
    lv = levels(D, side)
    out = set()
    if side == 'hi':
        mx = D['h'][:upto + 1].max()
        out |= {n for n, v in lv.items() if mx > v}
        post = D['h'][(D['m'] >= WIN_OPEN)[:upto + 1].nonzero()[0]] if upto >= 30 else []
        if len(post) and max(post) > or_level(D, 'hi'): out.add('ORH')
    else:
        mn = D['l'][:upto + 1].min()
        out |= {n for n, v in lv.items() if mn < v}
        post = D['l'][(D['m'] >= WIN_OPEN)[:upto + 1].nonzero()[0]] if upto >= 30 else []
        if len(post) and min(post) < or_level(D, 'lo'): out.add('ORL')
    return out


def fractal_before(x, peak, lowside):
    """Latest confirmed 2-bar fractal low (lowside) / high before index `peak`."""
    for j in range(peak - 1, 1, -1):
        if j + 2 >= len(x): continue
        if lowside:
            if x[j] < x[j-1] and x[j] < x[j-2] and x[j] <= x[j+1] and x[j] <= x[j+2]: return x[j]
        else:
            if x[j] > x[j-1] and x[j] > x[j-2] and x[j] >= x[j+1] and x[j] >= x[j+2]: return x[j]
    return None


def scan(D, other, p):
    """Replay 09:30-11:00 over the bars in D. Returns (fill, pending):
      fill    = the first order that filled (dict incl. 'fill' = bar index), or None
      pending = orders still working after the last bar (empty once something filled)
    Orders: {side, entry, stop, target, risk, live (first bar index it can fill on), mss, sweep}.
    On a PARTIAL day (live bot) only the bars so far are replayed, so `pending` is what the bot
    should be working right now."""
    m, o, h, l, c, atr = D['m'], D['o'], D['h'], D['l'], D['c'], D['atr']
    TICK = p.tick
    n_win = int(np.searchsorted(m, WIN_CLOSE))        # first bar >= 11:00
    lv_hi, lv_lo = levels(D, 'hi'), levels(D, 'lo')
    orders = []
    st = {s: dict(peak=None) for s in ('short', 'long')}
    for t in range(n_win):
        # 1) pending orders: fill / cancel
        for od in list(orders):
            if t < od['live']: continue
            if od['side'] == 'short':
                if h[t] >= od['stop']: orders.remove(od); st['short']['peak'] = t; continue
                if h[t] >= od['entry'] + TICK: return dict(od, fill=t), []
            else:
                if l[t] <= od['stop']: orders.remove(od); st['long']['peak'] = t; continue
                if l[t] <= od['entry'] - TICK: return dict(od, fill=t), []
        # 2) track sweeps
        live_hi = dict(lv_hi); live_lo = dict(lv_lo)
        if m[t] >= WIN_OPEN: live_hi['ORH'] = or_level(D, 'hi'); live_lo['ORL'] = or_level(D, 'lo')
        for side in ('short', 'long'):
            if any(od['side'] == side for od in orders): continue
            s = st[side]
            if side == 'short':
                if any(h[t] > v for v in live_hi.values()) and (s['peak'] is None or h[t] > h[s['peak']]):
                    s['peak'] = t
            else:
                if any(l[t] < v for v in live_lo.values()) and (s['peak'] is None or l[t] < l[s['peak']]):
                    s['peak'] = t
            pk = s['peak']
            if pk is None or t <= pk or m[t] < WIN_OPEN or s.get('used') == pk: continue
            # 3) MSS
            if side == 'short':
                ref = fractal_before(l, pk, True)
                if ref is None or c[t] >= ref: continue
            else:
                ref = fractal_before(h, pk, False)
                if ref is None or c[t] <= ref: continue
            if p.disp > 0:
                bodies = np.abs(c[pk:t+1] - o[pk:t+1]); a = atr[t]
                if not (a > 0 and bodies.max() >= p.disp * a): s['used'] = pk; continue
            mine = swept_names(D, 'hi' if side == 'short' else 'lo', t)
            if p.smt:
                if other is None: s['used'] = pk; continue
                k = int(np.searchsorted(other['m'], m[t], side='right')) - 1
                theirs = swept_names(other, 'hi' if side == 'short' else 'lo', k) if k >= 0 else set()
                if not (mine - theirs): s['used'] = pk; continue
            # 4) FVG formed after the peak, by MSS bar (+1 if needed)
            gap, dec = None, t
            for dec in (t, t + 1):
                if dec >= len(h): break
                for i in range(dec, pk + 1, -1):
                    if side == 'short' and l[i-2] > h[i]: gap = (h[i], l[i-2]); break
                    if side == 'long' and h[i-2] < l[i]: gap = (h[i-2], l[i]); break
                if gap: break
            if not gap: s['used'] = pk; continue
            near = gap[0] if side == 'short' else gap[1]
            entry = near if p.entry == 'edge' else round((gap[0] + gap[1]) / 2 / TICK) * TICK
            stop = h[pk] + TICK if side == 'short' else l[pk] - TICK
            risk = abs(stop - entry)
            if risk < 2 * TICK: s['used'] = pk; continue
            sgn = -1 if side == 'short' else 1
            target = entry + sgn * 2 * risk
            if p.target == 'liq':
                pool = list((live_lo if side == 'short' else live_hi).values())
                pool.append(l[:dec+1].min() if side == 'short' else h[:dec+1].max())
                dists = sorted(sgn * (v - entry) for v in pool if sgn * (v - entry) >= risk)
                if dists: target = entry + sgn * min(dists[0], 5 * risk)
            s['used'] = pk
            orders.append(dict(side=side, entry=float(entry), stop=float(stop), target=float(target),
                               risk=float(risk), live=dec + 1, mss=t, sweep=sorted(mine),
                               fvg=(float(gap[0]), float(gap[1]))))
    return None, orders
