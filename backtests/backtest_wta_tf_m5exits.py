"""WTA-Bot2-IBKR timeframe backtest with the BOT'S exit logic (2026-11-17, v2).
Signals (box / flip / R-15 spent / gates / ADX) on the signal timeframe's bars, exactly as the
bot reads its Granularity candles; EXITS managed on 5-minute bars whatever the timeframe, as the
live bot does (MFE from bid/ask every monitor cycle, then an IBKR server-side TRAIL that follows
price): hard stop, TP2, dollar trail (MNQ arm $200 / trail $100, MES $100 / $50), flip, 16:15
flatten. Entries fill at the open of the 5-min bar after the signal bar closes.
Fill = 1-tick spread; $1.50 round trip. Caveats: MNQ/MES independent; within one 5-min bar the
stop is assumed first; a trail is checked against 5-min highs/lows, not ticks."""
import sys, os, math, configparser, importlib.util
from datetime import timedelta
import numpy as np, pandas as pd
HERE = os.path.dirname(os.path.abspath(__file__))
IBKR = os.path.dirname(HERE); OANDA = r'C:\Projects\AI-Trading\WTA-Oanda'
sys.path[:0] = [IBKR, OANDA]
spec = importlib.util.spec_from_file_location('wta_ibkr', os.path.join(IBKR, 'WTA-Bot-IBKR.py'))
bot = importlib.util.module_from_spec(spec); sys.modules['wta_ibkr'] = bot; spec.loader.exec_module(bot)
import wta_oanda_signals as wta
from zoneinfo import ZoneInfo
ET = ZoneInfo('America/New_York'); WARMUP = 300

cfg = configparser.ConfigParser(inline_comment_prefixes=(';', '#'))
cfg.read([os.path.join(IBKR, 'WTA-Bot-IBKR.cfg')], encoding='utf-8')
s = bot.Settings(cfg); wta.load_engine(s.engine_path)
MULT = {'MNQ': 2.0, 'MES': 5.0}; TICK = 0.25; COMM = 1.50
DTRAIL = {'MNQ': (100.0, 50.0), 'MES': (20.0, 10.0)}          # points = $200/$100, $100/$50
GRAN = {'M5': 5, 'M15': 15, 'M30': 30, 'H1': 60}
STAMP = sys.argv[1] if len(sys.argv) > 1 else '20261117'


def load(sym):
    d = pd.read_csv(os.path.join(HERE, 'data', f'{sym}_M5_{STAMP}.csv'))
    d['ts'] = pd.to_datetime(d.epoch, unit='s', utc=True)
    return d.reset_index(drop=True)


def resample(d, mins):
    if mins == 5:
        return d.copy()
    return d.set_index('ts').resample(f'{mins}min', label='left', closed='left').agg(
        {'o': 'first', 'h': 'max', 'l': 'min', 'c': 'last', 'volume': 'sum'}).dropna().reset_index()


def bid(a):
    return a - TICK / 2


def ask(a):
    return a + TICK / 2


