#!/usr/bin/env python3
r"""
ORB-Bot-IBKR.py — the TradingView Pine strategy "MNQ ORB Momentum v2" trading MNQ and MES on
Interactive Brokers through IB GATEWAY (or TWS), on IBKR's official TWS API (ibkr_adapter.py).
Built on WTA-Bot-IBKR.py exactly as Supertrend-Bot-IBKR.py is (same Gateway, accounts, email,
trade book, trade log, daily report, flatten machinery); only the signal and the exits are ORB.

THE PINE STRATEGY, RULE BY RULE  (all times America/New_York, M5 bars, [ORB] inputs)
  RESET     per ET CALENDAR DATE (the v2 fix): the range and the entry count start fresh.
  RANGE     orH / orL = high / low of every bar that OPENS in [09:30, 09:30 + OrMinutes).
  ENTRY     a COMPLETE bar that opens at or after 09:30 + OrMinutes, inside RTH (< 16:00), before
            LastEntryET (14:00), while this bot is FLAT on that contract and fewer than
            MaxEntriesPerDay (2) entries were made today:
              LONG   close > orH          SHORT  close < orL
            VOLUME filter (on):  bar volume > VolumeMult (1.2) x SMA(volume, VolumeSmaLength 20)
            EMA filter (off):    close above / below EMA(EmaLength 50)
            Pine fills at that bar's close (process_orders_on_close); here a MARKET order is sent
            ScanDelaySeconds after the bar closes.
  STOP      R = StopAtrMult (1.0) x ATR(AtrLength 14, RMA). Stop = fill -/+ R, an IBKR server-side
            STP order placed on fill (Pine itself has no stop until the bar after entry).
  TRAIL     at each later bar close: MFE(R) = best (high - entry) / R (shorts: entry - low).
            Once MFE >= TrailArmR (0.5): stop -> at least breakeven, then every bar
            stop = max(stop, high - TrailDistanceR (0.5) x R)   (shorts mirrored, never loosened).
            The IBKR stop order is MODIFIED in place (it stays in its OCA group). If the new
            level is already through the market the trade is closed at market instead (Pine
            would fill at the next bar's open).
  TARGET    none — the stop, the trail or the flatten ends the trade.
  FLATTEN   everything at FlattenAtET (16:00, Pine's flatAt), then the daily report.

VALIDATION (the Pine header): MNQ +0.188R, MES -0.008R over 60 sessions, 0 of 4 markets
  significant. NOT VALIDATED — paper only, 1 contract.

BARS  IBKR TRADES bars with extended hours (what a TradingView futures chart shows by default),
  so ATR, the volume SMA and the EMA run over the overnight bars too. [ORB] RthBarsOnly = true
  computes them on 09:30-16:00 bars only (a chart set to RTH).

RESTART  a breakout is acted on only if its bar closed less than StartupGraceSeconds ago, and once
  per (contract, bar). The entry count, MFE, armed flag and current stop are saved, so a restart
  mid-trade carries on trailing. A trade adopted with no saved state trails from its IBKR stop.

ACCOUNT  ORB trades MNQ / MES like WTA-Bot-IBKR and Supertrend-Bot-IBKR. IBKR nets each contract
  into ONE position per account, so the bot REFUSES to start on an account either of them uses
  for the same contracts unless [IBKR] AllowSharedAccount = true. Give it its own (linked paper)
  account: [IBKR] PaperAccountId / PaperPort in ORB-Bot-IBKR.cfg.

SETTINGS  WTA-Bot-IBKR.cfg is read first, then ORB-Bot-IBKR.cfg overrides it.
SEPARATION  clientId 46 paper / 45 live; tag ORB-IBKR; trade book ibkr_trades_orb_<account>.json,
  state *_orb_ibkr_<platform>.json, logs ORB-IBKR-<platform>-YYYY-MM-DD.log, trade log
  ORB-IBKR-<platform>_trade_log_yymmdd.csv, reports in ORB-IBKR_reports\. Live sends nothing
  unless [IBKR] AllowLiveOrders = true.

Usage (bot venv):  ORB-Bot-IBKR.py [--paper | --live] [--status | --dry-run | --signals [--days N] | --once]
  --signals  today's range per contract + the Pine strategy replayed over the last N days of IBKR
             bars (compare with the TradingView Strategy Tester). Read only.
"""
import argparse
import configparser
import importlib.util
import logging
import math
import os
import sys
import time
import traceback
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

WTA_FILE = os.path.join(HERE, 'WTA-Bot-IBKR.py')
BASE_CONFIG_FILE = os.path.join(HERE, 'WTA-Bot-IBKR.cfg')
SUPERTREND_CONFIG_FILE = os.path.join(HERE, 'Supertrend-Bot-IBKR.cfg')
CONFIG_FILE = os.path.join(HERE, 'ORB-Bot-IBKR.cfg')

