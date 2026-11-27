#!/usr/bin/env python3
r"""
ICT-Silver-Bullet.py — the ICT NY-AM Silver Bullet + SMT divergence model on CME index futures
(MNQ / MES by default; any quarterly pair, e.g. the E-nanos NNQ / NES), through IB GATEWAY on the official TWS API (ibkr_adapter.py). PAPER ONLY.

THE RULES live in ict_signals.py, the same module backtests\ict\backtest_silver_bullet.py runs
(2025-11-18..2026-11-18: 69 trades, +$2,541 at 1 contract, PF 1.64; out-of-sample 14 trades,
+$1,129 — a small sample, t ~ 1.7). In short:
  * liquidity = prior RTH high/low, overnight high/low, 09:30-10:00 high/low
  * a sweep of one side, then (10:00-11:00 ET) a 1-min close through the last fractal swing with
    a displacement bar >= 1 x ATR14, leaving a fair value gap
  * SMT: the other index did NOT take the same level  (needs BOTH symbols of each pair in
    [ICT] SMTPairs, default MNQ:MES; e.g. "MNQ:MES, NNQ:NES")
  * entry at the FVG near edge, stop 1 tick past the sweep extreme (the contract's own minTick
    from IBKR: 0.25 MNQ/MES, 0.5 NNQ/NES), target the next liquidity
    pool (>= 1R, <= 5R; 2R if none). One trade per contract per day.

HOW THE BOT TRADES IT  (all times America/New_York)
  09:30-16:00 the only hours it does anything. Before 09:30 and after the close it is idle.
  Every 1-min bar close (+ScanDelaySeconds) it re-reads the day's 1-min IBKR bars and replays the
     rules from 09:30 with ict_signals.scan(): the result is the set of limit orders the backtest
     would be working right now.
  Between bar closes it polls the quote: when the bid is a tick through a short order's entry (the
     ask a tick under a long's), it sends a MARKET order with the stop and target attached in one OCA group
     (market_order(stop_loss, take_profit)). The limit is emulated, not rested at IBKR, so the
     fill is at or better than the backtest's limit price unless the market gaps. If the replay
     shows a fill on the bar that just closed and the bot missed the touch, it enters at once
     if the price is still between stop and target; an older missed fill is logged, not chased.
  11:00 no new entries.  16:00 every bot trade closed at market, then the daily report (saved to
     [Report] Directory and e-mailed via WTA-Bot-IBKR.cfg's [Email]).

ACCOUNT  IBKR nets each contract into one position per account, so this bot needs its OWN paper
  account: [IBKR] PaperAccountId / PaperPort in ICT-Silver-Bullet.cfg. Blank = refuses to start.
  It also refuses an account another IBKR bot trades any of its symbols on, and refuses --live outright.

SEPARATION  clientId 56 (paper); tag ICT-SB-IBKR; book ibkr_trades_ictsb_<account>.json; state
  *_ictsb_ibkr_paper.json; logs ICT-SB-IBKR-paper-YYYY-MM-DD.log; trade log
  ICT-SB-IBKR-paper_trade_log_yymmdd.csv; reports in ICT-SB-IBKR_reports\.

Usage (bot venv):  ICT-Silver-Bullet.py [--paper] [--status | --dry-run | --signals [--days N] | --once]
  --signals  the rules replayed on IBKR's recent 1-min bars, per day and contract (gross). Read only.
"""
import argparse
import configparser
import dataclasses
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
orb1 = sys.modules.get('orb_bot_ibkr')
if orb1 is None:
    _spec = importlib.util.spec_from_file_location('orb_bot_ibkr', ORB1_FILE)
    orb1 = importlib.util.module_from_spec(_spec)
    sys.modules['orb_bot_ibkr'] = orb1
    _spec.loader.exec_module(orb1)
v1 = orb1.v1

import ict_signals as ict  # noqa: E402
import ibkr_adapter as ia  # noqa: E402
from ibkr_adapter import IbkrError  # noqa: E402

BASE_CONFIG_FILE = orb1.BASE_CONFIG_FILE                     # WTA-Bot-IBKR.cfg
CONFIG_FILE = os.path.join(HERE, 'ICT-Silver-Bullet.cfg')

BOT_TAG = 'ICT-SB-IBKR'
v1.BOT_TAG = BOT_TAG
v1.REPORT_TITLE = 'ICT Silver Bullet IBKR'

ET = v1.ET
logger = v1.logger
RETRYABLE_ERRORS = orb1.RETRYABLE_ERRORS
_hm = orb1._hm
START_MIN, ENTRY_END_MIN = ict.RTH_OPEN, ict.WIN_CLOSE      # 09:30, 11:00
BAR_WAIT_SECONDS = 60          # how long after a bar close to keep asking IBKR for it
RESCAN_SECONDS = 3