def simulate(sym, m5, mins, mode, adx_gate=True):
    sig = resample(m5, mins)
    frame = pd.DataFrame({'Open': sig.o.values, 'High': sig.h.values, 'Low': sig.l.values,
                          'Close': sig.c.values, 'Volume': sig.volume.values},
                         index=pd.DatetimeIndex(sig.ts.dt.tz_convert(None)))
    res = wta.compute(frame, swing_left=s.swing_left, swing_right=s.swing_right,
                      stop_buffer=s.stop_buffer_pips, fallback_stop=s.fallback_stop_pips)
    adx = bot.calculate_adx(res)
    if s.adx_adaptive:
        thr = adx.rolling(576, min_periods=50).quantile(s.adx_percentile / 100).clip(
            lower=s.adx_floor, upper=s.adx_ceiling).fillna(s.adx_threshold)
    else:
        thr = pd.Series(s.adx_threshold, index=adx.index)
    new_buy, new_sell = res['new_buy'].to_numpy(), res['new_sell'].to_numpy()
    shi, slo, svol = res['High'].to_numpy(), res['Low'].to_numpy(), res['Volume'].to_numpy()
    trend = res['trend'].to_numpy()
    adx_v, thr_v = adx.to_numpy(), thr.to_numpy()
    # signal bar j is evaluated on the 5-min bar whose close == j's close
    m5_close = (m5.ts + pd.Timedelta(minutes=5)).to_numpy()
    sig_close = (sig.ts + pd.Timedelta(minutes=mins)).to_numpy()
    idx = np.searchsorted(m5_close, sig_close, side='right') - 1
    at = {}
    for j in range(WARMUP, len(sig)):
        if idx[j] >= 0:
            at[int(idx[j])] = j
    o_, h_, l_, c_ = (m5[k].to_numpy() for k in 'ohlc')
    close_et = [t.astimezone(ET) for t in (m5.ts + pd.Timedelta(minutes=5))]
    start_m = s.entry_start[0] * 60 + s.entry_start[1]
    cut_m = s.no_new_entries_after[0] * 60 + s.no_new_entries_after[1]
    flat_m = s.flatten_at[0] * 60 + s.flatten_at[1]
    arm_pts, trail_pts = DTRAIL[sym] if mode == '$' else (None, None)
    trades = []
    st = {'pos': None, 'box': None}
    lockout = None
    first_i = min(at) if at else len(m5)

    def close_pos(px, when, reason):
        pos, box = st['pos'], st['box']
        lg = pos['dir'] == 'LONG'
        pnl = (px - pos['entry']) if lg else (pos['entry'] - px)
        pos.update(exit=px, exit_time=when, reason=reason, pnl_pts=pnl, pnl_r=pnl / pos['R'],
                   usd=pnl * MULT[sym] - COMM, mfe_pts=pos['mfe'])
        trades.append(pos)
        if box is not None and box['key'] == pos['box']:
            box['last_exit'] = {'reason': reason, 'price': px}
        st['pos'] = None
        return pos

    for i in range(first_i, len(m5) - 1):
        et = close_et[i]
        mins_et = et.hour * 60 + et.minute
        wk = et.weekday() < 5
        pos = st['pos']
        # ---- exits on THIS 5-min bar (stop / TP2 / trail), as the bot + IBKR do intrabar
        if pos is not None and i >= pos['bar']:
            lg = pos['dir'] == 'LONG'
            if lg:
                o, h, l, c = bid(o_[i]), bid(h_[i]), bid(l_[i]), bid(c_[i])
            else:
                o, h, l, c = ask(o_[i]), ask(h_[i]), ask(l_[i]), ask(c_[i])
            S, TP = pos['stop'], pos['tp']
            hit = None
            nm = 'trailing stop' if pos['armed'] else 'stop loss'
            if lg:
                if o <= S: hit = (o, nm)
                elif TP and o >= TP: hit = (o, 'take profit')
                elif l <= S: hit = (S, nm)
                elif TP and h >= TP: hit = (TP, 'take profit')
            else:
                if o >= S: hit = (o, nm)
                elif TP and o <= TP: hit = (o, 'take profit')
                elif h >= S: hit = (S, nm)
                elif TP and l <= TP: hit = (TP, 'take profit')
            if hit:
                t = close_pos(hit[0], et, hit[1])
                if t['reason'] == 'stop loss':
                    lockout = et + timedelta(minutes=s.post_flip_minutes)
            else:
                pos['mfe'] = max(pos['mfe'], (h - pos['entry']) if lg else (pos['entry'] - l))
                arm = arm_pts or s.trail_arm_r * pos['R']
                dist = trail_pts or s.trail_r * pos['R']
                if not pos['armed'] and pos['mfe'] >= arm and dist > TICK:
                    pos['armed'] = True
                if pos['armed']:
                    tr = (h - dist) if lg else (l + dist)
                    pos['stop'] = max(pos['stop'], tr) if lg else min(pos['stop'], tr)
                    if (lg and c <= pos['stop']) or (not lg and c >= pos['stop']):
                        close_pos(pos['stop'], et, 'trailing stop')
        j = at.get(i)
        if j is not None:
            # ---- the box (R-47), flip, R-15 spent - on the signal timeframe
            box = st['box']
            if new_buy[j] or new_sell[j]:
                r = res.iloc[j]
                nb = {'key': j, 'direction': 'LONG' if new_buy[j] else 'SHORT', 'entry': float(r['Close']),
                      'stop': float(r['stop']), 'tp1': float(r['tp1']), 'tp2': float(r['tp2']),
                      'tp3': float(r['tp3']), 'spent': '', 'traded': False, 'reentries': 0, 'last_exit': None}
                nb['W'] = abs(nb['entry'] - nb['stop'])
                if not (s.ignore_identical_flip and box and bot.same_levels(nb, box)):
                    st['box'] = box = nb
                pos = st['pos']
                if pos is not None and pos['dir'] != box['direction']:
                    lg = pos['dir'] == 'LONG'
                    close_pos(bid(o_[i + 1]) if lg else ask(o_[i + 1]), et, 'flip (reversal)')
            elif box is not None and not box['spent']:
                if box['direction'] == 'LONG':
                    if slo[j] <= box['stop']: box['spent'] = 'own SL hit'
                    elif shi[j] >= box['tp1']: box['spent'] = 'own TP1 hit'
                else:
                    if shi[j] >= box['stop']: box['spent'] = 'own SL hit'
                    elif slo[j] <= box['tp1']: box['spent'] = 'own TP1 hit'
        pos, box = st['pos'], st['box']
        # ---- 16:15 flatten (R-61), checked every 5 minutes
        if pos is not None and wk and mins_et >= flat_m:
            lg = pos['dir'] == 'LONG'
            close_pos(bid(o_[i + 1]) if lg else ask(o_[i + 1]), et, 'R-61 flatten')
            continue
        # ---- entries only at a signal-bar close
        if j is None or pos is not None or box is None or not wk or not (start_m <= mins_et < cut_m):
            continue
        if box['spent'] or box.get('barred') or bot.malformed(box):
            continue
        if box['traded']:
            last = box.get('last_exit') or {}
            if not (s.allow_reentry_after_trail and last.get('reason') == 'trailing stop'
                    and box['reentries'] < s.max_reentries_per_box):
                continue
        if lockout and et < lockout:
            continue
        if svol[j] <= s.min_bar_volume:
            continue
        fails, m = bot.quote_gates(box, bid(o_[i + 1]), ask(o_[i + 1]), TICK, s)
        if fails:
            continue
        if box['traded']:
            last = box['last_exit']
            if (box['direction'] == 'LONG' and m['fill'] > last['price']) or \
               (box['direction'] == 'SHORT' and m['fill'] < last['price']):
                continue
        if m['risk'] * s.usd_per_pip < s.min_risk_usd:
            continue
        a, t_ = adx_v[j], thr_v[j]
        if adx_gate and not math.isnan(a) and a < t_:
            continue
        reentry = box['traded']
        box['traded'] = True
        if reentry:
            box['reentries'] += 1
        g = 'B' if trend[j] == 'Neutral' else ('A' if ('Up' in trend[j]) == (box['direction'] == 'LONG') else 'C')
        st['pos'] = {'instrument': sym, 'dir': box['direction'], 'bar': i + 1, 'box': box['key'],
                     'entry_time': et, 'entry': m['fill'], 'stop': box['stop'], 'tp': box['tp2'],
                     'R': abs(m['fill'] - box['stop']), 'grade': g, 'reentry': reentry,
                     'armed': False, 'mfe': 0.0}
    if st['pos'] is not None:
        lg = st['pos']['dir'] == 'LONG'
        close_pos(bid(c_[-1]) if lg else ask(c_[-1]), close_et[-1], 'end of data')
    return trades


