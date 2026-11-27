#!/usr/bin/env python3
r"""
Supertrend-Bot-IBKR.py — WTA-Oanda\SuperTrendv2.py ported to Interactive Brokers through
IB GATEWAY (or TWS) on IBKR's official TWS API (ibkr_adapter.py), trading MNQ and MES only.

Built like SuperTrendv2.py: the same H1 Supertrend flip signal, computed here from IBKR's
own bars; the execution (close the other side, open this side, retry, trade log, daily
report) is Supertrend.py's, rewritten on WTA-Bot-IBKR.py instead of WTA-Bot-OANDA.py.

SIGNALS  (WTA-Oanda\SuperTrend_Signal_Engine.py — the Pine v4 open-source Supertrend:
          ATR 10, hl2, x3.0, RMA ATR — shared with SuperTrendv2, not copied)
  buySignal  (trend -1 -> 1)   close any open short, then open a long
  sellSignal (trend 1 -> -1)   close any open long, then open a short
  Only COMPLETE bars count (TradingView "Once Per Bar Close"). Just after each H1 close
  (+ ScanDelaySeconds) both contracts' newest complete bar is read; a flip on it is the signal.
  A bar IBKR has not finalised yet is re-read every 15 s for 3 min.

SIGNAL ONLY by default (no stop, no take profit, no trail: the opposite flip is the exit),
  with SuperTrendv2's EP / SL / TP / trail switches in [Supertrend]. For MNQ / MES a "pip"
  is one index point. Orders are market orders at IBKR's price; every level is measured from
  IBKR's quote, never from the bar close.

FUTURES SESSION  (the user's flatten policy: futures flatten at 16:15 ET)
  [Session] RestrictToSessionHours = true (default): a flip OPENS a trade only 09:30-15:45 ET;
  outside that window a flip still CLOSES an opposite trade but opens nothing. Everything is
  flattened at 16:15 ET, then the daily report. false = trade every flip at any hour, no
  flatten (positions held overnight / over weekends with no stop in signal-only mode).

CONTRACTS  the quarterly MNQ / MES contract, chosen and rolled automatically (ibkr_adapter);
  1 contract each ([Sizing] FuturesContracts).

STARTUP STALENESS / DEDUPE  exactly SuperTrendv2's: a flip is acted on only if its bar closed
  no more than StartupGraceBars bars before this run started, and once per (contract, bar).

SHARING AN ACCOUNT WITH WTA-Bot-IBKR
  Both bots trade MNQ / MES. IBKR nets each contract into ONE position, so on one account each
  bot sees the other's position as foreign and will not trade that contract while it is open,
  and simultaneous opposite entries would net to zero. The bot therefore REFUSES to start on
  the account WTA-Bot-IBKR uses for the same contracts unless [IBKR] AllowSharedAccount = true.
  The right fix is a second IBKR account: set [IBKR] PaperAccountId / LiveAccountId (and its
  Gateway port) in Supertrend-Bot-IBKR.cfg.

SETTINGS  WTA-Bot-IBKR.cfg is read first, then Supertrend-Bot-IBKR.cfg overrides it, so the
  Gateway, account and [Email] settings (sender + app password via CredentialsFrom) are the
  SAME as WTA-Bot-IBKR's, kept in one place.

SEPARATION  clientId 44 paper / 43 live; tag Supertrend-IBKR; its own trade book
  ibkr_trades_supertrend_<account>.json, state *_supertrend_ibkr_<platform>.json, logs
  Supertrend-IBKR-<platform>-YYYY-MM-DD.log, Supertrend-IBKR-<platform>_trade_log_yymmdd.csv,
  Supertrend-IBKR_reports\. Live sends nothing unless [IBKR] AllowLiveOrders = true.

Usage (bot venv):  Supertrend-Bot-IBKR.py [--paper | --live] [--status | --dry-run | --signals | --once]
  --signals  print each contract's trend and last flips, then exit (read only)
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

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

WTA_FILE = os.path.join(HERE, 'WTA-Bot-IBKR.py')
BASE_CONFIG_FILE = os.path.join(HERE, 'WTA-Bot-IBKR.cfg')
CONFIG_FILE = os.path.join(HERE, 'Supertrend-Bot-IBKR.cfg')

# WTA-Bot-IBKR.py as a library (it also puts WTA-Oanda on the path for the signal engines)
v1 = sys.modules.get('wta_bot_ibkr')
if v1 is None:
    _spec = importlib.util.spec_from_file_location('wta_bot_ibkr', WTA_FILE)
    v1 = importlib.util.module_from_spec(_spec)
    sys.modules['wta_bot_ibkr'] = v1
    _spec.loader.exec_module(v1)

from ibkr_adapter import IbkrClient, IbkrError  # noqa: E402
import SuperTrend_Signal_Engine as engine  # noqa: E402   (WTA-Oanda, shared with SuperTrendv2)

BOT_TAG = 'Supertrend-IBKR'
v1.BOT_TAG = BOT_TAG                 # v1 reads these globals at call time
v1.REPORT_TITLE = 'Supertrend-Bot IBKR'
v1.wta.load_engine = lambda path: None      # v1's preflight loads the WTA engine; unused here

logger = v1.logger
RETRYABLE_ERRORS = {'NOT_CONNECTED', 'TIMEOUT', 'NOT_FILLED', 'HANDSHAKE'}
RESCAN_SECONDS = 15
RESCAN_WINDOW_SECONDS = 180
BAR_FMT = '%Y-%m-%d %H:%M'


def configure_paths(platform):
    """v1's per-platform names, re-pointed at this bot's own files."""
    v1.configure_paths(platform)
    v1.FILE_TAG = f"Supertrend-IBKR-{platform}"
    v1.ACTIVE_TRADES_FILE = os.path.join(HERE, f'active_trades_supertrend_ibkr_{platform}.json')
    v1.BOXES_FILE = os.path.join(HERE, f'boxes_supertrend_ibkr_{platform}.json')
    v1.DAILY_RISK_FILE = os.path.join(HERE, f'daily_risk_supertrend_ibkr_{platform}.json')


class DailyFileHandler(v1.DailyFileHandler):
    def _path(self, day):
        return os.path.join(self.directory, f"Supertrend-IBKR-{v1.PLATFORM}-{day:%Y-%m-%d}.log")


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
        sec = 'Supertrend'
        b = lambda k: cfg.getboolean(sec, k, fallback=False)              # noqa: E731
        f = lambda k: cfg.getfloat(sec, k, fallback=0.0)                  # noqa: E731
        # Supertrend.py's exits
        self.signal_only = cfg.getboolean(sec, 'SignalOnly', fallback=True)
        switches = {'EntryPriceEnabled': b('EntryPriceEnabled'), 'StopLossEnabled': b('StopLossEnabled'),
                    'TakeProfitEnabled': b('TakeProfitEnabled'), 'TrailingStopEnabled': b('TrailingStopEnabled')}
        self.overridden = [k for k, on in switches.items() if on] if self.signal_only else []
        on = {k: v and not self.signal_only for k, v in switches.items()}
        self.ep_enabled = on['EntryPriceEnabled']
        self.sl_enabled = on['StopLossEnabled']
        self.tp_enabled = on['TakeProfitEnabled']
        self.trail_enabled = on['TrailingStopEnabled']
        self.max_entry_slippage_pips = f('MaxEntrySlippagePips')
        self.stop_loss_pips = f('StopLossPips')
        self.take_profit_pips = f('TakeProfitPips')
        self.trailing_stop_pips = f('TrailingStopPips')
        for enabled, value, name in ((self.ep_enabled, self.max_entry_slippage_pips, 'MaxEntrySlippagePips'),
                                     (self.sl_enabled, self.stop_loss_pips, 'StopLossPips'),
                                     (self.tp_enabled, self.take_profit_pips, 'TakeProfitPips'),
                                     (self.trail_enabled, self.trailing_stop_pips, 'TrailingStopPips')):
            if enabled and value <= 0:
                raise ValueError(f"[Supertrend] {name} must be > 0 when its switch is on")
        if self.sizing_mode not in ('pip', 'fixed'):
            raise ValueError("[Sizing] Mode must be pip or fixed — risk sizing needs a stop, and this "
                             "bot normally has none")
        self.retry_seconds = cfg.getfloat(sec, 'RetrySeconds', fallback=30)
        self.retry_minutes = cfg.getfloat(sec, 'RetryForMinutes', fallback=60)
        # SuperTrendv2's signal
        self.atr_period = cfg.getint(sec, 'AtrPeriod', fallback=10)
        self.source = cfg.get(sec, 'Source', fallback='hl2').strip().lower()
        self.multiplier = cfg.getfloat(sec, 'Multiplier', fallback=3.0)
        self.change_atr = cfg.getboolean(sec, 'ChangeATR', fallback=True)
        self.st_candle_count = cfg.getint(sec, 'CandleCount', fallback=300)
        self.st_scan_delay = cfg.getfloat(sec, 'ScanDelaySeconds', fallback=10)
        self.startup_grace_bars = cfg.getint(sec, 'StartupGraceBars', fallback=1)
        if self.atr_period < 1 or self.multiplier <= 0:
            raise ValueError("[Supertrend] AtrPeriod must be >= 1 and Multiplier > 0")
        if self.source not in engine.SOURCES:
            raise ValueError(f"[Supertrend] Source must be one of {', '.join(engine.SOURCES)}")
        if self.st_candle_count < self.atr_period * 10 or self.st_candle_count > 5000:
            raise ValueError("[Supertrend] CandleCount must be 10 x AtrPeriod .. 5000")
        if self.startup_grace_bars < 0:
            raise ValueError("[Supertrend] StartupGraceBars must be >= 0")
        self.allow_shared_account = cfg.getboolean('IBKR', 'AllowSharedAccount', fallback=False)

    def exits_text(self):
        if self.signal_only:
            return 'SIGNALS ONLY (EP, SL, TP, trail off)'
        return (f"EP {f'±{self.max_entry_slippage_pips:g}pt' if self.ep_enabled else 'off'}, "
                f"SL {f'{self.stop_loss_pips:g}pt' if self.sl_enabled else 'off'}, "
                f"TP {f'{self.take_profit_pips:g}pt' if self.tp_enabled else 'off'}, "
                f"trail {f'{self.trailing_stop_pips:g}pt' if self.trail_enabled else 'off'}")

    def engine_text(self):
        return (f"ST({self.atr_period}, {self.source}, x{self.multiplier:g}, "
                f"{'RMA' if self.change_atr else 'SMA'} ATR)")


def shared_account_conflict(account, platform, symbols, base_path=BASE_CONFIG_FILE):
    """Contracts this bot would share with WTA-Bot-IBKR on the same IBKR account ([] = none).
    A blank account in WTA-Bot-IBKR.cfg means 'the first account on the login', i.e. the same."""
    base = configparser.ConfigParser(inline_comment_prefixes=(';', '#'), interpolation=None)
    base.read(base_path, encoding='utf-8')
    unq = lambda v: (v or '').strip().strip('"\'').strip()               # noqa: E731
    pre = 'Live' if platform == 'live' else 'Paper'
    wta_account = unq(base.get('IBKR', f'{pre}AccountId', fallback=''))
    wta_symbols = {s.strip().upper() for s in
                   unq(base.get('Trading', 'SymbolsToTrade', fallback=v1.DEFAULT_SYMBOLS)).split(',') if s.strip()}
    if wta_account and account and wta_account != account:
        return []
    return sorted(wta_symbols & set(symbols))


# ===================================================================
# Signals
# ===================================================================
def read_signal(client, name, s):
    """The engine's state on the newest COMPLETE bar (incomplete ones are dropped)."""
    bars = client.candles(name, s.granularity, s.st_candle_count)
    info = engine.latest_signal(bars, s.atr_period, s.multiplier, s.change_atr, s.source)
    if info is None:
        raise ValueError(f"no complete {s.granularity} bars for {name}")
    return info


