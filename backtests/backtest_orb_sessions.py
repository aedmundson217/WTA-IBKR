"""ORB backtest on MNQ / MES with the bots' LIVE dollar trail (2026-11-17).
Signals come from the bots' own code: ORB-Botv2-IBKR.orbv2_frame (ORB-Botv3) and
ORB-Bot-IBKR.orb_frame (ORB-Bot2), on IBKR 5-min TRADES bars (back-adjusted U6+Z6, 06-15..11-17).
Exits are run on 5-min bars, the way the bots run live: the hard stop and target stay working,
and once open profit reaches the arm amount an IBKR TRAIL follows the best price by the trail
amount. Per bar the stop is checked first; a gap fills at the open.
Entry = the open of the bar after the signal bar + half a tick; exits pay half a tick too; $1.50
round trip per contract. 1 contract each, MNQ and MES run independently.
Variants:
  v3-ASIA     ORB-Botv3, Session.ASIA = 19:00 03:00 08:00 only (ORB_Botv2 OANDA's design)
  v3-current  ORB-Botv3 as configured now (NY + LDN)
  v3-ALL      ASIA + LDN + NY together
  ORB-Bot2    ORB-Bot-IBKR Pine ORB, 1xATR stop, NY, 16:00 flatten
Dollar trails: v3 MNQ $400/$150, MES $100/$50; ORB-Bot2 MNQ $200/$100, MES $100/$50."""
import sys, os, configparser, importlib.util
from datetime import datetime
import numpy as np, pandas as pd
HERE = os.path.dirname(os.path.abspath(__file__))
IBKR = os.path.dirname(HERE)
sys.path[:0] = [IBKR, r'C:\Projects\AI-Trading\WTA-Oanda']
os.chdir(IBKR)


def load_mod(name, fn):
    sp = importlib.util.spec_from_file_location(name, os.path.join(IBKR, fn))
    m = importlib.util.module_from_spec(sp); sys.modules[name] = m; sp.loader.exec_module(m)
    return m


v2 = load_mod('orb_botv2_ibkr', 'ORB-Botv2-IBKR.py')
orb1 = sys.modules['orb_bot_ibkr']
import dollar_trail as dt

MULT = {'MNQ': 2.0, 'MES': 5.0}; TICK = 0.25; COMM = 1.50
STAMP = sys.argv[1] if len(sys.argv) > 1 else '20261117'


def cfg_of(files, sessions=None):
    c = configparser.ConfigParser(inline_comment_prefixes=(';', '#'))
    c.optionxform = str
    c.read([os.path.join(IBKR, f) for f in files], encoding='utf-8')
    if sessions is not None:
        for k in [k for k in c['ORBv2'] if k.startswith('Session.')]:
            c.remove_option('ORBv2', k)
        for lab, v in sessions.items():
            c.set('ORBv2', f'Session.{lab}', v)
    return c


def bars(sym):
    d = pd.read_csv(os.path.join(HERE, 'data', f'{sym}_M5_{STAMP}.csv'))
    return [{'time': datetime.fromtimestamp(int(e)), 'open': o, 'high': h, 'low': l, 'close': c,
             'volume': v, 'complete': True} for e, o, h, l, c, v in
            zip(d.epoch, d.o, d.h, d.l, d.c, d.volume)]


def entries_v3(df, s):
    """(bar position, dir, stop, target, session) per the v2 rules: first break per session key."""
    tpk = s.take_profit_level if s.take_profit_level in ('tp1', 'tp2', 'tp3') else None
    out, counts = [], {}
    nb, ns = df['new_buy'].to_numpy(), df['new_sell'].to_numpy()
    for p in np.flatnonzero(nb | ns):
        r = df.iloc[p]
        key = r['session_key']
        if counts.get(key, 0) >= s.max_entries_per_session or r['tod'] + 5 > s.flat_min:
            continue
        counts[key] = counts.get(key, 0) + 1
        out.append((p, 'LONG' if nb[p] else 'SHORT', float(r['stop']),
                    float(r[tpk]) if tpk else None, r['session'], 'fixed'))
    return out


def entries_orb1(df, s):
    """ORB-Bot-IBKR: long_sig / short_sig, MaxEntriesPerDay, stop 1xATR off the fill (no target)."""
    out = []
    ls, ss = df['long_sig'].to_numpy(), df['short_sig'].to_numpy()
    for p in np.flatnonzero(ls | ss):
        r = df.iloc[p]
        out.append((p, 'LONG' if ls[p] else 'SHORT', float(s.stop_mult * r['atr']), None, 'NY', 'atr'))
    return out