# Every other IBKR bot, by its LAYERED cfg (a blank account = that bot cannot start, skipped)
OTHER_BOTS = (
    ('WTA-Bot-IBKR / WTA-Bot2-IBKR', ('WTA-Bot-IBKR.cfg',)),
    ('Supertrend-Bot-IBKR / Supertrend-Bot2-IBKR', ('WTA-Bot-IBKR.cfg', 'Supertrend-Bot-IBKR.cfg')),
    ('ORB-Bot-IBKR / ORB-Bot2-IBKR', ('WTA-Bot-IBKR.cfg', 'ORB-Bot-IBKR.cfg')),
    ('ORB-Botv2-IBKR / ORB-Botv3-IBKR', ('WTA-Bot-IBKR.cfg', 'ORB-Botv2-IBKR.cfg')),
    ('ORB-Botv4-IBKR', ('WTA-Bot-IBKR.cfg', 'ORB-Botv4-IBKR.cfg')),
    ('WTA-Bot3 MES-H1', ('WTA-Bot-IBKR.cfg', 'WTA-Bot3-MES-H1.cfg')),
    ('WTA-Bot3 MNQ-H1', ('WTA-Bot-IBKR.cfg', 'WTA-Bot3-MNQ-H1.cfg')),
)


def _unq(v):
    return (v or '').strip().strip('"\'').strip()


DEFAULT_SMT_PAIRS = 'MNQ:MES'


def parse_smt_pairs(raw):
    """[ICT] SMTPairs 'MNQ:MES, NNQ:NES' -> {'MNQ': 'MES', 'MES': 'MNQ', 'NNQ': 'NES', 'NES': 'NNQ'}.
    Each symbol's SMT partner is the OTHER index of its pair; a symbol may sit in one pair only."""
    out = {}
    for item in _unq(raw).replace(';', ',').split(','):
        if not item.strip():
            continue
        parts = [p.strip().upper() for p in item.replace('/', ':').replace('-', ':').split(':')]
        if len(parts) != 2 or not all(parts) or parts[0] == parts[1]:
            raise ValueError(f"[ICT] SMTPairs {item.strip()!r}: expected two different symbols, e.g. MNQ:MES")
        a, b = parts
        for x in (a, b):
            if x in out:
                raise ValueError(f"[ICT] SMTPairs: {x} is in more than one pair")
        out[a], out[b] = b, a
    return out


def pairs_text(partner):
    seen, out = set(), []
    for a, b in partner.items():
        if a not in seen:
            seen |= {a, b}
            out.append(f"{a}/{b}")
    return ', '.join(out)


def shared_account_conflicts(account, platform, symbols, bots=OTHER_BOTS, directory=HERE):
    out = []
    pre = 'Live' if platform == 'live' else 'Paper'
    for bot, files in bots:
        paths = [os.path.join(directory, f) for f in files]
        if not os.path.isfile(paths[-1]):
            continue
        cfg = configparser.ConfigParser(inline_comment_prefixes=(';', '#'), interpolation=None)
        cfg.read(paths, encoding='utf-8')
        other = _unq(cfg.get('IBKR', f'{pre}AccountId', fallback=''))
        syms = {s.strip().upper() for s in
                _unq(cfg.get('Trading', 'SymbolsToTrade', fallback=v1.DEFAULT_SYMBOLS)).split(',') if s.strip()}
        if not other or (account and other != account):
            continue
        both = sorted(syms & {s.upper() for s in symbols})
        if both:
            out.append((bot, both))
    return out


def configure_paths(platform):
    v1.configure_paths(platform)
    v1.FILE_TAG = f"ICT-SB-IBKR-{platform}"
    v1.ACTIVE_TRADES_FILE = os.path.join(HERE, f'active_trades_ictsb_ibkr_{platform}.json')
    v1.BOXES_FILE = os.path.join(HERE, f'boxes_ictsb_ibkr_{platform}.json')
    v1.DAILY_RISK_FILE = os.path.join(HERE, f'daily_risk_ictsb_ibkr_{platform}.json')


