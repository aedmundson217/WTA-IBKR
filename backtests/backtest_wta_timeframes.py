"""WTA-Bot-IBKR / WTA-Bot2 timeframe backtest, MNQ + MES (2026-11-17).
Reuses WTA-Oanda\backtest_adx.simulate (the bot's own box/gate/exit logic) with the IBKR
bot's Settings + gate functions. M5 TRADES bars from the paper Gateway, resampled on the clock
to M15/M30/H1. Fill = 1-tick spread around the trade price; $1.50 round-trip commission.
Trail modes: 'R' = WTA-Bot (arm +0.25R, trail 0.5R); '$' = WTA-Bot2 dollar trail
(MNQ arm 100 pt / trail 50 pt, MES arm 20 pt / trail 10 pt). Same caveats as backtest_adx:
MNQ and MES independent, stop assumed first on a stop+TP bar, exits evaluated on the signal
timeframe's bars (coarse on H1)."""
import sys, os, inspect, configparser, importlib.util, textwrap
from datetime import timezone
import numpy as np, pandas as pd
HERE = os.path.dirname(os.path.abspath(__file__))
IBKR = os.path.dirname(HERE); OANDA = r'C:\Projects\AI-Trading\WTA-Oanda'
sys.path[:0] = [IBKR, OANDA]
spec = importlib.util.spec_from_file_location('wta_ibkr', os.path.join(IBKR, 'WTA-Bot-IBKR.py'))
ib = importlib.util.module_from_spec(spec); sys.modules['wta_ibkr'] = ib; spec.loader.exec_module(ib)
import backtest_adx as bta
bta.bot = ib                                    # IBKR gate functions + ADX

src = textwrap.dedent(inspect.getsource(bta.simulate))
src = src.replace("def simulate(name, df, s, pip, tick, gran_seconds, adx_gate, flip_mode='reverse'):",
                  "def simulate2(name, df, s, pip, tick, gran_seconds, adx_gate, flip_mode='reverse', arm_pts=None, trail_pts=None):")
a1 = "pos['mfe'] >= s.trail_arm_r * pos['R'] and s.trail_r * pos['R'] > spread"
a2 = "trail = (h - s.trail_r * pos['R']) if long_ else (l + s.trail_r * pos['R'])"
assert src.count(a1) == 1 and src.count(a2) == 1
src = src.replace(a1, "pos['mfe'] >= (arm_pts if arm_pts else s.trail_arm_r * pos['R']) and (trail_pts or s.trail_r * pos['R']) > spread")
src = src.replace(a2, "_d = trail_pts if trail_pts else s.trail_r * pos['R']\n                    trail = (h - _d) if long_ else (l + _d)")
g = dict(vars(bta)); exec(src, g); simulate2 = g['simulate2']

cfg = configparser.ConfigParser(inline_comment_prefixes=(';', '#'))
cfg.read([os.path.join(IBKR, 'WTA-Bot-IBKR.cfg')], encoding='utf-8')
s = ib.Settings(cfg)
bta.wta.load_engine(s.engine_path)
MULT = {'MNQ': 2.0, 'MES': 5.0}; TICK = 0.25; COMM = 1.50
DTRAIL = {'MNQ': (100.0, 50.0), 'MES': (20.0, 10.0)}
GRAN = {'M5': '5min', 'M15': '15min', 'M30': '30min', 'H1': '60min'}
STAMP = sys.argv[1] if len(sys.argv) > 1 else '20261117'

def bars(sym, gran):
    d = pd.read_csv(os.path.join(HERE, 'data', f'{sym}_M5_{STAMP}.csv'))
    d['ts'] = pd.to_datetime(d.epoch, unit='s', utc=True)
    if gran != 'M5':
        d = d.set_index('ts').resample(GRAN[gran], label='left', closed='left').agg(
            {'o': 'first', 'h': 'max', 'l': 'min', 'c': 'last', 'volume': 'sum'}).dropna().reset_index()
    out = pd.DataFrame({'time': d.ts.dt.tz_convert(None), 'utc': d.ts.dt.strftime('%Y-%m-%dT%H:%M:%S'),
                        'volume': d.volume.values})
    for k in 'ohlc':
        out[k] = d[k].values; out['b' + k] = d[k].values - TICK / 2; out['a' + k] = d[k].values + TICK / 2
    return out

rows, alltr = [], []
for gran in GRAN:
    gsec = int(pd.Timedelta(GRAN[gran]).total_seconds())
    for mode in ('R', '$'):
        tot = {}
        for sym in ('MNQ', 'MES'):
            df = bars(sym, gran)
            kw = dict(arm_pts=DTRAIL[sym][0], trail_pts=DTRAIL[sym][1]) if mode == '$' else {}
            tr = simulate2(sym, df, s, 1.0, TICK, gsec, adx_gate=(s.adx_mode == 'gate'), **kw)
            for t in tr:
                t['usd'] = t['pnl_pips'] * MULT[sym] - COMM; t['gran'] = gran; t['mode'] = mode
            alltr += tr; tot[sym] = tr
        for sym in ('MNQ', 'MES', 'both'):
            tr = tot['MNQ'] + tot['MES'] if sym == 'both' else tot[sym]
            tr = sorted(tr, key=lambda t: t['exit_time'])
            usd = np.array([t['usd'] for t in tr]) if tr else np.zeros(0)
            cum = np.cumsum(usd) if len(usd) else np.zeros(1)
            dd = float((np.maximum.accumulate(np.concatenate([[0], cum])) - np.concatenate([[0], cum])).max())
            st = bta.stats(tr)
            rows.append({'gran': gran, 'trail': mode, 'sym': sym, 'n': st['n'], 'win%': round(100 * st['win'], 1) if st['n'] else None,
                         'total_R': round(st['total_r'], 2), 'PF_R': round(st['pf'], 2) if st['n'] else None,
                         'net_$': round(float(usd.sum()), 0), 'avg_$': round(float(usd.mean()), 1) if len(usd) else None,
                         'maxDD_$': round(dd, 0)})
res = pd.DataFrame(rows)
first = min(t['entry_time'] for t in alltr); last = max(t['exit_time'] for t in alltr)
print(f"window {first:%Y-%m-%d} .. {last:%Y-%m-%d}, ADX mode {s.adx_mode}")
print(res.to_string(index=False))
res.to_csv(os.path.join(HERE, f'wta_timeframes_{STAMP}_summary.csv'), index=False)
cols = ['gran', 'mode', 'instrument', 'dir', 'entry_time', 'entry', 'stop', 'tp', 'R_pips', 'grade', 'exit_time', 'exit', 'reason', 'pnl_r', 'pnl_pips', 'usd', 'mfe_r']
pd.DataFrame([{k: t.get(k) for k in cols} for t in alltr]).to_csv(os.path.join(HERE, f'wta_timeframes_{STAMP}_trades.csv'), index=False)
