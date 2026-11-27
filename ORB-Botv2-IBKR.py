#!/usr/bin/env python3
r"""
ORB-Botv2-IBKR.py — ORB_Botv2 (WTA-Oanda\ORB_Botv2.py, the range-stop opening-range breakout)
ported to Interactive Brokers through IB GATEWAY on the official TWS API (ibkr_adapter.py),
trading MNQ and MES. PAPER ONLY until it has its own account and a futures backtest.

HOW IT IS BUILT  (nothing copied that could be imported)
  * ORB-Bot-IBKR.py is imported as a library (`orb1`): its IBKR client with modify_stop, its bot
    class (retry of unfilled entries, startup grace, trail machinery, monitor, status) and its
    bar-close trail step. ORB-Bot-IBKR in turn loads WTA-Bot-IBKR.py (`v1`): Gateway, accounts,
    trade book, trade log, daily report, e-mail, flatten.
  * THE SIGNAL is WTA-Oanda\orb_signals_v2.compute() itself — the exact function ORB_Botv2 runs
    on OANDA (WTA-Bot-IBKR already loads its WTA signal from WTA-Oanda the same way). So a fix
    there changes both bots; that is the point: one strategy, two brokers.

THE v2 RULES  (all times America/New_York, M5 bars, [ORBv2] in ORB-Botv2-IBKR.cfg)
  SESSIONS  Session.<LABEL> = rangeStart rangeEnd lastEntry. The RANGE = high / low of every bar
            that OPENS in [rangeStart, rangeEnd) (may cross midnight: it then belongs to the
            session day of its end). A range with fewer than MinRangeBarsPct of its bars (data
            gap, holiday, the CME 17:00-18:00 break) is not traded.
  ENTRY     the FIRST complete bar per session day that opens in [rangeEnd, lastEntry) and CLOSES
            beyond the range: LONG above the high, SHORT below the low. Only the first — if the
            first break is filtered (trend), there is no trade that session. A MARKET order is
            sent ScanDelaySeconds after that bar closes, while this bot is flat on the contract.
  TREND     optional (UseTrend): LONG only above EMA(TrendEmaLength) of M5 closes, SHORT below.
  STOP      StopMode range = the range's opposite side (default) | mid = its midpoint |
            atr = close -/+ StopAtr x ATR. An absolute IBKR STP placed on fill (not re-anchored).
  TARGET    [Exits] TakeProfitLevel tp1 / tp2 / none = 1R / 2R off the BREAK CLOSE (R = close -
            stop), an IBKR LMT in the SAME OCA group as the stop (market_order(take_profit=...)).
  TRAIL     only if [Exits] TrailEnabled = true: ORB-Bot-IBKR's bar-close trail (arm at
            TrailArmR, TrailDistanceR behind each bar's extreme), the stop modified in place.
  CAP       MaxEntriesPerSession (default 1) per contract per session per day.
  HOLD      an opposite break never closes or flips an open trade (and IBKR nets per contract,
            so a break on a contract already in a trade is skipped).
  FLATTEN   every bot trade at [Session] FlattenAtET (16:15, the user's futures policy), then the
            daily report. The bot does not scan between the flatten and midnight, so every
            session's ENTRY WINDOW must end at or before FlattenAtET — Settings refuses one that
            does not (it would never be scanned, or would carry a trade through the CME close).
            A RANGE may span the flatten (it is only read from history), but the CME 17:00-18:00
            break leaves it short of bars, so MinRangeBarsPct rejects it; Settings warns.

DIFFERENCES FROM ORB_Botv2 (OANDA)
  * Instruments MNQ / MES (1 contract, [Sizing] FuturesContracts), not 10 forex pairs; the
    session CCY filter is forex-only and is ignored here (warned).
  * Default session NY 09:30-10:00, entries to 12:00 (OANDA runs ASIA 19:00-03:00 to 08:00).
  * Gates: not v1's WTA_RULES gates (R-10/11/12/14/40). At the fill: stop must be on the right
    side of the market, the fill must not already be past the target, reward/risk to the target
    >= MinRewardRiskAtFill, and (optional) 1R in $ <= MaxRiskUsd.
  * Entry = market order a few seconds after the break bar's close (OANDA: v1's box machinery
    on the next scan). Only the newest bar is acted on, within StartupGraceSeconds.
  * Flatten 16:15 ET (OANDA cfg: 16:00 for forex); the entry cap is counted in this bot's state
    file (OANDA: from its trade log).

ACCOUNT  IBKR nets each contract into ONE position per account. The bot REFUSES an account that
  WTA-Bot-IBKR (DUR342638), Supertrend-Bot-IBKR (DUR344341) or ORB-Bot-IBKR uses for MNQ / MES
  unless [IBKR] AllowSharedAccount = true. PaperAccountId is NOT set in ORB-Botv2-IBKR.cfg, so it
  inherits WTA-Bot-IBKR's and refuses to start until the user assigns it its own account.

SEPARATION  clientId 48 paper / 47 live; tag ORBv2-IBKR; trade book ibkr_trades_orbv2_<account>.json;
  state *_orbv2_ibkr_<platform>.json; logs ORBv2-IBKR-<platform>-YYYY-MM-DD.log; trade log
  ORBv2-IBKR-<platform>_trade_log_yymmdd.csv; reports in ORBv2-IBKR_reports\. Live sends nothing
  unless [IBKR] AllowLiveOrders = true.

Usage (bot venv):  ORB-Botv2-IBKR.py [--paper | --live] [--status | --dry-run | --signals [--days N] | --once]
  --signals  each session's latest range per contract + the v2 rules replayed over the last N days
             of IBKR bars (gross, no costs). Read only.
"""
import argparse
import configparser
import importlib.util
import logging
import os
import sys
import time
import traceback
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