class DailyFileHandler(v1.DailyFileHandler):
    def _path(self, day):
        return os.path.join(self.directory, f"ICT-SB-IBKR-{v1.PLATFORM}-{day:%Y-%m-%d}.log")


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
class Settings(v1.Settings):
    def __init__(self, cfg):
        super().__init__(cfg)
        sec = 'ICT'
        f = lambda k, d: cfg.getfloat(sec, k, fallback=d)                 # noqa: E731
        i = lambda k, d: cfg.getint(sec, k, fallback=d)                   # noqa: E731
        b = lambda k, d: cfg.getboolean(sec, k, fallback=d)               # noqa: E731
        g = lambda k, d: _unq(cfg.get(sec, k, fallback=d) or d).lower()   # noqa: E731
        self.params = ict.Params(disp=f('Displacement', 1.0), entry=g('Entry', 'edge'),
                                 target=g('Target', 'liq'), smt=b('SMT', True))
        if self.params.entry not in ('edge', 'ce') or self.params.target not in ('liq', 'rr2'):
            raise ValueError("[ICT] Entry must be edge|ce and Target liq|rr2")
        if self.params.disp < 0:
            raise ValueError("[ICT] Displacement must be >= 0")
        self.max_entries_per_day = i('MaxEntriesPerDay', 1)
        self.max_risk_usd = f('MaxRiskUsd', 0.0)
        self.context_span = _unq(cfg.get(sec, 'ContextSpan', fallback='4 D')).upper()   # first read of the day
        self.recent_bars = i('RecentBars', 180)          # each later read, merged into the day's bars
        self.orb_scan_delay = f('ScanDelaySeconds', 3)
        self.startup_grace_seconds = f('StartupGraceSeconds', 120)
        self.retry_seconds = f('RetrySeconds', 10)
        self.retry_minutes = f('RetryForMinutes', 2)
        self.arm_r = self.trail_dist_r = 1.0             # read by ORB-Bot-IBKR's machinery; no trail here
        if self.granularity != 'M1':
            raise ValueError(f"[Signals] Granularity {self.granularity}: the Silver Bullet runs on M1")
        syms = {s.upper() for s in self.symbols}
        # SMT partner per symbol (USER 2026-11-20: configurable, e.g. E-nano NNQ:NES)
        self.smt_partner = parse_smt_pairs(cfg.get(sec, 'SMTPairs', fallback=DEFAULT_SMT_PAIRS)
                                           or DEFAULT_SMT_PAIRS)
        if self.params.smt:
            for sym in sorted(syms):
                other = self.smt_partner.get(sym)
                if other is None:
                    raise ValueError(f"[ICT] SMT = true: {sym} has no partner in [ICT] SMTPairs "
                                     f"({pairs_text(self.smt_partner) or 'empty'})")
                if other not in syms:
                    raise ValueError(f"[ICT] SMT = true: {sym}'s SMT partner {other} must also be in "
                                     f"[Trading] SymbolsToTrade")
        # the trading day: 09:30 to the 16:00 close-out (user, 11/19)
        self.entry_start = (9, 30)
        self.no_new_entries_after = (11, 0)
        self.restrict_hours = True
        self.flatten_enabled = True
        self.flatten_futures = True
        self.allow_shared_account = cfg.getboolean('IBKR', 'AllowSharedAccount', fallback=False)

    def smt_pairs_text(self):
        """The configured pairs that are actually traded."""
        syms = {s.upper() for s in self.symbols}
        return pairs_text({a: b for a, b in self.smt_partner.items() if a in syms})

    @property
    def flat_min(self):
        return self.flatten_at[0] * 60 + self.flatten_at[1]

    def text(self):
        p = self.params
        return (f"Silver Bullet 10:00-11:00 ET | displacement {p.disp:g}xATR | entry FVG {p.entry} | "
                f"target {p.target} | SMT {('on (' + self.smt_pairs_text() + ')') if p.smt else 'off'} | max {self.max_entries_per_day}/day | "
                f"{'risk cap $' + format(self.max_risk_usd, ',.0f') if self.max_risk_usd > 0 else 'no risk cap'} | "
                f"active 09:30-{_hm(self.flatten_at)} ET, close-out {_hm(self.flatten_at)} ET")


# ===================================================================
# Bars
# ===================================================================
class IctClient(orb1.OrbIbkrClient):
    def candles_span(self, name, duration, timeout=120.0):
        """candles() with an explicit IBKR durationStr ('4 D') and a longer timeout. The adapter pads
        1-min requests to 7+ days (its weekend / holiday margin), which IBKR can take > 30 s to serve."""
        spec = self.instrument(name)
        bars = self._request(lambda rid: self.app.reqHistoricalData(
            rid, spec.contract, '', duration, '1 min', 'TRADES', 0, 2, False, []),
            timeout=timeout, what=f"{name} 1 min history ({duration})")
        now = datetime.now()
        out = []
        for b in bars:
            when = ia.parse_ibkr_time(b.date)
            if when is None:
                continue
            out.append({'time': when, 'open': float(b.open), 'high': float(b.high), 'low': float(b.low),
                        'close': float(b.close), 'volume': ia._f(b.volume), 'complete': when + timedelta(minutes=1) <= now})
        return out