# WTA-Bot-IBKR.py as a library
v1 = sys.modules.get('wta_bot_ibkr')
if v1 is None:
    _spec = importlib.util.spec_from_file_location('wta_bot_ibkr', WTA_FILE)
    v1 = importlib.util.module_from_spec(_spec)
    sys.modules['wta_bot_ibkr'] = v1
    _spec.loader.exec_module(v1)

from ibkr_adapter import IbkrClient, IbkrError  # noqa: E402

BOT_TAG = 'ORB-IBKR'
v1.BOT_TAG = BOT_TAG                 # v1 reads these globals at call time
v1.REPORT_TITLE = 'ORB-Bot IBKR'
v1.wta.load_engine = lambda path: None      # v1's preflight loads the WTA engine; unused here

ET = v1.ET
logger = v1.logger
RETRYABLE_ERRORS = {'NOT_CONNECTED', 'TIMEOUT', 'NOT_FILLED', 'HANDSHAKE'}
RESCAN_SECONDS = 5
RESCAN_WINDOW_SECONDS = 90
BAR_FMT = '%Y-%m-%d %H:%M'
RTH_START, RTH_END = 9 * 60 + 30, 16 * 60


def configure_paths(platform):
    """v1's per-platform names, re-pointed at this bot's own files."""
    v1.configure_paths(platform)
    v1.FILE_TAG = f"ORB-IBKR-{platform}"
    v1.ACTIVE_TRADES_FILE = os.path.join(HERE, f'active_trades_orb_ibkr_{platform}.json')
    v1.BOXES_FILE = os.path.join(HERE, f'boxes_orb_ibkr_{platform}.json')
    v1.DAILY_RISK_FILE = os.path.join(HERE, f'daily_risk_orb_ibkr_{platform}.json')


class DailyFileHandler(v1.DailyFileHandler):
    def _path(self, day):
        return os.path.join(self.directory, f"ORB-IBKR-{v1.PLATFORM}-{day:%Y-%m-%d}.log")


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


def _hm(t):
    return f"{t[0]:02d}:{t[1]:02d}"


# ===================================================================
# Broker: the one write the adapter lacks — move a working stop in place
# ===================================================================
class OrbIbkrClient(IbkrClient):
    def modify_stop(self, trade_id, stop):
        """Move trade_id's hard stop (its SL order, OCA group untouched) to `stop`.
        Re-sending the same order id with a new auxPrice is IBKR's modify; a refusal arrives
        as an error on that id and leaves the old stop working. Raises IbkrError on refusal.
        If the stop is not working any more it is re-placed at the new level."""
        self._assert_can_write()
        self._ensure()
        t = self.book[str(trade_id)]
        px = self._px(t['instrument'], stop)
        oid = t['orders'].get('SL')
        if not self._working(oid):
            t['sl_price'] = px
            self._save_book()
            self.ensure_protection(trade_id, refresh=False)
            return 'replaced'
        rec = self._orders[oid]
        qty = abs(float(t.get('current_units', t['units'])))
        # A fresh order identical to _place_protection's (not IBKR's openOrder echo), same id
        order = self._base_order('SELL' if t['units'] > 0 else 'BUY', qty, 'STP', auxPrice=px,
                                 orderRef=self._ref(t, 'SL'), tif='GTC', outsideRth=True,
                                 ocaGroup=t['oca'], ocaType=1)
        with self._cv:
            rec['error'] = None
        self.app.placeOrder(oid, self._spec_for_trade(t).contract, order)
        self._wait(lambda: rec.get('error') is not None, 1.5)
        if rec.get('error') is not None:
            code, msg = rec['error']
            with self._cv:
                rec['error'] = None
            raise IbkrError(f"stop move to {px} refused [{code}] {msg}", error_code=str(code) or 'MODIFY_REJECTED')
        with self._cv:
            rec['order'] = order
        t['sl_price'] = px
        self._save_book()
        return 'modified'