def simulate(sym, df, ents, flat_min, rule, max_per_day=None):
    """Bar-by-bar on df (5-min). One position at a time; an entry signal while in a trade is skipped
    (the bots are flat-only). rule = (arm $, trail $) on 1 contract."""
    arm, dist = rule[0] / MULT[sym], rule[1] / MULT[sym]
    O, H, L, C = (df[k].to_numpy(dtype=float) for k in ('Open', 'High', 'Low', 'Close'))
    tod, day, et = df['tod'].to_numpy(), df['day'].to_numpy(), df['et']
    trades, busy_until, per_day = [], -1, {}
    for p, d, stop, tgt, sess, kind in ents:
        q = p + 1
        if q >= len(df) or p <= busy_until or day[q] != day[p]:
            continue
        if max_per_day is not None:
            if per_day.get(day[p], 0) >= max_per_day:
                continue
            per_day[day[p]] = per_day.get(day[p], 0) + 1
        lg = d == 'LONG'
        entry = O[q] + (TICK / 2 if lg else -TICK / 2)
        if kind == 'atr':
            stop = entry - stop if lg else entry + stop
        if (lg and entry <= stop) or (not lg and entry >= stop):
            continue                                   # gapped through the stop before the fill
        S, best, armed, reason, px = stop, 0.0, False, None, None
        i = q
        while i < len(df):
            if day[i] != day[q] or tod[i] + 5 > flat_min:
                px, reason = C[i - 1] if day[i] != day[q] else C[i], 'EOD'
                break
            o, h, l, c = O[i], H[i], L[i], C[i]
            if lg:
                if l <= S: px, reason = min(o, S), 'trail' if armed else 'stop'
                elif tgt is not None and h >= tgt: px, reason = max(o, tgt), 'target'
            else:
                if h >= S: px, reason = max(o, S), 'trail' if armed else 'stop'
                elif tgt is not None and l <= tgt: px, reason = min(o, tgt), 'target'
            if reason:
                break
            best = max(best, (h - entry) if lg else (entry - l))
            if not armed and best >= arm:
                armed = True
            if armed:
                S = max(S, h - dist) if lg else min(S, l + dist)
                if (lg and c <= S) or (not lg and c >= S):
                    px, reason = S, 'trail'
                    break
            i += 1
        if reason is None:
            px, reason, i = C[-1], 'end', len(df) - 1
        px = px - TICK / 2 if lg else px + TICK / 2
        pts = (px - entry) if lg else (entry - px)
        trades.append({'sym': sym, 'session': sess, 'dir': d, 'entry_time': et.iloc[q], 'entry': entry,
                       'stop0': stop, 'target': tgt, 'exit_time': et.iloc[min(i, len(df) - 1)], 'exit': px,
                       'reason': reason, 'pts': pts, 'usd': pts * MULT[sym] - COMM,
                       'r': pts / abs(entry - stop)})
        busy_until = i
    return trades


V3_FILES = ['WTA-Bot-IBKR.cfg', 'ORB-Botv2-IBKR.cfg', 'ORB-Botv3-IBKR.cfg']
ORB2_FILES = ['WTA-Bot-IBKR.cfg', 'ORB-Bot-IBKR.cfg', 'ORB-Bot2-IBKR.cfg']
VARIANTS = {
    'v3-ASIA': cfg_of(V3_FILES, {'ASIA': '19:00 03:00 08:00'}),
    'v3-current': cfg_of(V3_FILES),
    'v3-ALL': cfg_of(V3_FILES, {'ASIA': '19:00 03:00 08:00', 'LDN': '03:00 04:00 08:00',
                                'NY': '09:30 10:00 12:00'}),
}
data = {sym: bars(sym) for sym in ('MNQ', 'MES')}
allt = []
for name, c in VARIANTS.items():
    s = v2.Settings(c)
    rules = dt.parse_rules(c, ['MNQ', 'MES'])
    print(name, '|', s.session_text(), '| trail', dt.rules_text(rules, ['MNQ', 'MES']), flush=True)
    for sym in data:
        df = v2.orbv2_frame(data[sym], s)
        for t in simulate(sym, df, entries_v3(df, s), s.flat_min, rules[sym]):
            t['variant'] = name; allt.append(t)
c = cfg_of(ORB2_FILES)
s = orb1.Settings(c)
rules = dt.parse_rules(c, ['MNQ', 'MES'])
print('ORB-Bot2 | trail', dt.rules_text(rules, ['MNQ', 'MES']), flush=True)
for sym in data:
    df = orb1.orb_frame(data[sym], s)
    for t in simulate(sym, df, entries_orb1(df, s), s.flat_min, rules[sym], max_per_day=s.max_entries):
        t['variant'] = 'ORB-Bot2'; allt.append(t)

T = pd.DataFrame(allt)
T['month'] = T.entry_time.astype(str).str[:7]
T.to_csv(os.path.join(HERE, f'orb_sessions_{STAMP}_trades.csv'), index=False)


def row(x):
    u = x.sort_values('exit_time').usd.to_numpy()
    cum = np.concatenate([[0], np.cumsum(u)])
    return pd.Series({'n': len(u), 'win%': round(100 * (u > 0).mean(), 1), 'net_$': round(u.sum()),
                      'ex_best_$': round(u.sum() - u.max()),
                      'PF': round(u[u > 0].sum() / -u[u < 0].sum(), 2) if (u < 0).any() else np.inf,
                      'maxDD_$': round((np.maximum.accumulate(cum) - cum).max()),
                      'months+': f"{(x.groupby('month').usd.sum() > 0).sum()}/{x.month.nunique()}"})


order = ['v3-ASIA', 'v3-current', 'v3-ALL', 'ORB-Bot2']
print(f"\nwindow {T.entry_time.min():%Y-%m-%d} .. {T.exit_time.max():%Y-%m-%d}\n")
out = pd.concat([T.groupby(['variant', 'sym']).apply(row),
                 T.groupby('variant').apply(row).assign(sym='both').set_index('sym', append=True)])
out = out.reindex([(v, sy) for v in order for sy in ('MNQ', 'MES', 'both')])
print(out.to_string())
print('\nv3-ALL by session:')
print(T[T.variant == 'v3-ALL'].groupby(['session', 'sym']).apply(row).to_string())
print('\nby month, $ (both contracts):')
print(T.pivot_table(index='variant', columns='month', values='usd', aggfunc='sum').round(0).reindex(order).to_string())
print('\nexit reasons, v3-ASIA:')
print(T[T.variant == 'v3-ASIA'].groupby(['sym', 'reason']).usd.agg(['count', 'sum']).round(0).to_string())