def candles_to_df(bars):
    """adapter candles (naive LOCAL bar-open time) -> epoch,o,h,l,c,volume of COMPLETE bars."""
    rows = [(int(b['time'].astimezone().timestamp()), b['open'], b['high'], b['low'], b['close'], b['volume'])
            for b in bars if b.get('complete')]
    return pd.DataFrame(rows, columns=['epoch', 'o', 'h', 'l', 'c', 'volume'])


def merge_bars(old, new):
    if old is None or old.empty:
        return new.sort_values('epoch').reset_index(drop=True)
    df = pd.concat([old, new]).drop_duplicates('epoch', keep='last')
    return df.sort_values('epoch').reset_index(drop=True)


def params_for(client, params, name):
    """params with `tick` = this contract's minTick from IBKR (MNQ/MES 0.25, NES/NNQ 0.5)."""
    tick = getattr(client.instrument(name), 'min_tick', None)
    try:
        tick = float(tick)
    except (TypeError, ValueError):
        return params
    return dataclasses.replace(params, tick=tick) if tick > 0 else params


def exit_of(D, tr, tick=ict.TICK):
    """Gross exit of a replayed fill (same rules as the backtest, no costs): (price, why, R)."""
    h, l, c = D['h'], D['l'], D['c']
    sgn = -1 if tr['side'] == 'short' else 1
    for t in range(tr['fill'], len(h)):
        if (sgn < 0 and h[t] >= tr['stop']) or (sgn > 0 and l[t] <= tr['stop']):
            px, why = tr['stop'], 'stop'; break
        if t > tr['fill'] and ((sgn < 0 and l[t] <= tr['target'] - tick) or
                               (sgn > 0 and h[t] >= tr['target'] + tick)):
            px, why = tr['target'], 'target'; break
    else:
        px, why = c[-1], ('flat1600' if D['m'][-1] >= 959 else 'open')
    return px, why, sgn * (px - tr['entry']) / tr['risk']


def _mtxt(minute):
    return f"{int(minute) // 60:02d}:{int(minute) % 60:02d}"


def print_signals(client, s, days=5):
    """--signals: the rules replayed per day on IBKR's 1-min bars. Reads bars only."""
    frames = {}
    for sym in s.symbols:
        name = s.instrument_map[sym]
        frames[sym] = ict.prepare(candles_to_df(client.candles_span(name, f"{int(days * 7 / 5) + 3} D", 300.0)))
        print(f"{sym:<4} {client.instrument(name).local_symbol}: {len(frames[sym])} complete 1-min bars")
    days_by = {sym: ict.build_days(df, min_rth_bars=1) for sym, df in frames.items()}
    all_days = sorted(set().union(*[set(d) for d in days_by.values()]))[-days:]
    tot = []
    for d in all_days:
        for sym in s.symbols:
            other = s.smt_partner.get(sym.upper())
            D = days_by[sym].get(d)
            if D is None:
                print(f"  {d} {sym}: no day context"); continue
            p = params_for(client, s.params, s.instrument_map[sym])
            fill, pending = ict.scan(D, days_by.get(other, {}).get(d), p)
            if fill:
                px, why, r = exit_of(D, fill, p.tick)
                tot.append(r)
                print(f"  {d} {sym}: {fill['side'].upper():<5} fill {_mtxt(D['m'][fill['fill']])} @ {fill['entry']:.2f} "
                      f"stop {fill['stop']:.2f} target {fill['target']:.2f} (swept {','.join(fill['sweep'])}) "
                      f"-> {why} {px:.2f} {r:+.2f}R")
            else:
                w = '; '.join(f"{o['side']} @ {o['entry']:.2f} stop {o['stop']:.2f}" for o in pending)
                print(f"  {d} {sym}: no trade" + (f" (unfilled at the last bar: {w})" if w else ''))
    if tot:
        print(f"  {len(tot)} trades: {sum(tot):+.2f}R, avg {np.mean(tot):+.3f}R, "
              f"{sum(r > 0 for r in tot) / len(tot):.0%} win (gross)")