def print_signals(client, s, show=3):
    """--signals / --status: each contract's trend now and its last flips. Reads bars only."""
    for sym in s.symbols:
        name = s.instrument_map.get(sym)
        try:
            spec = client.instrument(name)
            rows = engine.compute(engine.closed_bars(client.candles(name, s.granularity, s.st_candle_count)),
                                  s.atr_period, s.multiplier, s.change_atr, s.source)
        except (IbkrError, ValueError, KeyError) as e:
            print(f"{sym:<6} {name}: {e}")
            continue
        if not rows:
            print(f"{sym:<6} {spec.local_symbol}: no complete bars")
            continue
        last = rows[-1]
        line = last['up'] if last['trend'] == 1 else last['dn']
        print(f"{sym:<6} {spec.local_symbol:<8} {'UP  ' if last['trend'] == 1 else 'DOWN'}  close "
              f"{last['close']:<10g} supertrend {line:<10.6g} last closed bar {last['time']:{BAR_FMT}}")
        for r in [r for r in rows if r['buy'] or r['sell']][-show:]:
            print(f"                {r['time']:{BAR_FMT}}  {'BUY ' if r['buy'] else 'SELL'}  {r['close']:g}")


# ===================================================================
# THE BOT — a flip in, flip the position, nothing else
# ===================================================================
class SupertrendIbkrBot(v1.WtaIbkrBot):
    def __init__(self, client, settings, now_fn=datetime.now, trade_log=None):
        super().__init__(client, settings, now_fn=now_fn, trade_log=trade_log)
        self.pending = {}               # instrument -> {sig, retry_at, give_up_at}
        self.last_signal_at = None
        self.started_at = self.now()
        self.next_scan = datetime.min
        self.seen = set()               # (instrument, bar time) handled this run
        self.trends = {}

    def report_about(self):
        """The daily report's 'About this bot' card (v1's daily_report renders it)."""
        s = self.s
        desc = ("Trades <b>Supertrend flips</b> on complete 1-hour IBKR bars. When the trend "
                "turns up (BUY) it closes any short and opens a long; when it turns down (SELL) "
                "it closes any long and opens a short. Scans run just after each hour closes. "
                "A trade ends at whichever comes first: its exit orders, the opposite flip, or "
                "the end-of-day flatten. A restart never chases an old flip.")
        facts = [
            ('Strategy', f"Supertrend {s.engine_text()} &middot; {s.granularity} bars"),
            ('Instruments', ', '.join(s.symbols) + ' (quarterly contracts, auto-rolled)'),
            ('Exits', s.exits_text() + ' &middot; opposite flip closes and reverses'),
            ('Startup', f"acts on a flip only if its bar closed within {s.startup_grace_bars} "
                        f"bar(s) of start"),
            ('Size', f"{s.futures_contracts:g} contract per trade"),
        ]
        return desc, facts

    # ---------------- scanning (SuperTrendv2) ----------------
    @property
    def step(self):
        return timedelta(seconds=self.s.granularity_seconds)

    def is_stale(self, bar_open):
        return bar_open + self.step < self.started_at - self.s.startup_grace_bars * self.step

    def consider(self, sym, name, info):
        bar_time = f"{info['time']:{BAR_FMT}}"
        if (name, bar_time) in self.seen:
            return False
        self.seen.add((name, bar_time))
        direction = 'LONG' if info['signal'] == 'BUY' else 'SHORT'
        if self.is_stale(info['time']):
            logger.info(f"⏳ {sym}: {direction} flip on bar {bar_time} closed before this run started "
                        f"(grace {self.s.startup_grace_bars} bar) — too old to trade, waiting for the next flip")
            return False
        box = self.boxes.setdefault(name, {})
        last = box.get('last_bar_acted')
        if last and bar_time <= last:
            logger.info(f"⏭️  {sym}: bar {bar_time} is not newer than the last bar acted on ({last}) — ignored")
            return False
        box['last_bar_acted'] = bar_time
        self.accept({'sym': sym, 'name': name, 'direction': direction, 'bar_time': bar_time,
                     'price': float(info['close']), 'key': f"{direction}|{bar_time}", 'received': self.now()})
        return True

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
                info = read_signal(self.client, name, self.s)
            except (IbkrError, ValueError, KeyError) as e:
                logger.error(f"❌ {sym}: could not read {self.s.granularity} bars: {e}")
                waiting.append(sym)
                continue
            self.trends[sym] = 'UP' if info['trend'] == 1 else 'DOWN'
            if info['time'] + step < boundary:
                waiting.append(sym)
            if info['signal']:
                self.consider(sym, name, info)
        logger.info(f"🕐 {self.s.granularity} scan {now:%H:%M:%S}: "
                    + ', '.join(f"{sym} {self.trends.get(sym, '?')}" for sym in self.s.symbols))
        if waiting and now < boundary + timedelta(seconds=RESCAN_WINDOW_SECONDS):
            self.next_scan = now + timedelta(seconds=RESCAN_SECONDS)
        else:
            self.next_scan = boundary + step + timedelta(seconds=self.s.st_scan_delay)

    # ---------------- execution (Supertrend.py) ----------------
    def accept(self, sig):
        name = sig['name']
        st = self.boxes.setdefault(name, {})
        if st.get('last_signal') == sig['key']:
            logger.info(f"⏭️  {sig['sym']}: duplicate {sig['direction']} signal for bar {sig['bar_time']} ignored")
            return
        st['last_signal'] = sig['key']
        self.last_signal_at = self.now()
        self.pending.pop(name, None)
        logger.info(f"📡 {sig['sym']}: {sig['direction']} flip, bar {sig['bar_time']}, bar close {sig['price']}")
        self._attempt(sig)
        self._save_state()

    def _attempt(self, sig):
        name = sig['name']
        try:
            done = self.execute(sig)
        except IbkrError as e:
            logger.error(f"❌ {sig['sym']}: {sig['direction']} signal hit an IBKR error: {e}")
            done = e.error_code not in RETRYABLE_ERRORS
        if done:
            self.pending.pop(name, None)
            return
        now = self.now()
        p = self.pending.setdefault(name, {'sig': sig, 'give_up_at': now + timedelta(minutes=self.s.retry_minutes)})
        p['retry_at'] = now + timedelta(seconds=self.s.retry_seconds)
        logger.warning(f"🔁 {sig['sym']}: {sig['direction']} signal not finished — retrying every "
                       f"{self.s.retry_seconds:g}s until {p['give_up_at']:%H:%M:%S}")

    def retry_pending(self):
        now = self.now()
        for name, p in list(self.pending.items()):
            if now >= p['give_up_at']:
                self.pending.pop(name)
                self._event('failed', p['sig']['sym'], f"gave up on the {p['sig']['direction']} signal after "
                            f"{self.s.retry_minutes:g} min — the position may not match the chart")
            elif now >= p['retry_at']:
                self._attempt(p['sig'])

    def execute(self, sig):
        """Close the other side, then open this side if the entry window is open.
        True = finished, False = try again."""
        sym, name, direction = sig['sym'], sig['name'], sig['direction']
        foreign = self._foreign_trades(name)
        if foreign:
            self._event('failed', sym, f"an IBKR position on {name} is not this bot's (another bot or a "
                        f"manual trade) — leaving the contract alone")
            return True
        self.adopt_untracked_trades()
        trades = self._bot_trades(name)
        is_long = direction == 'LONG'
        same = [t for t in trades if (float(t['currentUnits']) > 0) == is_long]
        for t in trades:
            if t not in same and not self.close_bot_trade(t['id'], f"{direction} flip"):
                return False                           # never open against a trade still open
        if same:
            logger.info(f"⏭️  {sym}: already {direction} — staying in trade {same[0]['id']}")
            return True
        session = self.session_state()
        if not session['entries_open']:
            why = (f"{session['minutes_to_flatten']} min to the 16:15 flatten" if session['r62_window']
                   else 'outside the 09:30-15:45 ET entry window')
            self._event('skipped', sym, f"{direction} flip — no new trade, {why}", 'SESSION')
            return True
        return self.open_trade(sig)

    def open_trade(self, sig):
        c, s = self.client, self.s
        sym, name, direction = sig['sym'], sig['name'], sig['direction']
        pip = c.instrument(name).pip_size
        p = c.price(name)
        is_long = direction == 'LONG'
        fill = p.ask if is_long else p.bid
        side = 1 if is_long else -1
        units = self.units_for(name, fill, None)
        if units <= 0:
            self._event('failed', sym, f"cannot size {name} — check [Sizing]")
            return True
        bound = fill + side * s.max_entry_slippage_pips * pip if s.ep_enabled else None
        stop = fill - side * s.stop_loss_pips * pip if s.sl_enabled else None
        target = fill + side * s.take_profit_pips * pip if s.tp_enabled else None
        trail = s.trailing_stop_pips * pip if s.trail_enabled else None

        row = {**self._et_row_stamp(), 'row_type': 'TRADE', 'wta_symbol': sym, 'instrument': name,
               'direction': direction, 'box': sig['bar_time'],
               'planned_entry': '' if sig['price'] is None else sig['price'],
               'stop_loss': '' if stop is None else c.round_price(name, stop),
               'tp1': '' if target is None else c.round_price(name, target),
               'units': f"{units:g}", 'spread_pips': f"{p.spread / pip:.2f}",
               'rule_tag': 'SIGNAL', 'dry_run': 'yes' if s.dry_run else ''}
        if s.dry_run:
            self.log.append({**row, 'exit_reason': 'DRY-RUN (not sent)'})
            self._event('skipped', sym, f"DRY RUN — would {direction} {units:g} {name} (~{fill}), {s.exits_text()}")
            return True
        try:
            result = c.market_order(name, side * units, stop_loss=stop, take_profit=target,
                                    trailing_distance=trail, price_bound=bound, tag=BOT_TAG,
                                    comment=f"Supertrend {sym} {direction} tf={s.granularity} bar {sig['bar_time']}",
                                    require_stop=False)
        except IbkrError as e:
            self._event('failed', sym, f"order rejected [{e.error_code}] {e}")
            return e.error_code not in RETRYABLE_ERRORS

        filled = abs(result.units) or units
        risk_price = abs(result.fill_price - stop) if stop is not None else 0.0
        risk_usd = filled * risk_price * c.quote_home_rate(name) if stop is not None else 0.0
        self.active[result.trade_id] = {
            'trade_id': result.trade_id, 'instrument': name, 'wta_symbol': sym,
            'direction': direction, 'units': filled, 'entry': result.fill_price,
            'stop_loss': stop, 'risk_price': risk_price, 'risk_usd': risk_usd,
            'trailing_armed': trail is not None, 'mfe_price': 0.0, 'box': sig['bar_time'],
            'granularity': s.granularity, 'opened_at': self.now().strftime('%Y-%m-%d %H:%M:%S'),
        }
        self._save_state()
        self.log.append({**row, 'trade_id': result.trade_id, 'actual_fill': result.fill_price,
                         'units': f"{filled:g}", 'risk_usd': f"{risk_usd:.2f}" if stop is not None else ''})
        self._event('executed', sym, f"{direction} {filled:g} {name} @ {result.fill_price} "
                    f"(trade {result.trade_id}), {s.exits_text()}")
        return True

    # ---------------- management ----------------
    def monitor(self):
        """Books exits that happened at IBKR and tracks MFE. Any trail was attached on fill
        and runs server-side, so nothing is armed here."""
        if not self.active:
            return
        self._guard_exits()                     # re-place a trail IBKR has dropped
        open_ids = {t['id'] for t in self._bot_trades()}
        prices = self.client.pricing(*sorted({st['instrument'] for st in self.active.values()}))
        for tid, st in list(self.active.items()):
            if tid not in open_ids:
                self.record_closed(tid)
            elif st['instrument'] in prices:
                self._track_mfe(st, prices[st['instrument']])
        self._save_state()

    def heartbeat(self, session):
        if not self.s.heartbeat_minutes:
            return
        now = self.now()
        if now < getattr(self, '_next_heartbeat', datetime.min):
            return
        self._next_heartbeat = now + timedelta(minutes=self.s.heartbeat_minutes)
        last = f"{self.last_signal_at:%m-%d %H:%M}" if self.last_signal_at else 'none this run'
        window = ('any time' if session.get('anytime') else
                  'entries OPEN' if session['entries_open'] else 'entries closed')
        conn = 'connected' if self.client.is_connected() else 'NOT CONNECTED — retrying'
        logger.info(f"💓 alive {session['et']:%a %H:%M} ET | IBKR {conn} | {window} | next "
                    f"{self.s.granularity} scan {self.next_scan:%H:%M:%S} | {self.s.exits_text()} | "
                    f"last signal {last} | open trades {len(self.active)}{' | DRY RUN' if self.s.dry_run else ''}")

    def cycle(self):
        connected = self.ensure_connected()
        session = self.session_state()
        if not connected:
            self.heartbeat(session)
            return
        self.scan()                                    # signals first
        self.retry_pending()
        self.heartbeat(session)
        today = self.now().strftime('%Y-%m-%d')
        if self.daily_risk.get('date') != today:
            self.daily_risk = {'date': today, 'total_risk': 0.0, 'trades': []}
            self.events = []
        if session['flatten_due']:
            if self.flattened_on != today:
                self.flatten_all()                     # futures, by the asset-class policy
                self.monitor()
                self.daily_report()
                self.flattened_on = today
            else:
                self.monitor()
            return
        if session['report_due'] and self.flattened_on != today:
            self.daily_report()                        # any-time mode: report, nothing flattened
            self.flattened_on = today
        self.monitor()


