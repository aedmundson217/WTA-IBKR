"""Risk-cap sweep (USER 2026-11-18): skip any entry whose 1R (|entry - stop| x $/pt, 1 contract) > cap.
Uses the trade lists of the two existing backtests (data 2026-06-16..11-17, $ trail exits on M5 bars):
  orb_sessions_20261117_trades.csv   ORB-Bot2, v3-current (= ORB-Botv3 NY+LDN), v3-ASIA (= ORB-Botv4)
  wta_tf_m5exits_20261117_trades.csv WTA-Bot2 (M5, $ trail) and WTA-Bot3 (H1, $ trail)
ORB: exact — MaxRiskUsd skips the session's only break (MaxEntriesPerSession = 1), nothing else changes.
WTA: approximate — a skipped trade could free the slot for a later signal, which is not modelled.
Supertrend-Bot2: not testable — it runs with StopLossEnabled = false, so there is no 1R at entry.
"""
import os
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
MULT = {'MNQ': 2.0, 'MES': 5.0}
CAPS = {'MNQ': [0] + list(range(150, 1001, 50)), 'MES': [0] + list(range(50, 501, 25))}

orb = pd.read_csv(os.path.join(HERE, 'orb_sessions_20261117_trades.csv'))
orb['risk_usd'] = (orb['entry'] - orb['stop0']).abs() * orb['sym'].map(MULT)
orb['bot'] = orb['variant'].map({'ORB-Bot2': 'ORB-Bot2', 'v3-current': 'ORB-Botv3', 'v3-ASIA': 'ORB-Botv4'})
orb = orb.dropna(subset=['bot'])[['bot', 'sym', 'entry_time', 'risk_usd', 'usd']]

wta = pd.read_csv(os.path.join(HERE, 'wta_tf_m5exits_20261117_trades.csv'))
wta = wta[(wta['mode'] == '$') & wta['gran'].isin(['M5', 'H1'])].copy()
wta['sym'] = wta['instrument']
wta['risk_usd'] = wta['R'] * wta['sym'].map(MULT)
wta['bot'] = wta['gran'].map({'M5': 'WTA-Bot2', 'H1': 'WTA-Bot3'})
wta = wta[['bot', 'sym', 'entry_time', 'risk_usd', 'usd']]

trades = pd.concat([orb, wta], ignore_index=True)
trades['t'] = pd.to_datetime(trades['entry_time'], utc=True)
trades = trades.sort_values('t')


def stats(df):
    if df.empty:
        return dict(trades=0, net=0.0, pf=float('nan'), win=float('nan'), maxdd=0.0, worst=0.0)
    eq = df['usd'].cumsum()
    gw, gl = df.loc[df.usd > 0, 'usd'].sum(), -df.loc[df.usd < 0, 'usd'].sum()
    return dict(trades=len(df), net=round(df.usd.sum(), 2), pf=round(gw / gl, 2) if gl else float('inf'),
                win=round((df.usd > 0).mean() * 100, 1), maxdd=round((eq.cummax().clip(lower=0) - eq).max(), 2),
                worst=round(df.usd.min(), 2))


rows = []
for (bot, sym), g in trades.groupby(['bot', 'sym']):
    for cap in CAPS[sym]:
        kept = g if cap == 0 else g[g.risk_usd <= cap]
        rows.append(dict(bot=bot, sym=sym, cap=cap or 'none', skipped=len(g) - len(kept), **stats(kept)))
res = pd.DataFrame(rows)
res.to_csv(os.path.join(HERE, 'risk_cap_20261118_sweep.csv'), index=False)

pd.set_option('display.width', 200)
print('1R distribution per bot/symbol ($):')
print(trades.groupby(['bot', 'sym'])['risk_usd'].describe(percentiles=[.5, .75, .9]).round(0).to_string())
for (bot, sym), g in res.groupby(['bot', 'sym'], sort=False):
    print(f"\n== {bot} {sym}")
    print(g.drop(columns=['bot', 'sym']).to_string(index=False))