# ===================================================================
# THE BOT
# ===================================================================
class IctSilverBulletBot(orb1.OrbIbkrBot):
    def __init__(self, client, settings, now_fn=datetime.now, trade_log=None):
        super().__init__(client, settings, now_fn=now_fn, trade_log=trade_log)
        self.bars = {}                  # sym -> merged 1-min DataFrame (epoch,o,h,l,c,volume)
        self.bars_day = None            # ET date the context was read for
        self.working = {}               # sym -> [orders ict.scan says are working now]
        self.status_txt = {}            # sym -> heartbeat text

    def report_about(self):
        s = self.s
        desc = ("Trades the <b>ICT NY-AM Silver Bullet</b> on 1-minute IBKR bars: after a sweep of the "
                "prior-day, overnight or 09:30-10:00 high/low, a 10:00-11:00 ET market-structure shift with "
                f"displacement (&ge; {s.params.disp:g}&times;ATR) leaves a fair value gap; the entry is the gap's "
                f"{'near edge' if s.params.entry == 'edge' else 'midpoint'}, the stop 1 tick past the sweep, the "
                f"target {'the next liquidity pool (1-5R)' if s.params.target == 'liq' else '2R'}"
                + (f". <b>SMT</b>: only when the paired indices ({s.smt_pairs_text()}) disagree "
                   "(one took the level, the other did not)"
                   if s.params.smt else '')
                + ". One trade per contract per day; everything is closed at 16:00 ET. Backtest 11/2025-11/2026: "
                  "69 trades, +$2,541 (14 out-of-sample, +$1,129) &mdash; a small sample; paper only.")
        facts = [('Strategy', s.text()),
                 ('Instruments', ', '.join(s.symbols) + ' (quarterly contracts, auto-rolled)'),
                 ('Size', f"{s.futures_contracts:g} contract per trade")]
        return desc, facts

    def _report_session_fact(self):
        return ('Session', f"active 09:30-{_hm(self.s.flatten_at)} ET, entries 10:00-11:00, "
                           f"close-out {_hm(self.s.flatten_at)} ET")

    # ---------------- per-contract day state ----------------
    def _day(self, name):
        st = self.boxes.setdefault(name, {})
        today = self._et_day()
        if st.get('day') != today:
            st.update({'day': today, 'entries': 0, 'done': '', 'fired': []})
        return st

    def _minutes(self):
        et = v1.now_et(self.now())
        return et.hour * 60 + et.minute

    # ---------------- bars ----------------
    def _read_bars(self, sym):
        name = self.s.instrument_map[sym]
        today = self._et_day()
        if self.bars_day != today:
            self.bars, self.bars_day = {}, today
        if sym in self.bars:
            new = candles_to_df(self.client.candles(name, 'M1', self.s.recent_bars))
        else:                                       # prior RTH + overnight + today, once a day
            new = candles_to_df(self.client.candles_span(name, self.s.context_span, 120.0))
        self.bars[sym] = merge_bars(self.bars.get(sym), new)
        cut = self.bars[sym].epoch.max() - 6 * 86400               # keep ~6 days
        self.bars[sym] = self.bars[sym][self.bars[sym].epoch >= cut].reset_index(drop=True)
        return self.bars[sym]

    def scan(self):
        now = self.now()
        if now < self.next_scan:
            return
        boundary = now.replace(second=0, microsecond=0)
        want = int(boundary.astimezone().timestamp()) - 60              # the bar that just closed
        days, waiting = {}, []
        for sym in self.s.symbols:
            try:
                df = self._read_bars(sym)
            except (IbkrError, ValueError, KeyError) as e:
                logger.error(f"❌ {sym}: could not read 1-min bars: {e}")
                waiting.append(sym)
                continue
            if df.empty or df.epoch.max() < want:
                waiting.append(sym)
            pdf = ict.prepare(df)
            days[sym] = ict.day_context(pdf, v1.now_et(now).date())
        if waiting and (now - boundary).total_seconds() < BAR_WAIT_SECONDS:
            self.next_scan = now + timedelta(seconds=RESCAN_SECONDS)
            return
        self.next_scan = boundary + timedelta(minutes=1, seconds=self.s.orb_scan_delay)
        for sym in self.s.symbols:
            other = self.s.smt_partner.get(sym.upper())
            self.consider(sym, days.get(sym), days.get(other) if other else None)
        self._save_state()

    def consider(self, sym, D, other):
        name = self.s.instrument_map[sym]
        day = self._day(name)
        self.working[sym] = []
        if day['done']:
            self.status_txt[sym] = day['done']
            return
        if day['entries'] >= self.s.max_entries_per_day or self._bot_trades(name):
            day['done'] = 'traded'
            self.status_txt[sym] = 'traded'
            return
        if D is None:
            self.status_txt[sym] = 'no day context yet (prior session / overnight bars)'
            return
        fill, pending = ict.scan(D, other, params_for(self.client, self.s.params, name))
        if fill is not None:
            key = self._order_key(fill)
            if key in day['fired'] or name in self.pending:
                return
            fill_min = int(D['m'][fill['fill']])
            closed_at = datetime.fromtimestamp(int(D['epoch'][fill['fill']]) + 60)
            if fill_min < ENTRY_END_MIN and (self.now() - closed_at).total_seconds() <= self.s.startup_grace_seconds:
                logger.info(f"📡 {sym}: the {fill_min // 60:02d}:{fill_min % 60:02d} bar traded through the "
                            f"{fill['side']} entry {fill['entry']:.2f} before a quote poll caught it — entering now")
                self._fire(sym, name, fill)
            else:
                day['done'] = f"missed {fill['side']} fill at {_mtxt(fill_min)}"
                self._event('skipped', sym, f"the rules filled a {fill['side']} @ {fill['entry']:.2f} on the "
                            f"{_mtxt(fill_min)} bar — too old to chase (bot started late or was down)", 'MISSED')
            return
        if self._minutes() >= ENTRY_END_MIN:
            day['done'] = 'window closed, no setup'
            self.status_txt[sym] = day['done']
            return
        self.working[sym] = pending
        for od in pending:
            if self._order_key(od) not in day.setdefault('announced', []):
                day['announced'].append(self._order_key(od))
                logger.info(f"🎯 {sym}: {od['side'].upper()} setup — swept {','.join(od['sweep'])}, MSS bar "
                            f"{_mtxt(D['m'][od['mss']])}, FVG {od['fvg'][0]:.2f}-{od['fvg'][1]:.2f}; working "
                            f"entry {od['entry']:.2f} stop {od['stop']:.2f} target {od['target']:.2f} "
                            f"(1R {od['risk']:.2f} pts)")
        self.status_txt[sym] = ('; '.join(f"{o['side']} @ {o['entry']:.2f}" for o in pending) or 'watching')

    @staticmethod
    def _order_key(od):
        return f"{od['side']}|{od['entry']:.2f}|{od['stop']:.2f}"

    # ---------------- quote watch (the emulated limit) ----------------
    def check_touch(self):
        if self._minutes() >= ENTRY_END_MIN:
            return
        for sym, orders in list(self.working.items()):
            name = self.s.instrument_map[sym]
            if not orders or name in self.pending or self._day(name)['done']:
                continue
            try:
                p = self.client.price(name)
            except IbkrError as e:
                logger.warning(f"⚠️ {sym}: no quote ({e})")
                continue
            tick = params_for(self.client, self.s.params, name).tick
            for od in orders:
                short = od['side'] == 'short'
                if (p.ask >= od['stop']) if short else (p.bid <= od['stop']):
                    self.working[sym] = [o for o in orders if o is not od]
                    logger.info(f"✖️ {sym}: price {p.bid}/{p.ask} through the {od['side']} stop {od['stop']:.2f} "
                                f"before the entry filled — order cancelled (the rules re-arm)")
                    break
                # trade-THROUGH by a tick, as the backtest's limit fill requires
                if (p.bid >= od['entry'] + tick) if short else (p.ask <= od['entry'] - tick):
                    logger.info(f"📡 {sym}: quote {p.bid}/{p.ask} traded through the {od['side']} entry {od['entry']:.2f}")
                    self._fire(sym, name, od)
                    break

    def _fire(self, sym, name, od):
        day = self._day(name)
        day['fired'].append(self._order_key(od))
        self.last_signal_at = self.now()
        sig = {'sym': sym, 'name': name, 'direction': 'SHORT' if od['side'] == 'short' else 'LONG',
               'entry': od['entry'], 'stop': od['stop'], 'target': od['target'], 'risk': od['risk'],
               'sweep': od['sweep'], 'fvg': od['fvg'], 'key': self._order_key(od)}
        self._attempt(sig)
        self.working[sym] = []
        self._save_state()

    def open_trade(self, sig):
        """True = finished (filled, skipped or refused for good), False = try again."""
        c, s = self.client, self.s
        sym, name, direction = sig['sym'], sig['name'], sig['direction']
        day = self._day(name)
        if self._foreign_trades(name):
            self._event('failed', sym, f"an IBKR position on {name} is not this bot's — leaving the contract alone")
            return True
        if day['entries'] >= s.max_entries_per_day or self._bot_trades(name):
            return True
        if self._minutes() >= ENTRY_END_MIN + 2:
            self._event('skipped', sym, f"{direction} entry {sig['entry']:.2f} not sent: past 11:00 ET", 'WINDOW')
            return True
        p = c.price(name)
        long_ = direction == 'LONG'
        side = 1 if long_ else -1
        fill = p.ask if long_ else p.bid
        stop, target = c._px(name, sig['stop']), c._px(name, sig['target'])
        if (stop >= p.bid) if long_ else (stop <= p.ask):
            self._event('skipped', sym, f"stop {stop:.2f} is through the market ({p.bid}/{p.ask}) — no trade", 'STOP')
            return True
        if (target - fill) * side <= 0:
            self._event('skipped', sym, f"~{fill} is already past the target {target:.2f} — no trade", 'PAST-TP')
            return True
        units = self.units_for(name, fill, stop)
        if units <= 0:
            self._event('failed', sym, f"cannot size {name} — check [Sizing]")
            return True
        risk = abs(fill - stop)
        risk_usd = units * risk * c.quote_home_rate(name)
        if s.max_risk_usd > 0 and risk_usd > s.max_risk_usd:
            self._event('skipped', sym, f"1R = ${risk_usd:,.2f} > MaxRiskUsd ${s.max_risk_usd:,.2f}", 'MAX-RISK')
            day['done'] = 'skipped (risk cap)'
            return True
        pip = c.instrument(name).pip_size
        rr = (target - fill) * side / risk
        row = {**self._et_row_stamp(), 'row_type': 'TRADE', 'wta_symbol': sym, 'instrument': name,
               'direction': direction, 'box': sig['key'], 'planned_entry': sig['entry'],
               'stop_loss': c.round_price(name, stop), 'tp1': c.round_price(name, target),
               'tp2': c.round_price(name, target), 'units': f"{units:g}",
               'spread_pips': f"{p.spread / pip:.2f}", 'rule_tag': 'ICT-SB', 'rr': f"{rr:.2f}",
               'dry_run': 'yes' if s.dry_run else '',
               'notes': f"swept {','.join(sig['sweep'])} FVG {sig['fvg'][0]:.2f}-{sig['fvg'][1]:.2f} "
                        f"SMT {'on' if s.params.smt else 'off'}"}
        if s.dry_run:
            day['entries'] += 1
            day['done'] = 'traded (dry run)'
            self.log.append({**row, 'exit_reason': 'DRY-RUN (not sent)'})
            self._event('skipped', sym, f"DRY RUN — would {direction} {units:g} {name} (~{fill}), stop {stop:.2f}, "
                        f"target {target:.2f} (1R {risk:.2f} = ${risk_usd:,.2f}, {rr:.2f}R)")
            return True
        try:
            result = c.market_order(name, side * units, stop_loss=stop, take_profit=target, tag=BOT_TAG,
                                    comment=f"ICT-SB {sym} {direction} entry {sig['entry']:.2f}")
        except IbkrError as e:
            self._event('failed', sym, f"order rejected [{e.error_code}] {e}")
            return e.error_code not in RETRYABLE_ERRORS
        day['entries'] += 1
        day['done'] = 'traded'
        filled = abs(result.units) or units
        entry = result.fill_price
        risk = abs(entry - stop)
        risk_usd = filled * risk * c.quote_home_rate(name)
        self.active[result.trade_id] = {
            'trade_id': result.trade_id, 'instrument': name, 'wta_symbol': sym, 'direction': direction,
            'units': filled, 'entry': entry, 'stop_loss': stop, 'take_profit': target, 'risk_price': risk,
            'risk_usd': risk_usd, 'trailing_armed': False, 'mfe_price': 0.0, 'box': sig['key'],
            'granularity': s.granularity, 'opened_at': self.now().strftime('%Y-%m-%d %H:%M:%S'),
        }
        self._save_state()
        self.log.append({**row, 'trade_id': result.trade_id, 'actual_fill': entry, 'units': f"{filled:g}",
                         'risk_usd': f"{risk_usd:.2f}"})
        self._event('executed', sym, f"{direction} {filled:g} {name} @ {entry} (trade {result.trade_id}) "
                    f"[planned {sig['entry']:.2f}], stop {stop:.2f}, target {target:.2f} (1R {risk:.2f} = ${risk_usd:,.2f})")
        return True

    def manage_trails(self, sym, name, df):
        return                                         # fixed stop + target, no trail (as backtested)

    # ---------------- loop ----------------
    def heartbeat(self, session):
        if not self.s.heartbeat_minutes:
            return
        now = self.now()
        if now < getattr(self, '_next_heartbeat', datetime.min):
            return
        self._next_heartbeat = now + timedelta(minutes=self.s.heartbeat_minutes)
        mins = self._minutes()
        if not session['trading_day']:
            state = 'idle — not a trading day'
        elif mins < START_MIN:
            state = 'idle until 09:30 ET'
        elif mins >= self.s.flat_min:
            state = 'closed out — idle until tomorrow 09:30 ET'
        elif mins < ict.WIN_OPEN:
            state = 'reading liquidity (09:30-10:00 range forming)'
        elif mins < ENTRY_END_MIN:
            state = 'SILVER BULLET window — watching for setups'
        else:
            state = f"no new entries; close-out {_hm(self.s.flatten_at)} ET"
        conn = 'connected' if self.client.is_connected() else 'NOT CONNECTED — retrying'
        per = '; '.join(f"{sym} {self.status_txt.get(sym, '-')}" for sym in self.s.symbols)
        logger.info(f"💓 alive {session['et']:%a %H:%M} ET | IBKR {conn} | {state} | {per} | "
                    f"open trades {len(self.active)}{' | DRY RUN' if self.s.dry_run else ''}")

    def cycle(self):
        session = self.session_state()
        mins = self._minutes()
        today = self.now().strftime('%Y-%m-%d')
        active_hours = session['trading_day'] and START_MIN <= mins
        if not active_hours or (mins >= self.s.flat_min and self.flattened_on == today):
            self.heartbeat(session)                   # outside 09:30-16:00: do nothing
            return
        if not self.ensure_connected():
            self.heartbeat(session)
            return
        if self.daily_risk.get('date') != today:
            self.daily_risk = {'date': today, 'total_risk': 0.0, 'trades': []}
            self.events = []
        self.monitor()                                 # book stop / target fills first
        if session['flatten_due']:
            self.working = {}
            self.pending = {}
            self.flatten_all(f"close-out {_hm(self.s.flatten_at)} ET")
            self.monitor()
            self.daily_report()
            self.flattened_on = today
            self.heartbeat(session)
            return
        if mins < ENTRY_END_MIN + 2:
            self.scan()
            self.check_touch()
            self.retry_pending()
        self.heartbeat(session)

    def status(self):
        s = self.session_state()
        print(f"{s['et']:%a %Y-%m-%d %H:%M} ET | {self.s.text()} | dry run {self.s.dry_run}")
        for tid, st in self.active.items():
            print(f"  {tid} {st['instrument']} {st['direction']} {st['units']:g} @ {st['entry']} "
                  f"stop {st.get('stop_loss')} target {st.get('take_profit')} 1R {st.get('risk_price')}")
        if not self.active:
            print("  no tracked trades")