ORB1_FILE = os.path.join(HERE, 'ORB-Bot-IBKR.py')

# ORB-Bot-IBKR.py as a library (it loads WTA-Bot-IBKR.py as `v1` and puts WTA-Oanda on sys.path)
orb1 = sys.modules.get('orb_bot_ibkr')
if orb1 is None:
    _spec = importlib.util.spec_from_file_location('orb_bot_ibkr', ORB1_FILE)
    orb1 = importlib.util.module_from_spec(_spec)
    sys.modules['orb_bot_ibkr'] = orb1
    _spec.loader.exec_module(orb1)
v1 = orb1.v1

import orb_signals_v2 as orb2  # noqa: E402   (WTA-Oanda — the OANDA ORB_Botv2 signal, unchanged)
from ibkr_adapter import IbkrError  # noqa: E402

BASE_CONFIG_FILE = orb1.BASE_CONFIG_FILE                     # WTA-Bot-IBKR.cfg
SUPERTREND_CONFIG_FILE = orb1.SUPERTREND_CONFIG_FILE
ORB1_CONFIG_FILE = orb1.CONFIG_FILE                          # ORB-Bot-IBKR.cfg
CONFIG_FILE = os.path.join(HERE, 'ORB-Botv2-IBKR.cfg')

BOT_TAG = 'ORBv2-IBKR'
v1.BOT_TAG = BOT_TAG                 # v1 reads these globals at call time (orb1 set its own on import)
v1.REPORT_TITLE = 'ORB-Botv2 IBKR'

ET = v1.ET
logger = v1.logger
RETRYABLE_ERRORS = orb1.RETRYABLE_ERRORS
BAR_FMT = orb1.BAR_FMT
CME_BREAK = (17 * 60, 18 * 60)       # Globex daily maintenance break, ET
_hm = orb1._hm


def configure_paths(platform):
    """v1's per-platform names, re-pointed at this bot's own files."""
    v1.configure_paths(platform)
    v1.FILE_TAG = f"ORBv2-IBKR-{platform}"
    v1.ACTIVE_TRADES_FILE = os.path.join(HERE, f'active_trades_orbv2_ibkr_{platform}.json')
    v1.BOXES_FILE = os.path.join(HERE, f'boxes_orbv2_ibkr_{platform}.json')
    v1.DAILY_RISK_FILE = os.path.join(HERE, f'daily_risk_orbv2_ibkr_{platform}.json')


class DailyFileHandler(v1.DailyFileHandler):
    def _path(self, day):
        return os.path.join(self.directory, f"ORBv2-IBKR-{v1.PLATFORM}-{day:%Y-%m-%d}.log")


def setup_logging():
    if sys.platform == 'win32':
        try:
            sys.stdout.reconfigure(encoding='utf-8')
        except Exception:
            pass
    handler = DailyFileHandler(HERE)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s',
                        handlers=[handler, logging.StreamHandler()])
    logger.info(f"📝 Logging to: {handler.baseFilename} (a new file each day)")


# ===================================================================
# Settings
# ===================================================================
def parse_session(label, text):
    """'09:30 10:00 12:00 [CCY]' -> (LABEL, start, end, last entry, ccy). Same format as ORB_Botv2."""
    parts = text.replace(',', ' ').split()
    if len(parts) not in (3, 4):
        raise ValueError(f"[ORBv2] Session.{label} = {text!r}: want 'start end lastEntry [CCY]' (ET)")
    try:
        start, end, last = (tuple(int(x) for x in p.split(':')) for p in parts[:3])
        assert all(len(t) == 2 and 0 <= t[0] < 24 and 0 <= t[1] < 60 for t in (start, end, last))
    except (ValueError, AssertionError):
        raise ValueError(f"[ORBv2] Session.{label} = {text!r}: times must be HH:MM") from None
    return (label.upper(), start, end, last, parts[3].upper() if len(parts) == 4 else '')


def _m(t):
    return t[0] * 60 + t[1]


def _covers(start, end, minute):
    """minute in the range [start, end) on a 24h clock (wrapping if start >= end)."""
    return (start <= minute < end) if start < end else (minute >= start or minute < end)