# ===================================================================
# Settings
# ===================================================================
class Settings(v1.Settings):
    def __init__(self, cfg):
        super().__init__(cfg)
        sec = 'ORB'
        f = lambda k, d: cfg.getfloat(sec, k, fallback=d)                 # noqa: E731
        i = lambda k, d: cfg.getint(sec, k, fallback=d)                   # noqa: E731
        b = lambda k, d: cfg.getboolean(sec, k, fallback=d)               # noqa: E731
        g = lambda k, d: v1._unquote(cfg.get(sec, k, fallback=d) or d)    # noqa: E731
        # The Pine inputs
        self.or_minutes = i('OrMinutes', 15)
        self.max_entries = i('MaxEntriesPerDay', 2)
        self.atr_len = i('AtrLength', 14)
        self.stop_mult = f('StopAtrMult', 1.0)
        self.arm_r = f('TrailArmR', 0.5)
        self.trail_dist_r = f('TrailDistanceR', 0.5)
        self.use_ema = b('UseEma', False)
        self.ema_len = i('EmaLength', 50)
        self.use_vol = b('UseVolume', True)
        self.vol_len = i('VolumeSmaLength', 20)
        self.vol_mult = f('VolumeMult', 1.2)
        self.last_entry = v1._hhmm(g('LastEntryET', '14:00'), '14:00')
        self.flatten_at = v1._hhmm(g('FlattenAtET', '16:00'), '16:00')       # Pine flatAt
        # Bot runtime
        self.rth_bars_only = b('RthBarsOnly', False)
        self.orb_candle_count = i('CandleCount', 600)
        self.orb_scan_delay = f('ScanDelaySeconds', 5)
        self.startup_grace_seconds = f('StartupGraceSeconds', 120)
        self.retry_seconds = f('RetrySeconds', 15)
        self.retry_minutes = f('RetryForMinutes', 3)
        if not 5 <= self.or_minutes <= 90 or self.or_minutes % 5:
            raise ValueError("[ORB] OrMinutes must be 5..90 in steps of 5")
        if self.max_entries < 1 or self.atr_len < 1 or self.vol_len < 1 or self.ema_len < 1:
            raise ValueError("[ORB] MaxEntriesPerDay / AtrLength / VolumeSmaLength / EmaLength must be >= 1")
        if self.stop_mult <= 0 or self.arm_r <= 0 or self.trail_dist_r <= 0:
            raise ValueError("[ORB] StopAtrMult, TrailArmR and TrailDistanceR must be > 0")
        if self.granularity != 'M5':
            logger.warning(f"⚠️ [Signals] Granularity {self.granularity}: the Pine strategy was tested on M5")
        # The session the v1 machinery (heartbeat, flatten, report) uses, derived from the ORB inputs
        start = RTH_START + self.or_minutes
        self.entry_start = (start // 60, start % 60)
        self.no_new_entries_after = self.last_entry
        self.restrict_hours = True                   # ORB is session-bound by definition
        self.flatten_enabled = True
        self.flatten_futures = True
        self.allow_shared_account = cfg.getboolean('IBKR', 'AllowSharedAccount', fallback=False)

    @property
    def or_end(self):
        return RTH_START + self.or_minutes

    @property
    def last_entry_min(self):
        return self.last_entry[0] * 60 + self.last_entry[1]

    @property
    def flat_min(self):
        return self.flatten_at[0] * 60 + self.flatten_at[1]

    def text(self):
        filt = ', '.join([f"vol > {self.vol_mult:g}x SMA{self.vol_len}"] * self.use_vol
                         + [f"EMA{self.ema_len}"] * self.use_ema) or 'no filters'
        return (f"ORB {self.or_minutes}m | stop {self.stop_mult:g}xATR{self.atr_len} | trail arms "
                f"+{self.arm_r:g}R, {self.trail_dist_r:g}R behind | {filt} | max {self.max_entries}/day | "
                f"entries {_hm(self.entry_start)}-{_hm(self.last_entry)} ET, flatten {_hm(self.flatten_at)} ET")


def shared_account_conflicts(account, platform, symbols):
    """[(bot, [contracts])] that this bot would share on the same IBKR account. A blank
    account id in a cfg means 'the first account on the login', i.e. the same one."""
    out = []
    unq = lambda v: (v or '').strip().strip('"\'').strip()               # noqa: E731
    pre = 'Live' if platform == 'live' else 'Paper'
    for bot, paths in (('WTA-Bot-IBKR', [BASE_CONFIG_FILE]),
                       ('Supertrend-Bot-IBKR', [BASE_CONFIG_FILE, SUPERTREND_CONFIG_FILE])):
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
# Signals — the Pine script on IBKR bars
# ===================================================================
def orb_frame(bars, s):
    """IBKR candles -> per-bar Pine values, COMPLETE bars only, oldest first.
    Columns: Open High Low Close Volume, et (ET datetime), tod (minutes), day (ET date),
    atr, ema, vol_ok, or_h / or_l (today's range so far), or_ready, in_rth, long_sig / short_sig
    (the breakout condition WITHOUT the flat / entries-today checks, which belong to the caller)."""
    df = v1.wta.candles_to_frame(bars, complete_only=True)
    if df.empty:
        return df
    idx = df.index
    et = (idx.tz_convert(ET) if getattr(idx, 'tz', None) is not None
          else pd.DatetimeIndex([t.to_pydatetime().astimezone(ET) for t in idx]))
    df['et'] = et
    df['tod'] = et.hour * 60 + et.minute
    df['day'] = et.strftime('%Y-%m-%d')
    df['in_rth'] = (df['tod'] >= RTH_START) & (df['tod'] < RTH_END)
    if s.rth_bars_only:
        df = df[df['in_rth']].copy()
        if df.empty:
            return df
    h, l, c = df['High'].astype(float), df['Low'].astype(float), df['Close'].astype(float)
    v = df['Volume'].astype(float)
    tr = pd.concat([h - l, (h - c.shift(1)).abs(), (l - c.shift(1)).abs()], axis=1).max(axis=1)
    df['atr'] = tr.ewm(alpha=1 / s.atr_len, adjust=False).mean()            # ta.atr = RMA
    df['ema'] = c.ewm(span=s.ema_len, adjust=False).mean()
    vol_sma = v.rolling(s.vol_len, min_periods=s.vol_len).mean()
    df['vol_sma'] = vol_sma
    df['vol_ok'] = (v > vol_sma * s.vol_mult) if s.use_vol else True
    in_or = (df['tod'] >= RTH_START) & (df['tod'] < s.or_end)
    df['or_h'] = h.where(in_or).groupby(df['day']).cummax()
    df['or_l'] = l.where(in_or).groupby(df['day']).cummin()
    df['or_h'] = df.groupby('day')['or_h'].ffill()
    df['or_l'] = df.groupby('day')['or_l'].ffill()
    df['or_ready'] = df['or_h'].notna() & df['or_l'].notna() & (df['tod'] >= s.or_end)
    window = df['or_ready'] & df['in_rth'] & (df['tod'] < s.last_entry_min)
    df['long_sig'] = window & (c > df['or_h']) & df['vol_ok'] & ((c > df['ema']) if s.use_ema else True)
    df['short_sig'] = window & (c < df['or_l']) & df['vol_ok'] & ((c < df['ema']) if s.use_ema else True)
    return df


def trail_step(st, high, low, arm_r, trail_r):
    """One Pine trail update at a bar close (mutates st: entry, risk, stop, armed, mfe_r).
    Returns the new stop. Never loosens."""
    long_ = st['direction'] == 'LONG'
    R = st['risk']
    if long_:
        st['mfe_r'] = max(st.get('mfe_r', 0.0), (high - st['entry']) / R)
        if not st.get('armed') and st['mfe_r'] >= arm_r:
            st['armed'] = True
            st['stop'] = max(st['stop'], st['entry'])
        if st.get('armed'):
            st['stop'] = max(st['stop'], high - trail_r * R)
    else:
        st['mfe_r'] = max(st.get('mfe_r', 0.0), (st['entry'] - low) / R)
        if not st.get('armed') and st['mfe_r'] >= arm_r:
            st['armed'] = True
            st['stop'] = min(st['stop'], st['entry'])
        if st.get('armed'):
            st['stop'] = min(st['stop'], low + trail_r * R)
    return st['stop']


def simulate(df, s):
    """The Pine strategy replayed bar by bar, faithful to its execution model
    (process_orders_on_close, no stop on the bar after entry, stop fills at the stop or a
    worse open, flatten at the close of the first bar at/after flatAt). Gross, no costs.
    Returns [{day, dir, entry_time, entry, stop0, exit_time, exit, reason, r}]."""
    trades, pos, stop_live = [], None, None
    day, count = None, 0
    for t, r in df.iterrows():
        if r['day'] != day:
            day, count = r['day'], 0
        # 1. the working stop (set at the previous close) fills intrabar
        if pos is not None and stop_live is not None:
            long_ = pos['direction'] == 'LONG'
            if (r['Low'] <= stop_live) if long_ else (r['High'] >= stop_live):
                fill = min(r['Open'], stop_live) if long_ else max(r['Open'], stop_live)
                _close(trades, pos, r, fill, 'trail' if pos['armed'] else 'stop')
                pos = stop_live = None
        # 2. the script at this bar's close
        was_open = pos is not None
        if not was_open and count < s.max_entries and (r['long_sig'] or r['short_sig']):
            risk = s.stop_mult * r['atr']
            d = 'LONG' if r['long_sig'] else 'SHORT'
            pos = {'direction': d, 'entry': r['Close'], 'risk': risk, 'armed': False, 'mfe_r': 0.0,
                   'stop': r['Close'] - risk if d == 'LONG' else r['Close'] + risk,
                   'day': r['day'], 'entry_time': r['et']}
            pos['stop0'] = pos['stop']
            count += 1
        elif was_open:
            stop_live = trail_step(pos, r['High'], r['Low'], s.arm_r, s.trail_dist_r)
            if r['tod'] >= s.flat_min:
                _close(trades, pos, r, r['Close'], 'EOD')
                pos = stop_live = None
    return trades


def _close(trades, pos, r, px, reason):
    sign = 1 if pos['direction'] == 'LONG' else -1
    trades.append({'day': pos['day'], 'dir': pos['direction'], 'entry_time': pos['entry_time'],
                   'entry': pos['entry'], 'stop0': pos['stop0'], 'exit_time': r['et'], 'exit': px,
                   'reason': reason, 'r': sign * (px - pos['entry']) / pos['risk']})


def print_signals(client, s, days=5):
    """--signals / --status: today's range, the newest bar, and the Pine replay. Reads bars only."""
    count = max(s.orb_candle_count, int(days * 24 * 12) + 300)
    for sym in s.symbols:
        name = s.instrument_map.get(sym)
        try:
            spec = client.instrument(name)
            df = orb_frame(client.candles(name, s.granularity, count), s)
        except (IbkrError, ValueError, KeyError) as e:
            print(f"{sym:<6} {name}: {e}")
            continue
        if df.empty:
            print(f"{sym:<6} {spec.local_symbol}: no complete bars")
            continue
        last = df.iloc[-1]
        rng = (f"OR {last['or_l']:g} - {last['or_h']:g}" if last['or_ready']
               else 'range not formed yet' if pd.isna(last['or_h']) else
               f"range forming {last['or_l']:g} - {last['or_h']:g}")
        print(f"{sym:<6} {spec.local_symbol:<8} {last['day']} | {rng} | last closed bar {last['et']:%H:%M} ET "
              f"close {last['Close']:g} ATR {last['atr']:.2f} (1R stop {s.stop_mult * last['atr']:.2f}) "
              f"vol {last['Volume']:g} / need > {s.vol_mult * last['vol_sma']:.0f}")
        sims = simulate(df, s)
        first_day = sorted(df['day'].unique())[-days:][0] if days else df['day'].iloc[0]
        sims = [t for t in sims if t['day'] >= first_day]
        for t in sims:
            print(f"        {t['day']} {t['entry_time']:%H:%M} {t['dir']:<5} @ {t['entry']:<9g} stop {t['stop0']:<9.2f} "
                  f"-> {t['exit_time']:%H:%M} {t['exit']:<9.2f} {t['reason']:<5} {t['r']:+.2f}R")
        if sims:
            rs = [t['r'] for t in sims]
            print(f"        {len(rs)} trades since {first_day}: {sum(rs):+.2f}R total, {np.mean(rs):+.3f}R avg, "
                  f"{sum(r > 0 for r in rs) / len(rs):.0%} win (gross, no costs)")
        else:
            print(f"        no trades since {first_day}")


# ===================================================================
# THE BOT
# ===================================================================
class OrbIbkrBot(v1.WtaIbkrBot):
    def __init__(self, client, settings, now_fn=datetime.now, trade_log=None):
        super().__init__(client, settings, now_fn=now_fn, trade_log=trade_log)
        self.started_at = self.now()
        self.next_scan = datetime.min
        self.seen = set()               # (instrument, bar time) handled this run
        self.pending = {}               # instrument -> {sig, retry_at, give_up_at}
        self.ranges = {}                # sym -> text for the heartbeat
        self.last_signal_at = None

    def report_about(self):
        s = self.s
        desc = ("Trades the <b>opening-range breakout</b> of the Pine strategy &ldquo;MNQ ORB Momentum "
                f"v2&rdquo; on 5-minute IBKR bars. The range is the first {s.or_minutes} minutes after "
                "09:30 ET. A bar that closes above the range high (below the low) with expanded volume "
                "opens a long (short) with a 1&times;ATR stop; once the trade is "
                f"+{s.arm_r:g}R the stop moves to breakeven and then trails {s.trail_dist_r:g}R behind "
                "each bar's extreme. No target. Everything is closed at the flatten. "
                "NOT VALIDATED by its own backtest &mdash; paper only.")
        facts = [('Strategy', s.text()),
                 ('Instruments', ', '.join(s.symbols) + ' (quarterly contracts, auto-rolled)'),
                 ('Size', f"{s.futures_contracts:g} contract per trade")]
        return desc, facts

    # ---------------- per-contract day state ----------------
    def _day_state(self, name, day):
        st = self.boxes.setdefault(name, {})
        if st.get('day') != day:
            st.update({'day': day, 'entries': 0})
        return st

    # ---------------- scanning ----------------
    @property
    def step(self):
        return timedelta(seconds=self.s.granularity_seconds)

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
                df = orb_frame(self.client.candles(name, self.s.granularity, self.s.orb_candle_count), self.s)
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
        if waiting and now < boundary + timedelta(seconds=RESCAN_WINDOW_SECONDS):
            self.next_scan = now + timedelta(seconds=RESCAN_SECONDS)
        else:
            self.next_scan = boundary + step + timedelta(seconds=self.s.orb_scan_delay)

    def consider(self, sym, name, df):
        r = df.iloc[-1]
        bar_open = df.index[-1].to_pydatetime()
        bar_time = f"{bar_open:{BAR_FMT}}"
        day = self._day_state(name, r['day'])
        self.ranges[sym] = (f"{r['or_l']:g}-{r['or_h']:g}" if r['or_ready'] else
                            'forming' if r['in_rth'] and r['tod'] < self.s.or_end else '-')
        if (name, bar_time) in self.seen or not (r['long_sig'] or r['short_sig']):
            return False
        self.seen.add((name, bar_time))
        direction = 'LONG' if r['long_sig'] else 'SHORT'
        level = r['or_h'] if direction == 'LONG' else r['or_l']
        what = (f"{direction} breakout, bar {r['et']:%H:%M} ET closed {r['Close']:g} "
                f"{'>' if direction == 'LONG' else '<'} range {'high' if direction == 'LONG' else 'low'} "
                f"{level:g} (vol {r['Volume']:g} vs SMA {r['vol_sma']:.0f})")
        closed_at = bar_open + self.step
        if (self.now() - closed_at).total_seconds() > self.s.startup_grace_seconds:
            logger.info(f"⏳ {sym}: {what} — bar closed {closed_at:%H:%M:%S}, too old to chase")
            return False
        if day.get('last_bar_acted') and bar_time <= day['last_bar_acted']:
            return False
        if self._bot_trades(name):
            logger.info(f"⏭️  {sym}: {what} — already in a trade (Pine: flat only)")
            return False
        if day['entries'] >= self.s.max_entries:
            self._event('skipped', sym, f"{what} — {day['entries']} entries today, max {self.s.max_entries}",
                        'MAX/DAY')
            return False
        day['last_bar_acted'] = bar_time
        self.last_signal_at = self.now()
        sig = {'sym': sym, 'name': name, 'direction': direction, 'bar_time': bar_time,
               'bar_open': bar_open, 'close': float(r['Close']), 'atr': float(r['atr']),
               'or_h': float(r['or_h']), 'or_l': float(r['or_l']), 'what': what}
        logger.info(f"📡 {sym}: {what}")
        self._attempt(sig)
        self._save_state()
        return True

    def _attempt(self, sig):
        name = sig['name']
        try:
            done = self.open_trade(sig)
        except IbkrError as e:
            logger.error(f"❌ {sig['sym']}: {sig['direction']} entry hit an IBKR error: {e}")
            done = e.error_code not in RETRYABLE_ERRORS
        if done:
            self.pending.pop(name, None)
            return
        now = self.now()
        p = self.pending.setdefault(name, {'sig': sig, 'give_up_at': now + timedelta(minutes=self.s.retry_minutes)})
        p['retry_at'] = now + timedelta(seconds=self.s.retry_seconds)
        logger.warning(f"🔁 {sig['sym']}: {sig['direction']} entry not filled — retrying every "
                       f"{self.s.retry_seconds:g}s until {p['give_up_at']:%H:%M:%S}")

    def retry_pending(self):
        now = self.now()
        for name, p in list(self.pending.items()):
            if now >= p['give_up_at'] or self._bot_trades(name):
                self.pending.pop(name)
                if now >= p['give_up_at']:
                    self._event('failed', p['sig']['sym'], f"gave up on the {p['sig']['direction']} breakout "
                                f"after {self.s.retry_minutes:g} min")
            elif now >= p['retry_at']:
                self._attempt(p['sig'])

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
        pip = c.instrument(name).pip_size
        p = c.price(name)
        long_ = direction == 'LONG'
        side = 1 if long_ else -1
        fill = p.ask if long_ else p.bid
        risk = s.stop_mult * sig['atr']
        stop = fill - side * risk
        if (stop >= p.bid) if long_ else (stop <= p.ask):
            self._event('failed', sym, f"stop {stop:.2f} is through the market ({p.bid}/{p.ask}) — no trade")
            return True
        units = self.units_for(name, fill, stop)
        if units <= 0:
            self._event('failed', sym, f"cannot size {name} — check [Sizing]")
            return True
        day = self._day_state(name, self._et_day())
        row = {**self._et_row_stamp(), 'row_type': 'TRADE', 'wta_symbol': sym, 'instrument': name,
               'direction': direction, 'box': sig['bar_time'], 'planned_entry': sig['close'],
               'stop_loss': c.round_price(name, stop), 'units': f"{units:g}",
               'spread_pips': f"{p.spread / pip:.2f}", 'rule_tag': 'ORB',
               'dry_run': 'yes' if s.dry_run else '',
               'notes': f"OR {sig['or_l']:g}-{sig['or_h']:g} ATR {sig['atr']:.2f} R {risk:.2f} "
                        f"entry #{day['entries'] + 1} today"}
        if s.dry_run:
            day['entries'] += 1
            self.log.append({**row, 'exit_reason': 'DRY-RUN (not sent)'})
            self._event('skipped', sym, f"DRY RUN — would {direction} {units:g} {name} (~{fill}), stop "
                        f"{c.round_price(name, stop)} ({risk:.2f} = {s.stop_mult:g}xATR)")
            return True
        try:
            result = c.market_order(name, side * units, stop_loss=stop, tag=BOT_TAG,
                                    comment=f"ORB {sym} {direction} tf={s.granularity} bar {sig['bar_time']}")
        except IbkrError as e:
            self._event('failed', sym, f"order rejected [{e.error_code}] {e}")
            return e.error_code not in RETRYABLE_ERRORS
        day['entries'] += 1
        filled = abs(result.units) or units
        entry = result.fill_price
        stop = c._px(name, entry - side * risk)
        if abs(stop - float(c.book[result.trade_id]['sl_price'])) >= c.instrument(name).tick_size:
            try:                                      # re-anchor the stop to the real fill
                c.modify_stop(result.trade_id, stop)
            except IbkrError as e:
                stop = float(c.book[result.trade_id]['sl_price'])
                logger.warning(f"   ⚠️ {sym}: could not re-anchor the stop to the fill ({e}) — kept {stop}")
        risk_usd = filled * risk * c.quote_home_rate(name)
        self.active[result.trade_id] = {
            'trade_id': result.trade_id, 'instrument': name, 'wta_symbol': sym, 'direction': direction,
            'units': filled, 'entry': entry, 'stop_loss': stop, 'risk_price': risk, 'risk_usd': risk_usd,
            'trailing_armed': False, 'mfe_price': 0.0, 'box': sig['bar_time'], 'granularity': s.granularity,
            'opened_at': self.now().strftime('%Y-%m-%d %H:%M:%S'),
            'orb': {'direction': direction, 'entry': entry, 'risk': risk, 'stop': stop, 'armed': False,
                    'mfe_r': 0.0, 'last_bar': sig['bar_time']},
        }
        self._save_state()
        self.log.append({**row, 'trade_id': result.trade_id, 'actual_fill': entry, 'units': f"{filled:g}",
                         'stop_loss': c.round_price(name, stop), 'risk_usd': f"{risk_usd:.2f}"})
        self._event('executed', sym, f"{direction} {filled:g} {name} @ {entry} (trade {result.trade_id}), "
                    f"stop {c.round_price(name, stop)} (1R = {risk:.2f}), entry #{day['entries']} today")
        return True

    def _et_day(self):
        return v1.now_et(self.now()).strftime('%Y-%m-%d')

    # ---------------- the Pine trail, at each bar close ----------------
    def _orb_state(self, tid, st):
        """The trade's trail state; an adopted trade (restart without saved state) starts from
        its IBKR stop, unarmed, with R = |entry - stop|."""
        o = st.get('orb')
        if o is None:
            sl = st.get('stop_loss')
            if sl is None or (isinstance(sl, float) and math.isnan(sl)) or not st.get('entry'):
                return None
            risk = abs(st['entry'] - sl)
            if risk <= 0:
                return None
            opened = datetime.strptime(st['opened_at'], '%Y-%m-%d %H:%M:%S') if st.get('opened_at') else self.now()
            o = st['orb'] = {'direction': st['direction'], 'entry': st['entry'], 'risk': risk, 'stop': sl,
                             'armed': False, 'mfe_r': 0.0,
                             'last_bar': f"{datetime.min + ((opened - datetime.min) // self.step) * self.step:{BAR_FMT}}"}
            st['risk_price'] = risk
            logger.warning(f"⚠️ {st.get('wta_symbol')} trade {tid}: no saved trail state — trailing from "
                           f"its IBKR stop {sl} (1R = {risk:.2f})")
        return o

    def manage_trails(self, sym, name, df):
        for tid, st in list(self.active.items()):
            if st['instrument'] != name:
                continue
            o = self._orb_state(tid, st)
            if o is None:
                continue
            before = o['stop']
            new_bars = [(t, r) for t, r in df.iterrows() if f"{t:{BAR_FMT}}" > o['last_bar']]
            for t, r in new_bars:
                trail_step(o, float(r['High']), float(r['Low']), self.s.arm_r, self.s.trail_dist_r)
                o['last_bar'] = f"{t:{BAR_FMT}}"
                if o['armed'] and not st.get('trailing_armed'):
                    st['trailing_armed'] = True
                    logger.info(f"🎯 {sym} trade {tid} reached +{o['mfe_r']:.2f}R — stop to breakeven, "
                                f"trailing {self.s.trail_dist_r:g}R behind each bar")
            st['mfe_price'] = max(st.get('mfe_price', 0.0), o['mfe_r'] * o['risk'])
            tick = self.client.instrument(name).tick_size
            new = self.client._px(name, o['stop'])
            if new_bars and abs(new - before) >= tick - 1e-12:
                self._move_stop(sym, tid, st, o, before, new)
        self._save_state()

    def _move_stop(self, sym, tid, st, o, before, new):
        long_ = o['direction'] == 'LONG'
        locked = ((new - o['entry']) if long_ else (o['entry'] - new)) / o['risk']
        if self.s.dry_run:
            logger.info(f"   🧪 DRY RUN — would move {sym} trade {tid} stop {before:g} → {new:g} ({locked:+.2f}R)")
            st['stop_loss'] = new
            return
        p = self.client.price(st['instrument'])
        if (new >= p.bid) if long_ else (new <= p.ask):
            logger.info(f"🔻 {sym} trade {tid}: new stop {new:g} is through the market ({p.bid}/{p.ask}) — "
                        f"closing at market (Pine fills at the next open)")
            self.close_bot_trade(tid, 'trailing stop' if o['armed'] else 'stop loss')
            return
        try:
            self.client.modify_stop(tid, new)
            st['stop_loss'] = new
            logger.info(f"🔼 {sym} trade {tid} stop {before:g} → {new:g} (locks {locked:+.2f}R, "
                        f"MFE {o['mfe_r']:.2f}R)")
        except IbkrError as e:
            o['stop'] = before                       # retried at the next bar close
            logger.error(f"❌ {sym} trade {tid}: could not move the stop to {new:g}: {e} — {before:g} kept")

    # ---------------- management ----------------
    def record_closed(self, tid, close_result=None):
        st = self.active.get(tid) or {}
        o = st.get('orb') or {}
        if not st.get('pending_exit_reason') and (self.client.book.get(tid) or {}).get('exit_role') == 'SL':
            st['pending_exit_reason'] = 'trailing stop' if o.get('armed') else 'stop loss'
        return super().record_closed(tid, close_result)

    def monitor(self):
        """Books exits that happened at IBKR (stop fills) and re-places a dropped stop."""
        if not self.active:
            return
        self._guard_exits()
        open_ids = {t['id'] for t in self._bot_trades()}
        for tid in list(self.active):
            if tid not in open_ids:
                self.record_closed(tid)
        self._save_state()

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
        elif mins < RTH_START:
            state = f"waiting for the 09:30 ET open"
        elif mins < self.s.or_end:
            state = f"building the {self.s.or_minutes}-min range"
        elif mins < self.s.last_entry_min:
            state = 'WATCHING for breakouts'
        elif mins < self.s.flat_min:
            state = f"no new entries; flatten {_hm(self.s.flatten_at)} ET"
        else:
            state = 'session over'
        def entries(sym):
            st = self.boxes.get(self.s.instrument_map[sym]) or {}
            return st.get('entries', 0) if st.get('day') == self._et_day() else 0
        days = ', '.join(f"{sym} {self.ranges.get(sym, '-')} ({entries(sym)}/{self.s.max_entries})"
                         for sym in self.s.symbols)
        conn = 'connected' if self.client.is_connected() else 'NOT CONNECTED — retrying'
        last = f"{self.last_signal_at:%m-%d %H:%M}" if self.last_signal_at else 'none this run'
        logger.info(f"💓 alive {et:%a %H:%M} ET | IBKR {conn} | {state} | ranges {days} | last breakout "
                    f"{last} | open trades {len(self.active)}{' | DRY RUN' if self.s.dry_run else ''}")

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
        self.monitor()                                 # book stop fills first: Pine re-enters when flat
        if session['flatten_due']:
            if self.flattened_on != today:
                self.flatten_all(f"flatten {_hm(self.s.flatten_at)} ET (Pine flatAt)")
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
            o = st.get('orb') or {}
            print(f"  {tid} {st['instrument']} {st['direction']} {st['units']:g} @ {st['entry']} stop "
                  f"{st.get('stop_loss')} 1R {o.get('risk', st.get('risk_price'))} armed={o.get('armed')} "
                  f"MFE {o.get('mfe_r', 0):.2f}R")
        if not self.active:
            print("  no tracked trades")


# ===================================================================
# MAIN
# ===================================================================
def main():
    ap = argparse.ArgumentParser(description='MNQ ORB Momentum v2 on IBKR (MNQ / MES) via IB Gateway')
    ap.add_argument('--config', default=CONFIG_FILE)
    plat = ap.add_mutually_exclusive_group()
    plat.add_argument('--paper', action='store_const', const='paper', dest='platform')
    plat.add_argument('--live', action='store_const', const='live', dest='platform',
                      help='LIVE account — orders only if [IBKR] AllowLiveOrders = true')
    ap.add_argument('--status', action='store_true', help='print state and ranges, then exit')
    ap.add_argument('--signals', action='store_true', help='print ranges and the Pine replay, then exit')
    ap.add_argument('--days', type=int, default=5, help='days replayed by --signals (default 5)')
    ap.add_argument('--dry-run', action='store_true', help='force DryRun for this run')
    ap.add_argument('--once', action='store_true', help='one cycle, then exit')
    args = ap.parse_args()

    try:
        client = OrbIbkrClient.from_config([BASE_CONFIG_FILE, args.config], platform=args.platform,
                                           state_dir=HERE, book_tag='orb')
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
    logger.info(f"ORB-BOT IBKR — {client.platform.upper()} — Gateway {client.host}:{client.port} clientId "
                f"{client.client_id} — {settings.symbols} on {settings.granularity} | {settings.text()} | "
                f"{'RTH' if settings.rth_bars_only else 'ETH'} bars | AI Key {settings.ai_key}")
    logger.info("⚠️ Pine header: NOT VALIDATED (MNQ +0.188R, MES -0.008R, 0 of 4 markets significant) — paper only")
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
                logger.error(f"⛔ {msg} Give ORB its own IBKR account ([IBKR] PaperAccountId / PaperPort in "
                             f"ORB-Bot-IBKR.cfg), or set [IBKR] AllowSharedAccount = true. Refusing to start.")
                return 4
            logger.warning(f"⚠️ SHARED ACCOUNT (AllowSharedAccount = true): {msg}")

        bot = OrbIbkrBot(client, settings)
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

        lock = v1.refuse_if_running(f"orb-{client.platform}-{client.account_id}")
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
        logger.info("🛑 Stopped by user — open trades keep their IBKR stop until the next run or the flatten")
        sys.exit(0)