# ===================================================================
# MAIN
# ===================================================================
def main():
    ap = argparse.ArgumentParser(description='ICT NY-AM Silver Bullet + SMT on IBKR index futures ([ICT] SMTPairs), paper only')
    ap.add_argument('--config', default=CONFIG_FILE)
    plat = ap.add_mutually_exclusive_group()
    plat.add_argument('--paper', action='store_const', const='paper', dest='platform')
    plat.add_argument('--live', action='store_const', const='live', dest='platform')
    ap.add_argument('--status', action='store_true', help='print state and the recent replay, then exit')
    ap.add_argument('--signals', action='store_true', help='replay the rules on recent IBKR bars, then exit')
    ap.add_argument('--days', type=int, default=5, help='days replayed by --signals (default 5)')
    ap.add_argument('--dry-run', action='store_true', help='force DryRun for this run')
    ap.add_argument('--once', action='store_true', help='one cycle, then exit')
    args = ap.parse_args()
    if args.platform == 'live':
        print("⛔ ICT-Silver-Bullet is PAPER ONLY — --live is refused.")
        return 2

    try:
        client = IctClient.from_config([BASE_CONFIG_FILE, args.config], platform='paper',
                                                state_dir=HERE, book_tag='ictsb')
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

    if not client.account_id and not args.signals:
        logger.error("⛔ ICT-Silver-Bullet needs its OWN paper account: set [IBKR] PaperAccountId and PaperPort "
                     "in ICT-Silver-Bullet.cfg. Refusing to start.")
        return 4

    logger.info("=" * 78)
    logger.info(f"ICT SILVER BULLET IBKR — PAPER — Gateway {client.host}:{client.port} clientId {client.client_id} "
                f"— {settings.symbols} on M1 | {settings.text()} | AI Key {settings.ai_key}")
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
            msg = f"account {client.account_id} is also used by {who} — IBKR nets each contract into one position."
            if not settings.allow_shared_account:
                logger.error(f"⛔ {msg} Give ICT-Silver-Bullet its own account. Refusing to start.")
                return 4
            logger.warning(f"⚠️ SHARED ACCOUNT (AllowSharedAccount = true): {msg}")

        bot = IctSilverBulletBot(client, settings)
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

        lock = v1.refuse_if_running(f"ictsb-{client.platform}-{client.account_id}")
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
        logger.info("🛑 Stopped by user — open trades keep their IBKR stop / target until the next run or 16:00")
        sys.exit(0)