# ===================================================================
# MAIN
# ===================================================================
def main():
    ap = argparse.ArgumentParser(description='Supertrend flip bot on IBKR (MNQ / MES) via IB Gateway')
    ap.add_argument('--config', default=CONFIG_FILE)
    plat = ap.add_mutually_exclusive_group()
    plat.add_argument('--paper', action='store_const', const='paper', dest='platform')
    plat.add_argument('--live', action='store_const', const='live', dest='platform',
                      help='LIVE account — orders only if [IBKR] AllowLiveOrders = true')
    ap.add_argument('--status', action='store_true', help='print state and trends, then exit')
    ap.add_argument('--signals', action='store_true', help='print trends and last flips, then exit')
    ap.add_argument('--dry-run', action='store_true', help='force DryRun for this run')
    ap.add_argument('--once', action='store_true', help='one cycle, then exit')
    args = ap.parse_args()

    try:
        client = IbkrClient.from_config([BASE_CONFIG_FILE, args.config], platform=args.platform,
                                        state_dir=HERE, book_tag='supertrend')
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
    if settings.overridden:
        logger.warning(f"⚠️ SignalOnly = true overrides {', '.join(settings.overridden)} — set "
                       f"SignalOnly = false to use them")
    client.names = sorted({settings.instrument_map[s] for s in settings.symbols if s in settings.instrument_map})

    logger.info("=" * 78)
    logger.info(f"SUPERTREND-BOT IBKR — {client.platform.upper()} — Gateway {client.host}:{client.port} "
                f"clientId {client.client_id} — {settings.symbols} on {settings.granularity} | "
                f"{settings.engine_text()} | {settings.exits_text()} | entries "
                f"{'09:30-15:45 ET, flatten 16:15' if settings.restrict_hours else 'any time, no flatten'} | "
                f"startup grace {settings.startup_grace_bars} bar | AI Key {settings.ai_key}")
    logger.info("=" * 78)
    if settings.signal_only or not (settings.sl_enabled or settings.trail_enabled):
        logger.warning("⚠️ No stop at IBKR: if this bot is down when a bar flips, the open trade keeps "
                       "running until a flip it does see"
                       + (" or the 16:15 flatten." if settings.restrict_hours else "."))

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
            print_signals(client, settings)
            return 0
        shared = shared_account_conflict(client.account_id, client.platform, settings.symbols)
        if shared and not args.status:
            msg = (f"account {client.account_id} is also WTA-Bot-IBKR's account for {', '.join(shared)}. "
                   f"IBKR nets each contract into one position, so the two bots would block each other "
                   f"(each sees the other's position as foreign).")
            if not settings.allow_shared_account:
                logger.error(f"⛔ {msg} Use a second IBKR account ([IBKR] PaperAccountId / LiveAccountId in "
                             f"Supertrend-Bot-IBKR.cfg), or set [IBKR] AllowSharedAccount = true to accept it. "
                             f"Refusing to start.")
                return 4
            logger.warning(f"⚠️ SHARED ACCOUNT (AllowSharedAccount = true): {msg}")

        bot = SupertrendIbkrBot(client, settings)
        try:
            if not bot.preflight():
                return 1
        except IbkrError as e:
            logger.error(f"❌ Preflight failed: {e}")
            return 1
        if args.status:
            bot.status()
            print_signals(client, settings)
            return 0

        lock = v1.refuse_if_running(f"supertrend-{client.platform}-{client.account_id}")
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
        logger.info("🛑 Stopped by user — open trades stay at IBKR until the next flip or the 16:15 flatten")
        sys.exit(0)