class Settings(v1.Settings):
    def __init__(self, cfg):
        super().__init__(cfg)
        sec = 'ORBv2'
        f = lambda k, d: cfg.getfloat(sec, k, fallback=d)                 # noqa: E731
        i = lambda k, d: cfg.getint(sec, k, fallback=d)                   # noqa: E731
        b = lambda k, d: cfg.getboolean(sec, k, fallback=d)               # noqa: E731
        g = lambda k, d: v1._unquote(cfg.get(sec, k, fallback=d) or d)    # noqa: E731
        self.sessions = [parse_session(k.split('.', 1)[1], v1._unquote(v))
                         for k, v in (cfg.items(sec) if cfg.has_section(sec) else [])
                         if k.lower().startswith('session.')]
        if not self.sessions:
            raise ValueError("[ORBv2] no Session.<LABEL> = start end lastEntry lines — nothing to trade")
        if len({x[0] for x in self.sessions}) != len(self.sessions):
            raise ValueError("[ORBv2] two sessions share a label")
        self.stop_mode = g('StopMode', 'range').lower()
        if self.stop_mode not in ('range', 'mid', 'atr'):
            raise ValueError(f"[ORBv2] StopMode {self.stop_mode!r}: use range, mid or atr")
        self.atr_len = i('AtrLength', 14)
        self.stop_mult = f('StopAtr', 1.0)
        self.use_trend = b('UseTrend', False)
        self.trend_len = i('TrendEmaLength', 288)
        self.min_range_bars_pct = f('MinRangeBarsPct', 80.0)
        self.max_entries_per_session = i('MaxEntriesPerSession', 1)
        self.min_rr_at_fill = f('MinRewardRiskAtFill', 1.0)
        # USER 2026-11-18: MaxRiskEnabled switches the cap on/off without losing the MaxRiskUsd value
        self.max_risk_enabled = b('MaxRiskEnabled', True)
        self.max_risk_cfg_usd = f('MaxRiskUsd', 0.0)                      # 0 = no cap
        self.max_risk_usd = self.max_risk_cfg_usd if self.max_risk_enabled else 0.0
        # [Exits]: TakeProfitLevel is v1's key (tp1 / tp2 / tp3 / none); the trail is OFF unless enabled
        self.trail_enabled = cfg.getboolean('Exits', 'TrailEnabled', fallback=False)
        self.arm_r = f('TrailArmR', 1.0)                 # names ORB-Bot-IBKR's trail machinery reads
        self.trail_dist_r = f('TrailDistanceR', 1.0)
        if self.take_profit_level not in ('tp1', 'tp2', 'tp3', 'none'):
            raise ValueError(f"[Exits] TakeProfitLevel {self.take_profit_level!r}: use tp1, tp2, tp3 or none")
        # Bot runtime (names ORB-Bot-IBKR's bot class reads)
        self.orb_candle_count = i('CandleCount', 1000)
        self.orb_scan_delay = f('ScanDelaySeconds', 5)
        self.startup_grace_seconds = f('StartupGraceSeconds', 120)
        self.retry_seconds = f('RetrySeconds', 15)
        self.retry_minutes = f('RetryForMinutes', 3)
        if self.atr_len < 1 or self.trend_len < 1 or self.max_entries_per_session < 1:
            raise ValueError("[ORBv2] AtrLength, TrendEmaLength and MaxEntriesPerSession must be >= 1")
        if self.stop_mult <= 0 or self.arm_r <= 0 or self.trail_dist_r <= 0 or self.min_rr_at_fill < 0:
            raise ValueError("[ORBv2] StopAtr, TrailArmR, TrailDistanceR must be > 0, MinRewardRiskAtFill >= 0")
        if self.granularity != 'M5':
            logger.warning(f"⚠️ [Signals] Granularity {self.granularity}: ORB v2 was built on M5")
        # The futures flatten (user policy 16:15 ET) — [Session] FlattenAtET, read by v1
        flat = _m(self.flatten_at)
        for lab, start, end, last, ccy in self.sessions:
            if ccy:
                logger.warning(f"⚠️ [ORBv2] Session.{lab}: currency filter {ccy!r} is forex-only — ignored "
                               f"for futures")
            if _m(last) <= _m(end):
                raise ValueError(f"[ORBv2] Session.{lab}: lastEntry {_hm(last)} must be after rangeEnd {_hm(end)} "
                                 f"(the entry window is [rangeEnd, lastEntry) on one day)")
            if _m(last) > flat:
                raise ValueError(f"[ORBv2] Session.{lab}: entries run to {_hm(last)} ET, past the {_hm(self.flatten_at)} "
                                 f"ET flatten — a trade would be carried through the CME close, and the bot "
                                 f"does not scan between the flatten and midnight. End the entry window by "
                                 f"FlattenAtET.")
            if any(_covers(_m(start), _m(end), x) for x in range(*CME_BREAK)):
                logger.warning(f"⚠️ [ORBv2] Session.{lab}: the range {_hm(start)}-{_hm(end)} covers the CME "
                               f"17:00-18:00 ET break (no bars) — MinRangeBarsPct {self.min_range_bars_pct:g} "
                               f"may reject it every day")
        # The window the v1 machinery (report, status) shows
        self.entry_start = min((x[2] for x in self.sessions), key=_m)
        self.no_new_entries_after = max((x[3] for x in self.sessions), key=_m)
        self.restrict_hours = True                       # session-bound by definition
        self.flatten_enabled = True
        self.flatten_futures = True
        self.allow_shared_account = cfg.getboolean('IBKR', 'AllowSharedAccount', fallback=False)

    @property
    def flat_min(self):
        return _m(self.flatten_at)

    @property
    def signal_sessions(self):
        return [x[:4] for x in self.sessions]

    @property
    def tp_text(self):
        return {'tp1': '1R', 'tp2': '2R', 'tp3': '3R'}.get(self.take_profit_level, 'none')

    def session_text(self):
        return ', '.join(f"{lab} {_hm(o)}-{_hm(e)} to {_hm(last)}" for lab, o, e, last, _ in self.sessions)

    def text(self):
        trend = f"EMA{self.trend_len} trend" if self.use_trend else 'no trend filter'
        trail = (f"trail arms +{self.arm_r:g}R, {self.trail_dist_r:g}R behind" if self.trail_enabled
                 else 'no trail')
        return (f"ORBv2 {self.session_text()} ET | first break/session | stop {self.stop_mode} | "
                f"target {self.take_profit_level.upper()} ({self.tp_text}) | {trail} | {trend} | "
                f"max {self.max_entries_per_session}/session | {self.risk_cap_text()} | "
                f"flatten {_hm(self.flatten_at)} ET")

    def risk_cap_text(self):
        if self.max_risk_usd > 0:
            return f"risk cap ON: skip 1R > ${self.max_risk_usd:,.0f}"
        if not self.max_risk_enabled and self.max_risk_cfg_usd > 0:
            return f"risk cap OFF (MaxRiskUsd ${self.max_risk_cfg_usd:,.0f} disabled)"
        return 'no risk cap'