data = {sym: load(sym) for sym in ('MNQ', 'MES')}
rows, alltr = [], []
for gran, mins in GRAN.items():
    for mode in ('$', 'R'):
        per = {sym: simulate(sym, data[sym], mins, mode, adx_gate=(s.adx_mode == 'gate')) for sym in data}
        for t in per['MNQ'] + per['MES']:
            t['gran'] = gran
            t['mode'] = mode
        alltr += per['MNQ'] + per['MES']
        for key in ('MNQ', 'MES', 'both'):
            tr = sorted(per['MNQ'] + per['MES'] if key == 'both' else per[key], key=lambda t: t['exit_time'])
            usd = np.array([t['usd'] for t in tr]) if tr else np.zeros(0)
            cum = np.concatenate([[0], np.cumsum(usd)])
            best = max(usd) if len(usd) else 0
            rows.append({'gran': gran, 'trail': mode, 'sym': key, 'n': len(tr),
                         'win%': round(100 * (usd > 0).mean(), 1) if len(usd) else None,
                         'net_$': round(usd.sum()), 'net_ex_best_$': round(usd.sum() - best),
                         'PF': round(usd[usd > 0].sum() / -usd[usd < 0].sum(), 2) if (usd < 0).any() else None,
                         'maxDD_$': round((np.maximum.accumulate(cum) - cum).max())})
out = pd.DataFrame(rows)
print(f"window {min(t['entry_time'] for t in alltr):%Y-%m-%d} .. {max(t['exit_time'] for t in alltr):%Y-%m-%d}")
print(out.to_string(index=False))
out.to_csv(os.path.join(HERE, f'wta_tf_m5exits_{STAMP}_summary.csv'), index=False)
cols = ['gran', 'mode', 'instrument', 'dir', 'entry_time', 'entry', 'stop', 'tp', 'R', 'grade', 'reentry',
        'exit_time', 'exit', 'reason', 'pnl_pts', 'pnl_r', 'usd', 'mfe_pts']
pd.DataFrame([{k: t.get(k) for k in cols} for t in alltr]).to_csv(
    os.path.join(HERE, f'wta_tf_m5exits_{STAMP}_trades.csv'), index=False)