# ===================================================================
# Shared-account refusal
# ===================================================================
OTHER_BOTS = (('WTA-Bot-IBKR', (BASE_CONFIG_FILE,)),
              ('Supertrend-Bot-IBKR', (BASE_CONFIG_FILE, SUPERTREND_CONFIG_FILE)),
              ('ORB-Bot-IBKR', (BASE_CONFIG_FILE, ORB1_CONFIG_FILE)))


def shared_account_conflicts(account, platform, symbols, bots=OTHER_BOTS):
    """[(bot, [contracts])] that this bot would share on the same IBKR account. Each other bot's
    account is read from its LAYERED cfg (so ORB-Bot-IBKR, with no account of its own, is on
    WTA-Bot-IBKR's). A blank account id means 'the first account on the login' = the same one."""
    out = []
    unq = lambda v: (v or '').strip().strip('"\'').strip()               # noqa: E731
    pre = 'Live' if platform == 'live' else 'Paper'
    for bot, paths in bots:
        if not os.path.isfile(paths[-1]):
            continue
        cfg = configparser.ConfigParser(inline_comment_prefixes=(';', '#'), interpolation=None)
        cfg.read(paths, encoding='utf-8')
        other = unq(cfg.get('IBKR', f'{pre}AccountId', fallback=''))
        syms = {s.strip().upper() for s in
                unq(cfg.get('Trading', 'SymbolsToTrade', fallback=v1.DEFAULT_SYMBOLS)).split(',') if s.strip()}
        if other and account and other != account:
            continue
        both = sorted(syms & set(symbols))
        if both:
            out.append((bot, both))
    return out


# ===================================================================
# Signals — orb_signals_v2.compute on IBKR bars
# ===================================================================
def orbv2_frame(bars, s):
    """IBKR candles -> ORB v2 columns, COMPLETE bars only, oldest first. compute()'s columns
    (new_buy / new_sell = the first break per session day, session, or_high / or_low on the
    window bars, trigger = break close, stop, tp1..tp3, atr, ema) plus et (ET datetime),
    tod (minutes), day (ET date) and session_key ('NY 2026-11-11') on the break bars. A break
    is always inside its entry window, which lies on one ET date, so the session day is the
    break bar's ET date (for a midnight-crossing range too)."""
    df = v1.wta.candles_to_frame(bars, complete_only=True)
    if df.empty:
        return df
    res = orb2.compute(df, sessions=s.signal_sessions, stop_mode=s.stop_mode, atr_len=s.atr_len,
                       stop_mult=s.stop_mult, use_trend=s.use_trend, trend_len=s.trend_len,
                       min_range_bars_pct=s.min_range_bars_pct, tp_mults=(1.0, 2.0, 3.0))
    et = orb2._et_index(res.index)
    res['et'] = et
    res['tod'] = et.hour * 60 + et.minute
    res['day'] = et.strftime('%Y-%m-%d')
    brk = res['new_buy'] | res['new_sell']
    res['session_key'] = np.where(brk, res['session'] + ' ' + res['day'], '')
    return res


def session_ranges(df, s):
    """{label: (session_day, low, high, bars, expected_bars, state)} for each session's LATEST
    range in df. state = 'forming' (last bar inside it), 'tradeable', 'short of bars', or
    'done' (entry window over)."""
    out = {}
    if df.empty:
        return out
    mins = df['tod']
    last_t = int(mins.iloc[-1])
    step = max(1, int(round(pd.Series(df.index).diff().dropna().median().total_seconds() / 60))) if len(df) > 1 else 5
    for lab, start, end, last in s.signal_sessions:
        a, z, le = _m(start), _m(end), _m(last)
        wraps = a >= z
        in_r = ((mins >= a) | (mins < z)) if wraps else ((mins >= a) & (mins < z))
        if not in_r.any():
            continue
        dates = pd.to_datetime(df['day']).dt.date
        sday = [d + timedelta(days=1) if wraps and m >= a else d for d, m in zip(dates, mins)]
        sday = pd.Series(sday, index=df.index)
        latest = sday[in_r].iloc[-1]
        sel = in_r & (sday == latest)
        hi, lo, n = float(df['High'][sel].max()), float(df['Low'][sel].min()), int(sel.sum())
        expected = ((24 * 60 - a + z) if wraps else (z - a)) / step
        today = dates.iloc[-1]
        if bool(in_r.iloc[-1]) and sday.iloc[-1] == latest:
            state = 'forming'
        elif n < expected * s.min_range_bars_pct / 100:
            state = 'short of bars'
        elif today == latest and last_t < le:
            state = 'tradeable'
        else:
            state = 'done'
        out[lab] = (str(latest), lo, hi, n, int(expected), state)
    return out


def simulate(df, s):
    """The v2 rules replayed bar by bar on one contract. Entry at the break bar's CLOSE (the bot
    sends a market order seconds later), stop / target absolute off the break close, checked from
    the next bar: a bar that touches both counts as the STOP; a gap through either fills at the
    open. Trail (if enabled) at each bar close. Flatten at the close of the bar that ends at /
    after FlattenAtET (or at the first bar of a later date). Flat-only, MaxEntriesPerSession per
    session key. Gross, no costs. Returns [{day, session, dir, entry_time, entry, stop0, target,
    exit_time, exit, reason, r}]."""
    trades, pos, counts = [], None, {}
    tpk = s.take_profit_level if s.take_profit_level in ('tp1', 'tp2', 'tp3') else None
    step = 5
    if len(df) > 1:
        step = max(1, int(round(pd.Series(df.index).diff().dropna().median().total_seconds() / 60)))
    for _, r in df.iterrows():
        if pos is not None:
            long_ = pos['direction'] == 'LONG'
            S, T = pos['stop'], pos['target']
            O, H, L = float(r['Open']), float(r['High']), float(r['Low'])
            hit = None
            if (L <= S) if long_ else (H >= S):
                hit = (min(O, S) if long_ else max(O, S), 'trail' if pos.get('armed') else 'stop')
            elif T is not None and ((H >= T) if long_ else (L <= T)):
                hit = (max(O, T) if long_ else min(O, T), 'target')
            elif r['day'] != pos['day'] or r['tod'] + step >= s.flat_min:
                hit = (float(r['Close']), 'EOD')
            if hit:
                _close(trades, pos, r, *hit)
                pos = None
            elif s.trail_enabled:
                orb1.trail_step(pos, H, L, s.arm_r, s.trail_dist_r)
            continue
        if not (r['new_buy'] or r['new_sell']):
            continue
        key = r['session_key']
        if counts.get(key, 0) >= s.max_entries_per_session or r['tod'] + step > s.flat_min:
            continue
        counts[key] = counts.get(key, 0) + 1
        d = 'LONG' if r['new_buy'] else 'SHORT'
        entry, stop = float(r['trigger']), float(r['stop'])
        pos = {'direction': d, 'entry': entry, 'stop': stop, 'stop0': stop, 'risk': abs(entry - stop),
               'target': float(r[tpk]) if tpk else None, 'armed': False, 'mfe_r': 0.0,
               'day': r['day'], 'session': r['session'], 'entry_time': r['et']}
    return trades


def _close(trades, pos, r, px, reason):
    sign = 1 if pos['direction'] == 'LONG' else -1
    trades.append({'day': pos['day'], 'session': pos['session'], 'dir': pos['direction'],
                   'entry_time': pos['entry_time'], 'entry': pos['entry'], 'stop0': pos['stop0'],
                   'target': pos['target'], 'exit_time': r['et'], 'exit': px, 'reason': reason,
                   'r': sign * (px - pos['entry']) / pos['risk']})


def print_signals(client, s, days=5):
    """--signals / --status: each session's latest range, the newest bar, and the v2 replay. Reads bars only."""
    count = max(s.orb_candle_count, int(days * 24 * 12) + 300)
    for sym in s.symbols:
        name = s.instrument_map.get(sym)
        try:
            spec = client.instrument(name)
            df = orbv2_frame(client.candles(name, s.granularity, count), s)
        except (IbkrError, ValueError, KeyError) as e:
            print(f"{sym:<6} {name}: {e}")
            continue
        if df.empty:
            print(f"{sym:<6} {spec.local_symbol}: no complete bars")
            continue
        last = df.iloc[-1]
        rng = ' | '.join(f"{lab} {d} {lo:g}-{hi:g} ({n}/{exp} bars, {state})"
                         for lab, (d, lo, hi, n, exp, state) in session_ranges(df, s).items()) or 'no range yet'
        print(f"{sym:<6} {spec.local_symbol:<8} last closed bar {last['et']:%Y-%m-%d %H:%M} ET close "
              f"{last['Close']:g} | {rng}")
        sims = simulate(df, s)
        first_day = sorted(df['day'].unique())[-days:][0] if days else df['day'].iloc[0]
        sims = [t for t in sims if t['day'] >= first_day]
        for t in sims:
            tgt = f"{t['target']:.2f}" if t['target'] is not None else '-'
            print(f"        {t['day']} {t['session']:<5} {t['entry_time']:%H:%M} {t['dir']:<5} @ {t['entry']:<9g} "
                  f"stop {t['stop0']:<9.2f} tgt {tgt:<9} -> {t['exit_time']:%H:%M} {t['exit']:<9.2f} "
                  f"{t['reason']:<6} {t['r']:+.2f}R")
        if sims:
            rs = [t['r'] for t in sims]
            print(f"        {len(rs)} trades since {first_day}: {sum(rs):+.2f}R total, {np.mean(rs):+.3f}R avg, "
                  f"{sum(r > 0 for r in rs) / len(rs):.0%} win (gross, no costs)")
        else:
            print(f"        no trades since {first_day}")


# ===================================================================
# THE BOT — ORB-Bot-IBKR's bot with the v2 signal, range stop, target and per-session cap
# ===================================================================
class OrbV2IbkrBot(orb1.OrbIbkrBot):
    def report_about(self):
        s = self.s
        desc = ("Trades <b>ORB v2</b> (ORB_Botv2, ported from OANDA) on 5-minute IBKR bars: per session, "
                "the high/low of the range window; the <b>first</b> bar that closes beyond it is the trade. "
                f"The stop is the range's {'opposite side' if s.stop_mode == 'range' else s.stop_mode}"
                + (f", the target {s.tp_text} off the break close (same OCA group)" if s.tp_text != 'none' else
                   ', no target')
                + (f", trailing once +{s.arm_r:g}R" if s.trail_enabled else '')
                + ". An opposite break never flips a trade. Everything is closed at the flatten. "
                  "Backtested on forex only (roughly break-even) &mdash; paper only.")
        facts = [('Strategy', s.text()),
                 ('Instruments', ', '.join(s.symbols) + ' (quarterly contracts, auto-rolled)'),
                 ('Size', f"{s.futures_contracts:g} contract per trade")]
        return desc, facts

    def _report_session_fact(self):
        return ('Session', f"{self.s.session_text()} ET, flatten {_hm(self.s.flatten_at)} ET")

    # ---------------- per-contract session state ----------------
    def _contract_state(self, name):
        st = self.boxes.setdefault(name, {})
        st.setdefault('sessions', {})
        return st

    def entries_this_session(self, name, key):
        return int(self._contract_state(name)['sessions'].get(key, 0))

    def _count_entry(self, name, key):
        st = self._contract_state(name)
        st['sessions'][key] = st['sessions'].get(key, 0) + 1
        cutoff = (v1.now_et(self.now()) - timedelta(days=5)).strftime('%Y-%m-%d')
        st['sessions'] = {k: n for k, n in st['sessions'].items() if k.rsplit(' ', 1)[-1] >= cutoff}
        return st['sessions'][key]

    # ---------------- scanning (ORB-Bot-IBKR's, on the v2 frame) ----------------
    def frame(self, bars):
        return orbv2_frame(bars, self.s)

    def scan(self):
        now = self.now()
        if now < self.next_scan:
            return
        step = self.step
        boundary = datetime.min + ((now - datetime.min) // step) * step
        waiting = []
        for sym in self.s.symbols:
            name = self.s.instrument_map[sym]
            try:
                df = self.frame(self.client.candles(name, self.s.granularity, self.s.orb_candle_count))
            except (IbkrError, ValueError, KeyError) as e:
                logger.error(f"❌ {sym}: could not read {self.s.granularity} bars: {e}")
                waiting.append(sym)
                continue
            if df.empty:
                waiting.append(sym)
                continue
            last_open = df.index[-1].to_pydatetime()
            if last_open + step < boundary:
                waiting.append(sym)                    # IBKR has not served the bar just closed
                continue
            self.manage_trails(sym, name, df)
            self.consider(sym, name, df)
        if waiting and now < boundary + timedelta(seconds=orb1.RESCAN_WINDOW_SECONDS):
            self.next_scan = now + timedelta(seconds=orb1.RESCAN_SECONDS)
        else:
            self.next_scan = boundary + step + timedelta(seconds=self.s.orb_scan_delay)

    def consider(self, sym, name, df):
        r = df.iloc[-1]
        bar_open = df.index[-1].to_pydatetime()
        bar_time = f"{bar_open:{BAR_FMT}}"
        self.ranges[sym] = ', '.join(f"{lab} {lo:g}-{hi:g} {state}" for lab, (_, lo, hi, _n, _e, state)
                                     in session_ranges(df, self.s).items()) or '-'
        if (name, bar_time) in self.seen or not (r['new_buy'] or r['new_sell']):
            return False
        self.seen.add((name, bar_time))
        direction = 'LONG' if r['new_buy'] else 'SHORT'
        key = r['session_key']
        long_ = direction == 'LONG'
        what = (f"{r['session']} {direction} break, bar {r['et']:%H:%M} ET closed {r['Close']:g} "
                f"{'>' if long_ else '<'} range {'high' if long_ else 'low'} "
                f"{(r['or_high'] if long_ else r['or_low']):g} (range {r['or_low']:g}-{r['or_high']:g}), "
                f"stop {r['stop']:g}")
        closed_at = bar_open + self.step
        if (self.now() - closed_at).total_seconds() > self.s.startup_grace_seconds:
            logger.info(f"⏳ {sym}: {what} — bar closed {closed_at:%H:%M:%S}, too old to chase")
            return False
        st = self._contract_state(name)
        if st.get('last_bar_acted') and bar_time <= st['last_bar_acted']:
            return False
        if self._bot_trades(name):
            logger.info(f"⏭️  {sym}: {what} — already in a trade; an opposite break never flips it (hold)")
            return False
        n = self.entries_this_session(name, key)
        if n >= self.s.max_entries_per_session:
            self._event('skipped', sym, f"{what} — {n} entries in {key}, max {self.s.max_entries_per_session}",
                        'MAX/SESSION')
            return False
        st['last_bar_acted'] = bar_time
        self.last_signal_at = self.now()
        sig = {'sym': sym, 'name': name, 'direction': direction, 'bar_time': bar_time, 'bar_open': bar_open,
               'session': r['session'], 'key': key, 'close': float(r['Close']), 'stop': float(r['stop']),
               'tp1': float(r['tp1']), 'tp2': float(r['tp2']), 'tp3': float(r['tp3']),
               'or_h': float(r['or_high']), 'or_l': float(r['or_low']), 'what': what}
        logger.info(f"📡 {sym}: {what}")
        self._attempt(sig)
        self._save_state()
        return True

    def target_for(self, sig):
        return sig.get(self.s.take_profit_level) if self.s.take_profit_level in ('tp1', 'tp2', 'tp3') else None

    def open_trade(self, sig):
        """True = finished (filled, skipped or refused for good), False = try again."""
        c, s = self.client, self.s
        sym, name, direction = sig['sym'], sig['name'], sig['direction']
        if self._foreign_trades(name):
            self._event('failed', sym, f"an IBKR position on {name} is not this bot's (another bot or a "
                        f"manual trade) — leaving the contract alone")
            return True
        if not self.session_state()['trading_day']:
            return True
        if self.entries_this_session(name, sig['key']) >= s.max_entries_per_session:
            return True                                # a retry after an entry already counted
        pip = c.instrument(name).pip_size
        p = c.price(name)
        long_ = direction == 'LONG'
        side = 1 if long_ else -1
        fill = p.ask if long_ else p.bid
        stop = c._px(name, sig['stop'])
        target = self.target_for(sig)
        target = c._px(name, target) if target is not None else None
        if (stop >= p.bid) if long_ else (stop <= p.ask):
            self._event('failed', sym, f"range stop {stop:g} is through the market ({p.bid}/{p.ask}) — no trade")
            return True
        risk = abs(fill - stop)
        if target is not None:
            reward = (target - fill) * side
            if reward <= 0:
                self._event('skipped', sym, f"{direction} fill ~{fill} is already past the target {target:g} — no trade",
                            'PAST-TP')
                return True
            if reward / risk < s.min_rr_at_fill:
                self._event('skipped', sym, f"reward/risk at the fill {reward / risk:.2f} < {s.min_rr_at_fill:g} "
                            f"(fill ~{fill}, stop {stop:g}, target {target:g})", 'R/R')
                return True
        units = self.units_for(name, fill, stop)
        if units <= 0:
            self._event('failed', sym, f"cannot size {name} — check [Sizing]")
            return True
        risk_usd = units * risk * c.quote_home_rate(name)
        if s.max_risk_usd > 0 and risk_usd > s.max_risk_usd:
            self._event('skipped', sym, f"1R = ${risk_usd:,.2f} ({risk:g} pts x {units:g}) > MaxRiskUsd "
                        f"${s.max_risk_usd:,.2f} — range too wide", 'MAX-RISK')
            return True
        n = self.entries_this_session(name, sig['key'])
        row = {**self._et_row_stamp(), 'row_type': 'TRADE', 'wta_symbol': sym, 'instrument': name,
               'direction': direction, 'box': sig['key'], 'planned_entry': sig['close'],
               'stop_loss': c.round_price(name, stop), 'tp1': c.round_price(name, sig['tp1']),
               'tp2': c.round_price(name, sig['tp2']), 'units': f"{units:g}",
               'spread_pips': f"{p.spread / pip:.2f}", 'rule_tag': 'ORBv2',
               'rr': f"{(target - fill) * side / risk:.2f}" if target is not None else '',
               'dry_run': 'yes' if s.dry_run else '',
               'notes': f"{sig['session']} range {sig['or_l']:g}-{sig['or_h']:g} break bar {sig['bar_time']} "
                        f"stop {s.stop_mode} target {s.take_profit_level} entry #{n + 1} this session"}
        tgt_txt = f", target {target:g}" if target is not None else ', no target'
        if s.dry_run:
            self._count_entry(name, sig['key'])
            self.log.append({**row, 'exit_reason': 'DRY-RUN (not sent)'})
            self._event('skipped', sym, f"DRY RUN — would {direction} {units:g} {name} (~{fill}), stop {stop:g}"
                        f"{tgt_txt} (1R {risk:g} = ${risk_usd:,.2f})")
            return True
        try:
            result = c.market_order(name, side * units, stop_loss=stop, take_profit=target, tag=BOT_TAG,
                                    comment=f"ORBv2 {sym} {sig['key']} {direction} bar {sig['bar_time']}")
        except IbkrError as e:
            self._event('failed', sym, f"order rejected [{e.error_code}] {e}")
            return e.error_code not in RETRYABLE_ERRORS
        n = self._count_entry(name, sig['key'])
        filled = abs(result.units) or units
        entry = result.fill_price
        risk = abs(entry - stop)
        risk_usd = filled * risk * c.quote_home_rate(name)
        self.active[result.trade_id] = {
            'trade_id': result.trade_id, 'instrument': name, 'wta_symbol': sym, 'direction': direction,
            'units': filled, 'entry': entry, 'stop_loss': stop, 'take_profit': target, 'risk_price': risk,
            'risk_usd': risk_usd, 'trailing_armed': False, 'mfe_price': 0.0, 'box': sig['key'],
            'session': sig['session'], 'granularity': s.granularity,
            'opened_at': self.now().strftime('%Y-%m-%d %H:%M:%S'),
            'orb': {'direction': direction, 'entry': entry, 'risk': risk, 'stop': stop, 'armed': False,
                    'mfe_r': 0.0, 'last_bar': sig['bar_time']},
        }
        self._save_state()
        self.log.append({**row, 'trade_id': result.trade_id, 'actual_fill': entry, 'units': f"{filled:g}",
                         'risk_usd': f"{risk_usd:.2f}"})
        self._event('executed', sym, f"{direction} {filled:g} {name} @ {entry} (trade {result.trade_id}), "
                    f"stop {stop:g}{tgt_txt} (1R {risk:g} = ${risk_usd:,.2f}), {sig['key']} entry #{n}")
        return True

    # ---------------- exits ----------------
    def manage_trails(self, sym, name, df):
        """ORB-Bot-IBKR's bar-close trail — only when [Exits] TrailEnabled = true."""
        if self.s.trail_enabled:
            super().manage_trails(sym, name, df)

    def heartbeat(self, session):
        if not self.s.heartbeat_minutes:
            return
        now = self.now()
        if now < getattr(self, '_next_heartbeat', datetime.min):
            return
        self._next_heartbeat = now + timedelta(minutes=self.s.heartbeat_minutes)
        et = session['et']
        mins = et.hour * 60 + et.minute
        if not session['trading_day']:
            state = 'idle — not a trading day'
        elif mins >= self.s.flat_min:
            state = 'flattened — session over'
        else:
            live = [lab for lab, _, e, last, _ in self.s.sessions if _m(e) <= mins < _m(last)]
            state = (f"WATCHING for the first break ({', '.join(live)})" if live else
                     f"no entry window open; flatten {_hm(self.s.flatten_at)} ET")
        conn = 'connected' if self.client.is_connected() else 'NOT CONNECTED — retrying'
        last = f"{self.last_signal_at:%m-%d %H:%M}" if self.last_signal_at else 'none this run'
        rng = '; '.join(f"{sym} {self.ranges.get(sym, '-')}" for sym in self.s.symbols)
        logger.info(f"💓 alive {et:%a %H:%M} ET | IBKR {conn} | {state} | {rng} | last break {last} | "
                    f"open trades {len(self.active)}{' | DRY RUN' if self.s.dry_run else ''}")

    def cycle(self):
        connected = self.ensure_connected()
        session = self.session_state()
        if not connected:
            self.heartbeat(session)
            return
        today = self.now().strftime('%Y-%m-%d')
        if self.daily_risk.get('date') != today:
            self.daily_risk = {'date': today, 'total_risk': 0.0, 'trades': []}
            self.events = []
        self.monitor()                                 # book stop / target fills first
        if session['flatten_due']:
            if self.flattened_on != today:
                self.flatten_all(f"flatten {_hm(self.s.flatten_at)} ET (futures policy)")
                self.monitor()
                self.daily_report()
                self.flattened_on = today
            self.heartbeat(session)
            return
        if session['trading_day']:
            self.scan()
            self.retry_pending()
        self.heartbeat(session)

    def status(self):
        s = self.session_state()
        print(f"{s['et']:%a %Y-%m-%d %H:%M} ET | {self.s.text()} | dry run {self.s.dry_run}")
        for tid, st in self.active.items():
            print(f"  {tid} {st['instrument']} {st['direction']} {st['units']:g} @ {st['entry']} {st.get('box')} "
                  f"stop {st.get('stop_loss')} target {st.get('take_profit')} 1R {st.get('risk_price')}")
        if not self.active:
            print("  no tracked trades")


# ===================================================================
# MAIN
# ===================================================================
def main():
    ap = argparse.ArgumentParser(description='ORB v2 (range-stop opening-range breakout) on IBKR (MNQ / MES) '
                                             'via IB Gateway')
    ap.add_argument('--config', default=CONFIG_FILE)
    plat = ap.add_mutually_exclusive_group()
    plat.add_argument('--paper', action='store_const', const='paper', dest='platform')
    plat.add_argument('--live', action='store_const', const='live', dest='platform',
                      help='LIVE account — orders only if [IBKR] AllowLiveOrders = true')
    ap.add_argument('--status', action='store_true', help='print state and ranges, then exit')
    ap.add_argument('--signals', action='store_true', help='print ranges and the v2 replay, then exit')
    ap.add_argument('--days', type=int, default=5, help='days replayed by --signals (default 5)')
    ap.add_argument('--dry-run', action='store_true', help='force DryRun for this run')
    ap.add_argument('--once', action='store_true', help='one cycle, then exit')
    args = ap.parse_args()

    try:
        client = orb1.OrbIbkrClient.from_config([BASE_CONFIG_FILE, args.config], platform=args.platform,
                                                state_dir=HERE, book_tag='orbv2')
    except (ValueError, FileNotFoundError) as e:
        print(f"❌ {e}")
        return 2
    configure_paths(client.platform)
    if not args.signals:
        setup_logging()
    try:
        settings = Settings(client.config)
    except (ValueError, configparser.Error) as e:
        logger.error(f"❌ {e}")
        return 2
    if args.dry_run:
        settings.dry_run = True
    client.names = sorted({settings.instrument_map[s] for s in settings.symbols if s in settings.instrument_map})

    logger.info("=" * 78)
    logger.info(f"ORB-BOTv2 IBKR — {client.platform.upper()} — Gateway {client.host}:{client.port} clientId "
                f"{client.client_id} — {settings.symbols} on {settings.granularity} | {settings.text()} | "
                f"AI Key {settings.ai_key}")
    logger.info("⚠️ ORB v2 was backtested on forex only (roughly break-even); untested on MNQ / MES — paper only")
    logger.info("=" * 78)

    while True:
        try:
            client.connect()
            break
        except IbkrError as e:
            logger.error(f"❌ {e}")
            if args.once or args.status or args.signals or e.error_code in ('PLATFORM_MISMATCH', 'ACCOUNT'):
                return 1
            logger.info(f"   ⏳ retrying the Gateway in {settings.reconnect_seconds:g}s")
            time.sleep(settings.reconnect_seconds)
        except ImportError as e:
            logger.error(f"❌ {e}")
            return 2

    try:
        if args.signals:
            print_signals(client, settings, args.days)
            return 0
        shared = shared_account_conflicts(client.account_id, client.platform, settings.symbols)
        if shared and not args.status:
            who = '; '.join(f"{bot} ({', '.join(syms)})" for bot, syms in shared)
            msg = (f"account {client.account_id} is also used by {who}. IBKR nets each contract into one "
                   f"position, so the bots would block each other (each sees the other's position as foreign).")
            if not settings.allow_shared_account:
                logger.error(f"⛔ {msg} Give ORBv2 its own IBKR account ([IBKR] PaperAccountId / PaperPort in "
                             f"ORB-Botv2-IBKR.cfg), or set [IBKR] AllowSharedAccount = true. Refusing to start.")
                return 4
            logger.warning(f"⚠️ SHARED ACCOUNT (AllowSharedAccount = true): {msg}")

        bot = OrbV2IbkrBot(client, settings)
        try:
            if not bot.preflight():
                return 1
        except IbkrError as e:
            logger.error(f"❌ Preflight failed: {e}")
            return 1
        if args.status:
            bot.status()
            print_signals(client, settings, 1)
            return 0

        lock = v1.refuse_if_running(f"orbv2-{client.platform}-{client.account_id}")
        if lock is None:
            return 3
        try:
            if args.once:
                bot.cycle()
                bot.status()
                return 0
            while True:
                try:
                    bot.cycle()
                except KeyboardInterrupt:
                    raise
                except IbkrError as e:
                    logger.error(f"❌ IBKR error in cycle (continuing): {e}")
                except Exception as e:
                    logger.error(f"❌ Cycle error (continuing): {e}\n{traceback.format_exc()}")
                time.sleep(settings.poll_seconds)
        finally:
            lock.release()
    finally:
        client.disconnect()


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        logger.info("🛑 Stopped by user — open trades keep their IBKR stop / target until the next run or the flatten")
        sys.exit(0)
