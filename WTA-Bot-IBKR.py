#!/usr/bin/env python3
r"""
WTA-Bot-IBKR.py — the WTA strategy trading an Interactive Brokers account through
IB GATEWAY, PAPER or LIVE, governed by WTA_RULES.md. Ported from
WTA-Oanda\WTA-Bot-OANDA.py: the signal, gate, sizing and exit logic is the same
code; only the broker layer (ibkr_adapter.py, IBKR's official TWS API) differs.

PLATFORM  [IBKR] Platform = paper | live   (or --paper / --live per run)
  paper -> Gateway port 4002, clientId 42      live -> port 4001, clientId 41
  The account type is verified at connect (paper = DU...). A LIVE account sends
  NOTHING unless [IBKR] AllowLiveOrders = true. Paper and live can run at the
  same time: every state file, log, trade log and report carries the platform.

INSTRUMENTS
  MNQ, MES  CME micro futures, the QUARTERLY contract (H/M/U/Z) picked automatically,
            rolled to the next quarter [IBKR] RollDaysBeforeExpiry
            (8) days before expiry; 1 contract each ([Sizing] FuturesContracts).
  Forex     NOT traded (USER 2026-11-08: MNQ and MES only). The support remains:
            a pair added to [Trading] SymbolsToTrade trades as an IBKR CFD
            ([IBKR] ForexSecType), sized R-21 at $1 per pip.

SIGNAL SOURCE  (R-47, R-97)
  At every bar close (R-60) the bot pulls IBKR bars (futures TRADES, forex
  MIDPOINT) and runs the WTA Pine v1.6 port (C:\Projects\AI-Trading\PMD\signal_engine.py via
  WTA-Oanda\wta_oanda_signals.py). DIRECTION is the most recent BUY/SELL arrow
  (the badge); LEVELS are that arrow's box - Entry = the arrow bar's close, Stop =
  last confirmed swing, TP1-3 = 1W/2W/3W - computed on IBKR's own prices.

ENTRY  - every gate of WTA-Bot-OANDA, re-checked on a FRESH quote at submit (R-48):
  R-15 R-16 R-10 R-11 R-12 R-40 R-14 (futures only: MIDPOINT forex bars carry no
  volume) R-25 R-24 R-42b (max 3 concurrent FOREX; futures capped separately by
  [Gates] MaxConcurrentFutures) R-27 R-62, ADX per [Gates] AdxMode, R-59 order.

EXIT
  A hard stop and a TP2 take profit in one OCA group, placed on fill. At +0.25R
  (R-30) an IBKR server-side TRAIL 0.5R behind (R-29, must clear one spread R-57)
  joins that OCA group and the hard stop is cancelled once the trail is working.
  Flips close and reverse (USER, R-26 disregarded). R-44 re-entry after a trail.
  Flatten at 16:15 ET by ASSET CLASS: futures yes ([Session] FlattenFutures),
  forex no ([Session] FlattenForex) - the user's flatten policy.

LOGGING  WTA-IBKR-<platform>_trade_log_yymmdd.csv, one per day; daily report in
  WTA-IBKR_reports\ (own project, own [Email]) - never the WTA-TV or OANDA pipeline.

SAFETY  Only bot-tagged trades are managed. Any IBKR position the bot did not open
  (the paper account is shared) is a FOREIGN trade: never closed, and that
  instrument is not traded while it is open. DryRun sends nothing.

TIME - all stored timestamps are timezone-naive LOCAL; only the session gates
convert "now" to America/New_York.

Usage (bot venv):  WTA-Bot-IBKR.py [--paper | --live] [--once | --status | --dry-run]
"""

import argparse
import configparser
import csv
import json
import logging
import math
import os
import re
import shutil
import smtplib
import sys
import time
import traceback
from datetime import datetime, timedelta
from email import encoders
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# The WTA signal wrapper is shared with WTA-Oanda (one engine, two brokers)
SIGNALS_DIR = os.environ.get('WTA_SIGNALS_DIR') or r'C:\Projects\AI-Trading\WTA-Oanda'
if SIGNALS_DIR not in sys.path:
    sys.path.append(SIGNALS_DIR)

from ibkr_adapter import (IbkrClient, IbkrError, IBKR_GRANULARITY_SECONDS, _env,  # noqa: E402
                          load_instrument_map, parse_ibkr_time)
import wta_oanda_signals as wta  # noqa: E402

ET = ZoneInfo('America/New_York')
BOT_TAG = 'WTA-Bot-IBKR'
REPORT_TITLE = 'WTA-Bot IBKR'      # report header; Supertrend-Bot-IBKR.py sets its own

# Every bar size IBKR serves (OANDA-style names) -> bar length (s)
GRANULARITY_SECONDS = IBKR_GRANULARITY_SECONDS
INDEX_SYMBOLS = ('MNQ', 'MES')          # R-63: read first, MNQ before MES

CONFIG_FILE = os.path.join(HERE, 'WTA-Bot-IBKR.cfg')
RISK_PARAMETERS_FILE = os.path.join(HERE, 'risk_parameters.json')
TRADE_LOG_DIR = HERE      # C:\Projects\AI-Trading\WTA-IBKR - WTA-IBKR-<platform>_trade_log_yymmdd.csv
DEFAULT_SYMBOLS = 'MNQ,MES'          # USER 2026-11-08: MNQ and MES only, no forex

# Per-platform names, so a paper and a live bot can run side by side (configure_paths)
PLATFORM = 'paper'
ACTIVE_TRADES_FILE = BOXES_FILE = DAILY_RISK_FILE = ''
FILE_TAG = ''


def configure_paths(platform):
    global PLATFORM, ACTIVE_TRADES_FILE, BOXES_FILE, DAILY_RISK_FILE, FILE_TAG
    PLATFORM = platform
    FILE_TAG = f"WTA-IBKR-{platform}"
    ACTIVE_TRADES_FILE = os.path.join(HERE, f'active_trades_ibkr_{platform}.json')
    BOXES_FILE = os.path.join(HERE, f'boxes_ibkr_{platform}.json')
    DAILY_RISK_FILE = os.path.join(HERE, f'daily_risk_ibkr_{platform}.json')


configure_paths(PLATFORM)


def is_future(instrument):
    return '_' not in instrument


TRADE_LOG_FIELDS = [
    'row_type', 'date', 'time_et', 'wta_symbol', 'instrument', 'direction', 'trade_id',
    'box', 'grade', 'planned_entry', 'actual_fill', 'stop_loss', 'tp1', 'tp2', 'tp3',
    'box_w_pips', 'x', 'rr', 'units', 'risk_usd', 'spread_pips', 'adx', 'adx_threshold',
    'adx_would_block', 'banner',
    'exit_time_et', 'exit_price', 'exit_reason', 'pnl_usd', 'pnl_r', 'mfe_r',
    'trail_armed', 'financing', 'rule_tag', 'dry_run', 'notes',
]

logger = logging.getLogger('WTA-Bot-IBKR')


class DailyFileHandler(logging.FileHandler):
    """Writes to <directory>/WTA-Bot-IBKR-<platform>-YYYY-MM-DD.log and switches to the new
    day's file at local midnight, so a bot left running overnight still gets
    one log per day."""

    def __init__(self, directory, now_fn=datetime.now):
        self.directory = directory
        self.now_fn = now_fn
        self.day = now_fn().date()
        super().__init__(self._path(self.day), encoding='utf-8', delay=True)

    def _path(self, day):
        return os.path.join(self.directory, f"WTA-Bot-IBKR-{PLATFORM}-{day:%Y-%m-%d}.log")

    def emit(self, record):
        today = self.now_fn().date()
        if today != self.day:
            self.acquire()
            try:
                if self.stream:
                    self.stream.close()
                    self.stream = None
                self.day = today
                self.baseFilename = os.path.abspath(self._path(today))
            finally:
                self.release()
        super().emit(record)


def setup_logging():
    if sys.platform == 'win32':
        try:
            sys.stdout.reconfigure(encoding='utf-8')
        except Exception:
            pass
    handler = DailyFileHandler(HERE)
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(levelname)s - %(message)s',
        handlers=[handler, logging.StreamHandler()])
    logger.info(f"📝 Logging to: {handler.baseFilename} (a new file each day)")


class InstanceLock:
    """One running bot per IBKR platform + account. Two bots on one account would both see the same
    box and both enter it (USER 2026-10-28: a second v2 was started beside the first).

    An OS lock on byte 0 of <directory>/.ibkr_<platform-account>.lock — the OS drops it when the
    process exits or crashes, so there is never a stale lock to clean up. The holder's PID
    and start time are written after byte 0 so a refused start can say who holds it."""

    def __init__(self, account, directory=HERE):
        safe = re.sub(r'[^A-Za-z0-9_-]', '_', account or 'default')
        self.path = os.path.join(directory, f".ibkr_{safe}.lock")
        self.fd = None

    def _lock(self, fd):
        os.lseek(fd, 0, os.SEEK_SET)
        if sys.platform == 'win32':
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB, 1, 0)

    def acquire(self):
        """True = this process now holds the lock. False = another bot holds it."""
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)    # no O_TRUNC: the holder's text stays
        try:
            self._lock(fd)
        except OSError:
            os.close(fd)
            return False
        os.lseek(fd, 1, os.SEEK_SET)
        info = f" pid={os.getpid()} started={datetime.now():%Y-%m-%d %H:%M:%S}\n".encode()
        os.write(fd, info)
        os.ftruncate(fd, 1 + len(info))
        self.fd = fd
        return True

    def holder(self):
        """'pid=… started=…' of the running bot, best effort."""
        try:
            with open(self.path, 'rb') as f:
                f.seek(1)
                return f.read().decode(errors='replace').strip() or 'unknown'
        except OSError:
            return 'unknown'

    def release(self):
        if self.fd is not None:
            os.close(self.fd)                                     # closing drops the OS lock
            self.fd = None


def refuse_if_running(account, directory=HERE):
    """Take the account's InstanceLock or log why not. Returns the lock, or None = refuse."""
    lock = InstanceLock(account, directory)
    if lock.acquire():
        return lock
    logger.error(f"❌ Another bot is already running on IBKR {account} ({lock.holder()}). "
                 f"Refusing to start a second copy — it would enter every box twice. "
                 f"Stop the other one first (Ctrl+C in its window).")
    return None


# ===================================================================
# CONFIG
# ===================================================================
def _hhmm(value, fallback):
    try:
        h, m = str(value or fallback).strip().split(':')
        return int(h), int(m)
    except ValueError:
        h, m = fallback.split(':')
        return int(h), int(m)


def _unquote(value):
    """'"a@b.com"' -> 'a@b.com'. configparser keeps quotes literally; strip one
    matching pair so values written Python-style still work."""
    value = (value or '').strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in '"\'':
        return value[1:-1].strip()
    return value


def credentials_from(path):
    """(sender, app password) read at run time from ANOTHER program's config, so the
    secret lives in one place only. A .cfg/.ini: [Email] SendEmailFrom + AppPassword
    (the WTA-Oanda convention). A .env: EMAIL_ADDRESS + EMAIL_PASSWORD (the
    OptionAIAgent .env.template convention, a few common aliases accepted).
    Returns ('', '') when the file or the keys are missing — never raises."""
    path = os.path.expandvars(os.path.expanduser(_unquote(path)))
    if not path or not os.path.isfile(path):
        logger.error(f"❌ [Email] CredentialsFrom: {path or '(blank)'} not found")
        return '', ''
    try:
        if path.lower().endswith(('.cfg', '.ini')):
            cp = configparser.ConfigParser(inline_comment_prefixes=(';', '#'), interpolation=None)
            cp.read(path, encoding='utf-8')
            get = lambda k: _unquote(cp.get('Email', k, fallback=''))       # noqa: E731
            return get('SendEmailFrom'), get('AppPassword')
        env = {}
        with open(path, 'r', encoding='utf-8') as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    k, v = line.split('=', 1)
                    env[k.strip().upper().removeprefix('EXPORT ')] = _unquote(v)
        pick = lambda *keys: next((env[k] for k in keys if env.get(k)), '')  # noqa: E731
        return (pick('EMAIL_ADDRESS', 'EMAIL_FROM', 'SENDER_EMAIL', 'SMTP_USER', 'GMAIL_USER'),
                pick('EMAIL_PASSWORD', 'EMAIL_APP_PASSWORD', 'SMTP_PASSWORD', 'GMAIL_APP_PASSWORD'))
    except Exception as e:
        logger.error(f"❌ [Email] CredentialsFrom {path}: could not read it ({type(e).__name__})")
        return '', ''


class Settings:
    """Every tunable, read once from WTA-Bot-IBKR.cfg. Defaults = the register."""

    def __init__(self, cfg):
        g = lambda s, k, d='': _unquote(cfg.get(s, k, fallback=d) or d)   # noqa: E731
        f = lambda s, k, d: cfg.getfloat(s, k, fallback=d)                # noqa: E731
        i = lambda s, k, d: cfg.getint(s, k, fallback=d)                  # noqa: E731
        b = lambda s, k, d: cfg.getboolean(s, k, fallback=d)              # noqa: E731

        self.instrument_map = load_instrument_map(cfg)
        # R-68 disregarded for this bot (USER 2026-10-27) — its own instrument list
        raw = g('Trading', 'SymbolsToTrade', DEFAULT_SYMBOLS)
        syms = [s.strip().upper() for s in raw.split(',') if s.strip()]
        # R-63: MNQ then MES ahead of everything else, whatever order the cfg lists
        self.symbols = [s for s in INDEX_SYMBOLS if s in syms] + [s for s in syms if s not in INDEX_SYMBOLS]

        # Signals
        self.engine_path = g('Signals', 'EnginePath', wta.DEFAULT_ENGINE_PATH)
        # Any IBKR bar size (OANDA-style names); M5 is the default (R-60 cadence follows the bar)
        self.granularity = g('Signals', 'Granularity', 'M5').upper()
        if self.granularity not in GRANULARITY_SECONDS:
            raise ValueError(f"[Signals] Granularity {self.granularity!r} is not an IBKR bar size: "
                             f"{', '.join(GRANULARITY_SECONDS)}")
        self.candle_count = i('Signals', 'CandleCount', 576)
        self.swing_left = i('Signals', 'SwingLeftBars', 5)
        self.swing_right = i('Signals', 'SwingRightBars', 5)
        self.stop_buffer_pips = f('Signals', 'StopBufferPips', 0.0)
        self.fallback_stop_pips = f('Signals', 'FallbackStopPips', 20.0)
        self.scan_delay = i('Signals', 'ScanDelaySeconds', 3)
        # Re-check every entry gate this often between bar closes, on the SAME chart's
        # boxes (arrows still come only from completed bars). 0 = only at each bar close.
        self.evaluate_every = i('Signals', 'EvaluateEverySeconds', 0)

        # Entry gates
        self.min_rr = f('Gates', 'MinRiskRewardAtSubmit', 1.8)            # R-10
        self.min_stop_ticks = f('Gates', 'MinStopTicks', 10)              # R-11
        self.min_stop_spread_multiple = f('Gates', 'MinStopSpreadMultiple', 5)   # R-11
        self.min_stop_room_pct = f('Gates', 'MinStopRoomPct', 50)         # R-12
        self.min_bar_volume = f('Gates', 'MinBarVolume', 20)              # R-14
        self.min_headroom_pct = f('Gates', 'MinHeadroomBoxPct', 5)        # R-40
        self.min_risk_usd = f('Gates', 'MinRiskUsd', 5)                   # R-25
        self.max_per_currency = i('Gates', 'MaxLegsPerCurrency', 2)       # R-24
        self.max_concurrent_forex = i('Gates', 'MaxConcurrentForex', 3)   # R-42b (forex only)
        self.max_concurrent_futures = i('Gates', 'MaxConcurrentFutures', 2)   # MNQ + MES
        self.direction_cap = i('Gates', 'DirectionCap', 8)                # R-23
        self.post_flip_minutes = f('Gates', 'PostFlipBarMinutes', 30)     # R-27
        self.ignore_identical_flip = b('Gates', 'IgnoreFlipIfLevelsUnchanged', True)   # R-28
        self.allow_reentry_after_trail = b('Gates', 'AllowReentryAfterTrailStop', True)  # R-44
        self.max_reentries_per_box = i('Gates', 'MaxReentriesPerBox', 1)  # R-44
        # ADX is not a register rule. gate = block below threshold; shadow = compute and
        # log it on every trade (adx, adx_threshold, adx_would_block) but never block;
        # off = not computed. AdxFilterEnabled is the older on/off switch (true = gate).
        mode = g('Gates', 'AdxMode', '').lower()
        if mode not in ('gate', 'shadow', 'off'):
            mode = 'gate' if b('Gates', 'AdxFilterEnabled', True) else 'off'
        self.adx_mode = mode
        self.adx_threshold = f('Gates', 'AdxThreshold', 19)
        self.adx_adaptive = b('Gates', 'AdxAdaptive', True)
        self.adx_percentile = f('Gates', 'AdxAdaptivePercentile', 50)
        self.adx_floor = f('Gates', 'AdxAdaptiveFloor', 19)
        self.adx_ceiling = f('Gates', 'AdxAdaptiveCeiling', 35)
        self.max_margin_utilisation = f('Gates', 'MaxMarginUtilisation', 0.25)

        # Exits
        self.trail_arm_r = f('Exits', 'TrailArmRMultiple', 0.25)          # R-30
        self.trail_r = f('Exits', 'TrailDistanceRMultiple', 0.5)          # R-29
        # Log a trailing-stop move once IBKR's trail has advanced this much (in R) since
        # the last logged level — the R-45 0.05R threshold, so tiny ticks don't flood the log.
        self.trail_log_min_r = f('Exits', 'TrailLogMinMoveR', 0.05)
        self.trail_cancels_hard_stop = b('Exits', 'TrailReplacesHardStop', True)
        self.take_profit_level = g('Exits', 'TakeProfitLevel', 'tp2').lower()   # USER: TP2 is the hard TP
        self.realised_risk_multiple = f('Exits', 'RealisedRiskMultiple', 1.2)   # R-31, accounting

        # Session (America/New_York)
        self.entry_start = _hhmm(g('Session', 'EntryStartET', '09:30'), '09:30')            # R-58
        self.no_new_entries_after = _hhmm(g('Session', 'NoNewEntriesAfterET', '15:45'), '15:45')  # R-62
        self.flatten_at = _hhmm(g('Session', 'FlattenAtET', '16:15'), '16:15')              # R-61
        self.flatten_enabled = b('Session', 'FlattenAtClose', True)
        # Flatten policy by asset class (USER): futures flatten at 16:15, forex is carried
        self.flatten_futures = b('Session', 'FlattenFutures', True)
        self.flatten_forex = b('Session', 'FlattenForex', False)
        # false = "any time" mode: enter whenever IBKR's trading hours say open, no forced
        # flatten (the daily report is still written at FlattenAtET). --anytime sets it per run.
        self.restrict_hours = b('Session', 'RestrictToSessionHours', True)
        self.trading_days = {int(d) for d in g('Session', 'TradingDays', '0,1,2,3,4').split(',') if d.strip()}

        # Sizing
        self.sizing_mode = g('Sizing', 'Mode', 'pip').lower()            # R-21
        self.usd_per_pip = f('Sizing', 'UsdPerPip', 1.0)
        self.futures_contracts = f('Sizing', 'FuturesContracts', 1)     # MNQ / MES in pip mode
        self.risk_per_trade = f('Sizing', 'RiskUsdPerTrade', 50.0)
        self.max_units = f('Sizing', 'MaxUnitsPerTrade', 100000)
        self.max_stop_pct = f('Sizing', 'MaxStopDistancePercent', 5.0)
        self.enforce_daily_risk = b('Sizing', 'EnforceDailyRiskLimit', False)
        self.unit_overrides = ({k.upper(): float(v) for k, v in cfg.items('UnitOverrides')}
                               if cfg.has_section('UnitOverrides') else {})
        self.fixed_units = ({k.upper(): float(v) for k, v in cfg.items('FixedUnits')}
                            if cfg.has_section('FixedUnits') else {})

        # Safety / runtime
        self.dry_run = b('Safety', 'DryRun', False)
        self.max_slippage_pips = f('Safety', 'MaxSlippagePips', 0.0)
        self.poll_seconds = f('IBKR', 'PollIntervalSeconds', 5)
        self.heartbeat_minutes = f('IBKR', 'HeartbeatMinutes', 15)        # 0 = off
        self.reconnect_seconds = f('IBKR', 'ReconnectSeconds', 30)

        # Daily report — this bot's own, separate from the WTA-TV report pipeline
        self.report_dir = g('Report', 'Directory', '')
        self.email_enabled = b('Email', 'SendReports', False)
        self.email_from = g('Email', 'SendEmailFrom')
        self.email_password = g('Email', 'AppPassword') or _env('WTA_IBKR_EMAIL_PASSWORD')
        self.email_credentials_from = g('Email', 'CredentialsFrom')
        if self.email_credentials_from and not self.email_password:
            # Sender and password come as a PAIR from the other program's config: an app
            # password only works for the account it was issued to.
            sender, password = credentials_from(self.email_credentials_from)
            if password:
                if self.email_from and sender and self.email_from.lower() != sender.lower():
                    logger.warning(f"⚠️ [Email] SendEmailFrom {self.email_from} differs from the account "
                                   f"in CredentialsFrom ({sender}) — sending from {sender}, the password's owner")
                self.email_from = sender or self.email_from
                self.email_password = password
        self.email_to = [_unquote(e) for e in g('Email', 'ReceiveEmailTo').split(',') if _unquote(e)]
        self.smtp_server = g('Email', 'SmtpServer', 'smtp.gmail.com')
        self.smtp_port = i('Email', 'SmtpPort', 587)
        self.ai_key = g('Trading', 'AiKey', '02171972-WTA-BOT-IBKR')

    @property
    def granularity_seconds(self):
        return GRANULARITY_SECONDS[self.granularity]

    @property
    def rr_boundary_x(self):
        """R-50: R/R >= m  <=>  x <= (2 - m) / (1 + m)   (0.0714 at m = 1.8)"""
        return (2 - self.min_rr) / (1 + self.min_rr)


# ===================================================================
# FILE HELPERS — temp file -> replace, never truncate in place
# ===================================================================
def _load_json(path, default):
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default
    except Exception as e:
        logger.error(f"❌ Could not read {path}: {e} — using defaults")
        return default


SAVE_RETRIES, SAVE_RETRY_SECONDS = 40, 0.05     # up to ~2 s


def _save_json(path, data):
    """Write to <path>.tmp, then swap it in. On Windows the swap fails with WinError 5 while ANY
    other process has <path> open (the IBKR dashboard reads these files every refresh), so retry
    for up to ~2 s instead of losing the save (USER 2026-11-24: ORB-Botv3 'Access is denied')."""
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, indent=2, default=str)
    for attempt in range(SAVE_RETRIES):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == SAVE_RETRIES - 1:
                raise
            time.sleep(SAVE_RETRY_SECONDS)


class TradeLog:
    """One headered CSV per day: WTA-IBKR\\WTA-IBKR-<platform>_trade_log_yymmdd.csv.
    TRADE rows are appended at entry (to that day's file) and completed at exit
    (in whichever file holds the row); NOTE rows carry rejection instrumentation."""

    def __init__(self, directory=None, now_fn=datetime.now):
        self.dir = directory or TRADE_LOG_DIR
        self.now = now_fn

    def path_for(self, day):
        return os.path.join(self.dir, f"{FILE_TAG}_trade_log_{day:%y%m%d}.csv")

    @property
    def path(self):
        return self.path_for(self.now())

    def files(self):
        if not os.path.isdir(self.dir):
            return []
        pat = re.compile(re.escape(FILE_TAG) + r'_trade_log_\d{6}\.csv$')
        return sorted(os.path.join(self.dir, f) for f in os.listdir(self.dir) if pat.match(f))

    @staticmethod
    def _read(path):
        if not os.path.exists(path):
            return []
        with open(path, 'r', encoding='utf-8', newline='') as fh:
            return list(csv.DictReader(fh))

    def read(self):
        """Every row from every daily file, oldest first."""
        return [r for p in self.files() for r in self._read(p)]

    @staticmethod
    def _write(path, rows):
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8', newline='') as fh:
            w = csv.DictWriter(fh, fieldnames=TRADE_LOG_FIELDS, extrasaction='ignore')
            w.writeheader()
            w.writerows(rows)
        if os.path.exists(path):
            shutil.copy2(path, path + '.bak')
        os.replace(tmp, path)

    def append(self, row):
        path = self.path
        rows = self._read(path)
        rows.append({k: row.get(k, '') for k in TRADE_LOG_FIELDS})
        self._write(path, rows)

    def update(self, trade_id, **fields):
        """Complete the open row for trade_id — newest file first, so a trade
        carried past midnight is still found in the day it was opened."""
        for path in reversed(self.files()):
            rows = self._read(path)
            hit = False
            for r in rows:
                if r.get('trade_id') == str(trade_id) and not r.get('exit_time_et'):
                    r.update({k: v for k, v in fields.items() if k in TRADE_LOG_FIELDS})
                    hit = True
            if hit:
                self._write(path, rows)
                return True
        return False


# ===================================================================
# PURE HELPERS
# ===================================================================
def now_et(dt):
    return dt.astimezone(ET)


def currency_legs(instrument, direction):
    """EUR_USD LONG -> {'EUR': +1, 'USD': -1}; a future is its own leg: MNQ LONG -> {'MNQ': +1}"""
    if is_future(instrument):
        return {instrument: 1 if direction == 'LONG' else -1}
    base, quote = instrument.split('_')[0], instrument.split('_')[-1]
    sign = 1 if direction == 'LONG' else -1
    return {base: sign, quote: -sign}


def calculate_adx(df, period=14):
    """ADX series — arithmetic IDENTICAL to WTA-Bot.py / WTA-Bot-MT5.py."""
    d = pd.DataFrame({'high': df['High'].to_numpy(float), 'low': df['Low'].to_numpy(float),
                      'close': df['Close'].to_numpy(float)})
    d['tr'] = np.maximum(d['high'] - d['low'],
                         np.maximum(abs(d['high'] - d['close'].shift(1)),
                                    abs(d['low'] - d['close'].shift(1))))
    d['up_move'] = d['high'] - d['high'].shift(1)
    d['down_move'] = d['low'].shift(1) - d['low']
    d['+dm'] = np.where((d['up_move'] > d['down_move']) & (d['up_move'] > 0), d['up_move'], 0)
    d['-dm'] = np.where((d['down_move'] > d['up_move']) & (d['down_move'] > 0), d['down_move'], 0)
    d['atr'] = d['tr'].rolling(window=period).mean()
    d['+di'] = 100 * (d['+dm'].rolling(window=period).mean() / d['atr'])
    d['-di'] = 100 * (d['-dm'].rolling(window=period).mean() / d['atr'])
    d['dx'] = 100 * abs(d['+di'] - d['-di']) / (d['+di'] + d['-di'])
    return d['dx'].rolling(window=period).mean()


def adx_threshold(settings, adx_series):
    if not settings.adx_adaptive or adx_series is None or not len(adx_series.dropna()):
        return settings.adx_threshold
    pct = float(np.nanpercentile(adx_series.dropna(), settings.adx_percentile))
    return max(settings.adx_floor, min(settings.adx_ceiling, pct))


def current_box(res):
    """The box of the most recent arrow (R-47) with its R-15 freshness, the
    current banner (for R-59) and the last bar's volume (R-14). None = no arrow
    in the candle window."""
    flags = (res['new_buy'] | res['new_sell']).to_numpy()
    idx = np.flatnonzero(flags)
    if not len(idx):
        return None
    a = int(idx[-1])
    r = res.iloc[a]
    long_ = bool(r['new_buy'])
    box = {
        'key': f"{res.index[a]:%Y-%m-%d %H:%M}",
        'direction': 'LONG' if long_ else 'SHORT',
        'entry': float(r['Close']), 'stop': float(r['stop']),
        'tp1': float(r['tp1']), 'tp2': float(r['tp2']), 'tp3': float(r['tp3']),
        'banner': str(res['trend'].iloc[-1]),
        'last_volume': float(res['Volume'].iloc[-1]) if 'Volume' in res else float('nan'),
        'spent': '',
    }
    box['W'] = abs(box['entry'] - box['stop'])
    after = res.iloc[a + 1:]
    if len(after):
        if long_:
            sl_hit = after.index[after['Low'] <= box['stop']]
            tp_hit = after.index[after['High'] >= box['tp1']]
        else:
            sl_hit = after.index[after['High'] >= box['stop']]
            tp_hit = after.index[after['Low'] <= box['tp1']]
        first = min([t for t in (sl_hit[:1].tolist() + tp_hit[:1].tolist())], default=None)
        if first is not None:
            box['spent'] = 'own SL hit' if len(sl_hit) and sl_hit[0] == first else 'own TP1 hit'
    return box


def malformed(box):
    """R-16, plus R-47's 'arrow and geometry disagree -> malformed, never interpret'."""
    e, s, t1, t2, t3 = (box[k] for k in ('entry', 'stop', 'tp1', 'tp2', 'tp3'))
    if any(math.isnan(v) for v in (e, s, t1, t2, t3)):
        return 'a level is missing'
    if s == t1 or (t1 == t2 == t3):
        return 'SL == TP1 or all TPs equal'
    ordered = (s < e < t1 < t2 < t3) if box['direction'] == 'LONG' else (s > e > t1 > t2 > t3)
    if not ordered:
        return f"level geometry disagrees with the {box['direction']} arrow"
    return ''


def grade(box):
    """R-59: A = banner agrees with the badge, B = banner Neutral, C = opposed."""
    banner = box['banner']
    if banner == 'Neutral':
        return 'B'
    up = 'Up' in banner
    return 'A' if up == (box['direction'] == 'LONG') else 'C'


def same_levels(a, b):
    """R-28 / R-67 §6: the flip test is the levels, not the arrival of a label."""
    return bool(a and b) and all(abs(a[k] - b[k]) < 1e-9 for k in ('entry', 'stop', 'tp1'))


def quote_gates(box, bid, ask, tick, s):
    """R-10, R-11, R-12, R-40 against one quote. Returns (fails, metrics)."""
    long_ = box['direction'] == 'LONG'
    fill = ask if long_ else bid
    W = box['W']
    spread = ask - bid
    x = ((fill - box['entry']) if long_ else (box['entry'] - fill)) / W if W else float('inf')
    risk = (fill - box['stop']) if long_ else (box['stop'] - fill)
    reward = (box['tp2'] - fill) if long_ else (fill - box['tp2'])
    rr = reward / risk if risk > 0 else float('-inf')
    fails = []
    if risk <= 0:
        fails.append(('R-12', f"price {fill} is through the box stop {box['stop']}"))
    else:
        if rr < s.min_rr:
            fails.append(('R-10', f"R/R {rr:.2f} < {s.min_rr:g} (x {x:+.3f})"))
        if risk < s.min_stop_ticks * tick:
            fails.append(('R-11', f"stop {risk / tick:.0f} ticks < {s.min_stop_ticks:g}"))
        if risk < s.min_stop_spread_multiple * spread:
            fails.append(('R-11', f"stop {risk / spread:.1f}x spread < {s.min_stop_spread_multiple:g}x"))
        room = 100 * (1 + x)
        if room < s.min_stop_room_pct:
            fails.append(('R-12', f"stop room {room:.1f}% < {s.min_stop_room_pct:g}%"))
        edge = s.min_stop_room_pct / 100 - 1                     # x at the stop-room edge (-0.5)
        headroom = min((s.rr_boundary_x - x) * W, (x - edge) * W)
        floor = max(s.min_headroom_pct / 100 * W, tick)
        if headroom < floor or headroom <= tick:
            fails.append(('R-40', f"headroom {headroom / W:.1%} of W < {s.min_headroom_pct:g}%"))
    return fails, {'fill': fill, 'x': x, 'rr': rr, 'risk': risk, 'spread': spread}


# ===================================================================
# THE BOT
# ===================================================================
class WtaIbkrBot:
    def __init__(self, client, settings, now_fn=datetime.now, trade_log=None):
        self.client = client
        self.s = settings
        self.now = now_fn
        self.log = trade_log or TradeLog(now_fn=now_fn)
        self.active = _load_json(ACTIVE_TRADES_FILE, {})
        state = _load_json(BOXES_FILE, {})
        self.boxes = state.get('boxes', {})          # instrument -> per-box state
        self.lockouts = state.get('lockouts', {})    # instrument -> R-27 lockout end (iso)
        self.daily_risk = self._load_daily_risk()
        self.risk_tiers = _load_json(RISK_PARAMETERS_FILE, {}).get('risk_tiers', [])
        self.last_bar = {}              # instrument -> open time of the last complete bar evaluated
        self.next_due = {}              # instrument -> when to fetch candles next
        self.flattened_on = None
        self.events = []
        self.unavailable = []           # listed symbols this account cannot trade (set by preflight)

    # ---------------- state ----------------
    def _load_daily_risk(self):
        today = self.now().strftime('%Y-%m-%d')
        data = _load_json(DAILY_RISK_FILE, {})
        return data if data.get('date') == today else {'date': today, 'total_risk': 0.0, 'trades': []}

    def _save_state(self):
        _save_json(ACTIVE_TRADES_FILE, self.active)
        _save_json(BOXES_FILE, {'boxes': self.boxes, 'lockouts': self.lockouts})
        _save_json(DAILY_RISK_FILE, self.daily_risk)

    def _event(self, kind, sym, reason, rule='', **extra):
        self.events.append({'kind': kind, 'symbol': sym, 'reason': reason, 'rule': rule,
                            'time': self.now().strftime('%H:%M:%S'), **extra})
        icon = {'executed': '✅', 'skipped': '⏭️ ', 'failed': '❌', 'closed': '🔒'}.get(kind, '•')
        (logger.error if kind == 'failed' else logger.info)(
            f"{icon} {sym}: {f'[{rule}] ' if rule else ''}{reason}")
        return kind == 'executed'

    def _skip_once(self, name, sym, rule, reason):
        """Log a skip once per box and rule, not on every bar it persists."""
        st = self.boxes.get(name, {})
        tag = f"{rule}:{reason.split(' (')[0]}"
        if st.get('last_skip') == tag:
            return False
        st['last_skip'] = tag
        return self._event('skipped', sym, reason, rule)

    def _et_row_stamp(self):
        et = now_et(self.now())
        return {'date': self.now().strftime('%Y-%m-%d'), 'time_et': et.strftime('%H:%M')}

    # ---------------- startup ----------------
    def preflight(self):
        acct = self.client.account_summary()
        self.client.instruments(refresh=True)
        logger.info(f"✅ IBKR {self.client.environment.upper()} account {self.client.account_id} "
                    f"| {acct.get('currency')} NetLiq {acct.get('NAV')} | available "
                    f"{acct.get('marginAvailable')} | forex as {self.client.forex_sec_type}")
        if self.client.environment == 'live':
            if not self.client.allow_live_orders:
                logger.error("⛔ Platform=live without [IBKR] AllowLiveOrders = true. Refusing to start.")
                return False
            logger.warning("⚠️  LIVE ACCOUNT — REAL orders with REAL money.")
        # Symbols the account cannot trade are skipped LOUDLY (here and in the daily
        # report) rather than silently; only an empty tradeable list stops the bot.
        why = self.client.unavailable_reasons()
        self.unavailable = [f"{sym}->{self.s.instrument_map.get(sym) or 'unmapped'}"
                            + (f" ({why[self.s.instrument_map.get(sym)]})" if self.s.instrument_map.get(sym) in why else '')
                            for sym in self.s.symbols
                            if not self.client.has_instrument(self.s.instrument_map.get(sym, ''))]
        if self.unavailable:
            self.s.symbols = [s for s in self.s.symbols
                              if self.client.has_instrument(self.s.instrument_map.get(s, ''))]
            logger.error(f"⚠️ NOT TRADEABLE on this account, skipped: {self.unavailable}. "
                         f"These will never trade here — remove them from [Trading] SymbolsToTrade "
                         f"or use an account that offers them.")
        if not self.s.symbols:
            logger.error("⛔ None of [Trading] SymbolsToTrade is tradeable on this account. Refusing to start.")
            return False
        logger.info(f"   Trading {len(self.s.symbols)} symbols: {', '.join(self.s.symbols)}")
        wta.load_engine(self.s.engine_path)
        if self.s.dry_run:
            logger.warning("🧪 DRY RUN — gates and sizing run in full, NO orders are sent.")
        self.adopt_untracked_trades()
        self.warn_timeframe_mismatch()
        return True

    def adopt_untracked_trades(self):
        """A bot-tagged trade with no state entry (restart mid-trade) is adopted
        so the trail arm and the exit logging still happen."""
        reverse = {v: k for k, v in self.s.instrument_map.items()}
        for t in self._bot_trades():
            if t['id'] in self.active:
                continue
            units = float(t['currentUnits'])
            direction = 'LONG' if units > 0 else 'SHORT'
            entry = float(t['price'])
            sl = float((t.get('stopLossOrder') or {}).get('price') or 'nan')
            tf = re.search(r'\btf=(\w+)', (t.get('clientExtensions') or {}).get('comment', ''))
            self.active[t['id']] = {
                'trade_id': t['id'], 'instrument': t['instrument'],
                'wta_symbol': reverse.get(t['instrument'], t['instrument']),
                'direction': direction, 'units': abs(units), 'entry': entry, 'stop_loss': sl,
                'risk_price': abs(entry - sl) if not math.isnan(sl) else float('nan'),
                'trailing_armed': bool(t.get('trailingStopLossOrder')), 'mfe_price': 0.0,
                'box': (self.boxes.get(t['instrument']) or {}).get('key', ''), 'adopted': True,
                'granularity': tf.group(1) if tf else None,
            }
            logger.warning(f"⚠️ Adopted untracked bot trade {t['id']} {t['instrument']} "
                           f"{direction} @ {entry} (SL {sl}, timeframe {tf.group(1) if tf else 'unknown'})")
        self._save_state()

    def warn_timeframe_mismatch(self):
        """At startup: say plainly which open trades this run will NOT flip."""
        other = [(tid, st) for tid, st in self.active.items() if st.get('granularity') != self.s.granularity]
        if other:
            desc = ', '.join(f"{st.get('wta_symbol', st['instrument'])} trade {tid} "
                             f"({st.get('granularity') or 'unknown'})" for tid, st in other)
            logger.warning(f"⚠️ {len(other)} open trade(s) were opened on a different timeframe than "
                           f"{self.s.granularity}: {desc}. Arrows on {self.s.granularity} will NOT flip them; "
                           f"they run to their own stop / TP2 / trail.")

    # ---------------- IBKR reads ----------------
    def _bot_trades(self, instrument=None):
        return [t for t in self.client.open_trades(instrument)
                if (t.get('clientExtensions') or {}).get('tag') == BOT_TAG]

    def _foreign_trades(self, instrument):
        return [t for t in self.client.open_trades(instrument)
                if (t.get('clientExtensions') or {}).get('tag') != BOT_TAG]

    # ---------------- session ----------------
    def session_state(self):
        et = now_et(self.now())
        mins = et.hour * 60 + et.minute
        start = self.s.entry_start[0] * 60 + self.s.entry_start[1]
        cutoff = self.s.no_new_entries_after[0] * 60 + self.s.no_new_entries_after[1]
        flat = self.s.flatten_at[0] * 60 + self.s.flatten_at[1]
        if not self.s.restrict_hours:
            # Any-time mode: IBKR trading hours + a live quote are the only market-hours gate.
            return {'et': et, 'trading_day': True, 'before_open': False, 'entries_open': True,
                    'r62_window': False, 'minutes_to_flatten': flat - mins, 'flatten_due': False,
                    'report_due': mins >= flat, 'anytime': True}
        day = et.weekday() in self.s.trading_days
        return {'et': et, 'trading_day': day, 'before_open': mins < start,
                'entries_open': day and start <= mins < cutoff,
                'r62_window': day and cutoff <= mins < flat,
                'minutes_to_flatten': flat - mins,
                'flatten_due': day and self.s.flatten_enabled and mins >= flat,
                'report_due': False, 'anytime': False}

    # ---------------- scanning ----------------
    def _bar_due(self, instrument):
        return self.now() >= self.next_due.get(instrument, datetime.min)

    def _signal_params(self, name):
        return {'swing_left': self.s.swing_left, 'swing_right': self.s.swing_right,
                'stop_buffer': self.client.points_to_price_distance(name, self.s.stop_buffer_pips),
                'fallback_stop': self.client.points_to_price_distance(name, self.s.fallback_stop_pips)}

    def scan_all(self):
        """R-60/R-63: every bar close, symbols in order (MNQ, MES first). Flip
        handling happens per instrument as it is read; entry candidates are
        collected and then taken in R-59 grade order."""
        session = self.session_state()
        candidates = []
        for sym in self.s.symbols:
            name = self.s.instrument_map[sym]
            if not self._bar_due(name):
                continue
            try:
                cand = self.read_instrument(sym, name, session)
                if cand:
                    candidates.append(cand)
            except IbkrError as e:
                logger.error(f"❌ {sym}: IBKR error during scan: {e}")
            except Exception as e:
                logger.error(f"❌ {sym}: scan failed: {e}\n{traceback.format_exc()}")
        for cand in sorted(candidates, key=lambda c: c['grade']):
            try:
                self.try_enter(cand, session)
            except IbkrError as e:
                self._event('failed', cand['sym'], f"IBKR error at entry: {e}")
        self._save_state()

    def read_instrument(self, sym, name, session):
        candles = self.client.candles(name, self.s.granularity, self.s.candle_count)
        df = wta.candles_to_frame(candles)
        if len(df) < 120:
            logger.warning(f"   ⚠️ {name}: only {len(df)} complete bars — skipped")
            return None
        # Evaluate once per newly COMPLETED candle, whatever the granularity: IBKR's
        # own bar times decide (H4+ align to its 17:00 New York day, not midnight).
        # With EvaluateEverySeconds, the same completed-bar box is ALSO re-checked on
        # that cadence in between, against a fresh quote.
        now = self.now()
        dur = timedelta(seconds=self.s.granularity_seconds)
        newest = df.index[-1].to_pydatetime()
        next_close = newest + 2 * dur + timedelta(seconds=self.s.scan_delay)
        every = timedelta(seconds=self.s.evaluate_every) if self.s.evaluate_every > 0 else None
        if self.last_bar.get(name) == newest:
            if every is None:
                retry = max(1.0, min(self.s.granularity_seconds / 5, 30.0))
                self.next_due[name] = now + timedelta(seconds=retry)   # not published yet; poll again soon
                return None
            # between bar closes: re-evaluate on the cadence, but never miss the next close
            self.next_due[name] = min(now + every, next_close) if now < next_close \
                else now + timedelta(seconds=max(1.0, min(self.s.granularity_seconds / 5, 30.0)))
        else:
            self.last_bar[name] = newest
            self.next_due[name] = min(now + every, next_close) if every else next_close

        res = wta.compute(df, **self._signal_params(name))
        box = current_box(res)
        if box is None:
            return None
        forming = candles[-1] if candles and not candles[-1]['complete'] else None
        if forming and not box['spent']:
            # R-15 between closes: the bar still forming can already have hit the box's own levels
            if box['direction'] == 'LONG':
                if forming['low'] <= box['stop']:
                    box['spent'] = 'own SL hit (forming bar)'
                elif forming['high'] >= box['tp1']:
                    box['spent'] = 'own TP1 hit (forming bar)'
            else:
                if forming['high'] >= box['stop']:
                    box['spent'] = 'own SL hit (forming bar)'
                elif forming['low'] <= box['tp1']:
                    box['spent'] = 'own TP1 hit (forming bar)'
        st = self._box_state(name, box)
        box['grade'] = grade(box)

        # ---- an open bot trade on this instrument: flip handling only (R-26 / R-28)
        for t in self._bot_trades(name):
            tdir = 'LONG' if float(t['currentUnits']) > 0 else 'SHORT'
            tstate = self.active.get(t['id'], {})
            if tdir == box['direction']:
                return None             # holding with the badge: the monitor manages it
            if tstate.get('granularity') != self.s.granularity:
                # Opened on another (or an unknown) timeframe: this chart's arrows are not
                # its signal. Leave it to its own stop / TP2 / trail; no new trade on this
                # instrument meanwhile (it would net against the open one).
                if not tstate.get('tf_warned'):
                    tstate['tf_warned'] = True
                    logger.warning(f"⚠️ {sym}: {box['direction']} arrow on {self.s.granularity} against open "
                                   f"{tdir} trade {t['id']} opened on "
                                   f"{tstate.get('granularity') or 'an unknown timeframe'} — NOT flipped; "
                                   f"it stays on its own stop / TP2 / trail")
                return None
            if self.s.ignore_identical_flip and same_levels(box, tstate.get('box_levels')):
                self._skip_once(name, sym, 'R-28', 'flip on byte-identical levels ignored')
                return None
            # USER 2026-10-27: "disregard R-26. flip as you are implemented" — close the
            # trade and reverse into the new box (still subject to every entry gate).
            # No R-27 lockout here: it would block the very reversal that was ruled.
            logger.info(f"🔁 {sym}: badge flipped to {box['direction']} against open "
                        f"{tdir} trade {t['id']} — closing and reversing")
            if not self.close_bot_trade(t['id'], 'flip (reversal)'):
                return None                     # still open: never reverse on top of it; next cycle retries

        if not session['trading_day'] or session['before_open']:
            return None
        return {'sym': sym, 'name': name, 'box': box, 'df': res, 'grade': box['grade']}

    def _box_state(self, name, box):
        """Per-instrument state for the CURRENT box. A new box resets it, unless
        its levels are byte-identical to the previous one (R-28)."""
        st = self.boxes.get(name)
        levels = {k: box[k] for k in ('entry', 'stop', 'tp1')}
        if st and (st.get('key') == box['key'] or
                   (self.s.ignore_identical_flip and same_levels(levels, st.get('levels')))):
            return st
        st = {'key': box['key'], 'levels': levels, 'direction': box['direction'], 'traded': False,
              'reentries': 0, 'last_exit': None, 'last_skip': '', 'notes': []}
        self.boxes[name] = st
        logger.info(f"📦 {name}: new {box['direction']} box {box['key']} | {self.chart_labels(name, box)}")
        return st

    def chart_labels(self, name, box):
        """The box exactly as the indicator draws it: banner, Stop Loss / Entry /
        Take Profit 1-3 at the instrument's tick, with the $ distance from Entry
        at the size this bot would trade (the chart shows $ per contract)."""
        c = self.client
        try:
            rp = lambda v: c.round_price(name, v)                         # noqa: E731
            units = self.units_for(name, box['entry'], box['stop'])
            rate = c.quote_home_rate(name)
            usd = lambda v: f" (${abs(v - box['entry']) * units * rate:,.2f})"   # noqa: E731
        except Exception:
            rp, usd = (lambda v: f"{v:.5g}"), (lambda v: '')               # noqa: E731
        return (f"Current Reading is {box['banner']} | Stop Loss: {rp(box['stop'])}{usd(box['stop'])} | "
                f"Entry: {rp(box['entry'])} | Take Profit 1: {rp(box['tp1'])}{usd(box['tp1'])} | "
                f"Take Profit 2: {rp(box['tp2'])}{usd(box['tp2'])} | "
                f"Take Profit 3: {rp(box['tp3'])}{usd(box['tp3'])}")

    # ---------------- risk / portfolio ----------------
    def units_for(self, name, fill, stop):
        c = self.client
        if name.upper() in self.s.unit_overrides:
            return self.s.unit_overrides[name.upper()]
        if is_future(name) and self.s.sizing_mode == 'pip':  # MNQ / MES: whole contracts
            return float(self.s.futures_contracts)
        if self.s.sizing_mode == 'pip':                      # R-21: $1/pip by the quote currency
            spec = c.instrument(name)
            return float(c.round_units(name, self.s.usd_per_pip / (spec.pip_size * c.quote_home_rate(name))))
        if self.s.sizing_mode == 'fixed':
            return self.s.fixed_units.get(name.upper(), 0.0)
        budget, _ = self.risk_budget()
        return c.units_for_risk(name, fill, stop, budget, self.s.max_units) if budget > 0 else 0.0

    def risk_budget(self):
        acct = self.client.account_summary()
        balance = float(acct.get('NAV') or acct.get('balance') or 0)
        tiers = sorted(self.risk_tiers, key=lambda t: t['account_balance'], reverse=True)
        tier = next((t for t in tiers if balance >= t['account_balance']), tiers[-1] if tiers else None)
        if tier is None:
            return 0.0, 'no risk tier loaded'
        budget = min(self.s.risk_per_trade, float(tier.get('max_risk_per_trade') or self.s.risk_per_trade))
        return budget, f"tier {tier.get('account_size')}"

    def portfolio_fails(self, name, direction):
        """R-24 (per-currency net legs), R-42b (forex concurrency)."""
        fails = []
        if is_future(name):
            n = sum(1 for st in self.active.values() if is_future(st['instrument']))
            if n >= self.s.max_concurrent_futures:
                fails.append(('FUT-CAP', f"{n} concurrent futures (max {self.s.max_concurrent_futures})"))
        else:
            n = sum(1 for st in self.active.values() if not is_future(st['instrument']))
            if n >= self.s.max_concurrent_forex:
                fails.append(('R-42b', f"{n} concurrent forex positions (max {self.s.max_concurrent_forex})"))
        net = {}
        for st in self.active.values():
            for cur, sgn in currency_legs(st['instrument'], st['direction']).items():
                net[cur] = net.get(cur, 0) + sgn
        for cur, sgn in currency_legs(name, direction).items():
            before = net.get(cur, 0)
            after = before + sgn
            if before != 0 and (after == 0 or (after > 0) != (before > 0)):
                fails.append(('R-24', f"would drive net {cur} legs {before:+d} -> {after:+d}"))
            elif abs(after) > self.s.max_per_currency:
                fails.append(('R-24', f"net {cur} legs would reach {after:+d} (max {self.s.max_per_currency})"))
        return fails

    def _note(self, cand, tag, extra):
        """R-27 / R-62 mandatory rejection instrumentation, once per box."""
        st = self.boxes[cand['name']]
        if tag in st['notes']:
            return
        st['notes'].append(tag)
        box = cand['box']
        self.log.append({**self._et_row_stamp(), 'row_type': 'NOTE', 'rule_tag': tag,
                         'wta_symbol': cand['sym'], 'instrument': cand['name'],
                         'direction': box['direction'], 'box': box['key'], 'grade': box['grade'],
                         'planned_entry': box['entry'], 'stop_loss': box['stop'], 'tp1': box['tp1'],
                         'tp2': box['tp2'], 'tp3': box['tp3'], 'banner': box['banner'],
                         'notes': f"{extra}; passed every other gate — resolve from the box's "
                                  f"own outcome under the exit rules, never peak excursion"})
        self._event('skipped', cand['sym'], f"{tag}: {extra} (logged for resolution)", tag.split('-REJ')[0])

    # ---------------- entry ----------------
    def entry_fails(self, cand, session, price):
        """Every entry gate for one candidate against one quote. Returns
        (fails, metrics) — fails is a list of (rule, message)."""
        c, s = self.client, self.s
        name, box = cand['name'], cand['box']
        st = self.boxes[name]
        spec = c.instrument(name)
        fails = []

        bad = malformed(box)
        if bad:
            fails.append(('R-16', bad))
        if box['spent']:
            fails.append(('R-15', f"box spent — {box['spent']}"))
        if st.get('traded'):
            last = st.get('last_exit') or {}
            if not (s.allow_reentry_after_trail and last.get('reason') == 'trailing stop'):
                fails.append(('R-44', 'box already traded and not eligible for re-entry'))
            elif st.get('reentries', 0) >= s.max_reentries_per_box:
                fails.append(('R-44', f"max {s.max_reentries_per_box} re-entry per box used"))
            else:
                fill = price.ask if box['direction'] == 'LONG' else price.bid
                worse = fill > last['price'] if box['direction'] == 'LONG' else fill < last['price']
                if worse:
                    fails.append(('R-44', f"re-entry {fill} worse than the trail exit {last['price']}"))
        if not price.tradeable:
            fails.append(('MKT', 'market closed'))
        vol = box.get('last_volume', float('nan'))
        if not math.isnan(vol) and vol <= s.min_bar_volume:
            fails.append(('R-14', f"last bar volume {vol:g} <= {s.min_bar_volume:g}"))
        if self._foreign_trades(name):
            fails.append(('OWN', 'a non-bot trade is open on this instrument'))

        qf, m = quote_gates(box, price.bid, price.ask, spec.tick_size, s)
        fails += qf
        fails += self.portfolio_fails(name, box['direction'])

        if s.adx_mode in ('gate', 'shadow'):
            series = calculate_adx(cand['df'])
            m['adx'] = None if pd.isna(series.iloc[-1]) else float(series.iloc[-1])
            m['adx_thr'] = adx_threshold(s, series)
            m['adx_would_block'] = m['adx'] is not None and m['adx'] < m['adx_thr']
            if m['adx_would_block'] and s.adx_mode == 'gate':
                fails.append(('ADX', f"ADX {m['adx']:.1f} < {m['adx_thr']:.1f}"))

        lock = self.lockouts.get(name)
        if lock and self.now() < datetime.fromisoformat(lock):
            mins = (datetime.fromisoformat(lock) - self.now()).total_seconds() / 60
            fails.append(('R-27', f"{mins:.0f} min left of the post-flip/stop-out bar"))
        if session['r62_window']:
            fails.append(('R-62', f"{session['minutes_to_flatten']} min to the 16:15 flatten"))
        elif not session['entries_open']:
            fails.append(('SESSION', 'outside the entry window'))
        return fails, m

    def try_enter(self, cand, session):
        c, s = self.client, self.s
        sym, name, box = cand['sym'], cand['name'], cand['box']
        spec = c.instrument(name)
        pip = spec.pip_size

        fails, m = self.entry_fails(cand, session, c.price(name))
        rules = {r for r, _ in fails}
        if rules == {'R-27'}:
            lock = datetime.fromisoformat(self.lockouts[name])
            since = s.post_flip_minutes - (lock - self.now()).total_seconds() / 60
            return self._note(cand, 'R27-REJECT', f"{since:.0f} min since the triggering close")
        if rules == {'R-62'}:
            return self._note(cand, 'R62-REJECT', f"{session['minutes_to_flatten']} min to flatten")
        if fails:
            rule, msg = fails[0]
            return self._skip_once(name, sym, rule, msg + (f" (+{len(fails) - 1} more)" if len(fails) > 1 else ''))

        direction = box['direction']
        units = self.units_for(name, m['fill'], box['stop'])
        same_side = sum(1 for st in self.active.values() if st['direction'] == direction)
        if same_side >= s.direction_cap:                                   # R-23
            units = float(c.round_units(name, units / 2))
            logger.info(f"   ✂️ R-23: {same_side} {direction} positions open — size halved to {units:g}")
        if units <= 0:
            return self._skip_once(name, sym, 'SIZE', f"cannot size {name}")
        risk_usd = units * m['risk'] * c.quote_home_rate(name)
        if risk_usd < s.min_risk_usd:                                      # R-25
            return self._skip_once(name, sym, 'R-25', f"designed risk ${risk_usd:.2f} < ${s.min_risk_usd:g}")
        margin = c.margin_required_home(name, units, m['fill'])
        avail = float(c.account_summary().get('marginAvailable') or 0)
        if margin > avail * s.max_margin_utilisation:
            return self._skip_once(name, sym, 'MARGIN', f"margin ${margin:,.2f} > "
                                   f"{s.max_margin_utilisation:.0%} of ${avail:,.2f} available")

        # ---- R-48: re-verify every quote-dependent gate against a FRESH quote
        fresh = c.price(name)
        fails2, m2 = self.entry_fails(cand, session, fresh)
        if fails2:
            rule, msg = fails2[0]
            return self._skip_once(name, sym, rule, f"failed on the fresh quote at submit (R-48): {msg}")
        m = m2
        risk_usd = units * m['risk'] * c.quote_home_rate(name)
        if risk_usd < s.min_risk_usd:
            return self._skip_once(name, sym, 'R-25', f"risk ${risk_usd:.2f} < ${s.min_risk_usd:g} at submit (R-48)")

        tp_level = {'tp1': box['tp1'], 'tp2': box['tp2'], 'tp3': box['tp3']}.get(s.take_profit_level)
        bound = None
        if s.max_slippage_pips > 0:
            slip = s.max_slippage_pips * pip
            bound = m['fill'] + slip if direction == 'LONG' else m['fill'] - slip
        reentry = bool(self.boxes[name].get('traded'))
        logger.info(f"   📐 {direction} {units:g} {name} @ ~{m['fill']} | box E {box['entry']} SL {box['stop']} "
                    f"TP2 {box['tp2']} | x {m['x']:+.3f} R/R {m['rr']:.2f} | risk ${risk_usd:,.2f} | "
                    f"grade {box['grade']}{' | R-44 RE-ENTRY' if reentry else ''}")

        row = {**self._et_row_stamp(), 'row_type': 'TRADE', 'wta_symbol': sym, 'instrument': name,
               'direction': direction, 'box': box['key'], 'grade': box['grade'],
               'planned_entry': box['entry'], 'stop_loss': c.round_price(name, box['stop']),
               'tp1': c.round_price(name, box['tp1']), 'tp2': c.round_price(name, box['tp2']),
               'tp3': c.round_price(name, box['tp3']), 'box_w_pips': f"{box['W'] / pip:.1f}",
               'x': f"{m['x']:+.3f}", 'rr': f"{m['rr']:.2f}", 'units': f"{units:g}",
               'risk_usd': f"{risk_usd:.2f}", 'spread_pips': f"{m['spread'] / pip:.1f}",
               'adx': '' if m.get('adx') is None else f"{m['adx']:.1f}",
               'adx_threshold': '' if m.get('adx_thr') is None else f"{m['adx_thr']:.1f}",
               'adx_would_block': '' if 'adx_would_block' not in m else ('yes' if m['adx_would_block'] else 'no'),
               'banner': box['banner'],
               'rule_tag': 'R-44' if reentry else '', 'dry_run': 'yes' if s.dry_run else ''}

        if s.dry_run:
            self.boxes[name]['traded'] = True
            self.log.append({**row, 'exit_reason': 'DRY-RUN (not sent)'})
            return self._event('skipped', sym, f"DRY RUN — would {direction} {units:g} {name}")

        signed = units if direction == 'LONG' else -units
        try:
            result = c.market_order(name, signed, stop_loss=box['stop'], take_profit=tp_level,
                                    price_bound=bound, tag=BOT_TAG,
                                    comment=f"WTA {sym} {direction} tf={s.granularity} box {box['key']} "
                                            f"grade {box['grade']}")
        except IbkrError as e:
            return self._event('failed', sym, f"order rejected [{e.error_code}] {e}")

        filled = abs(result.units) or units
        notes = (f"slip {abs(result.fill_price - m['fill']) / pip:.1f}p vs quote; box as drawn: "
                 f"{self.chart_labels(name, box)}")
        if abs(filled - units) > 1e-9:                                     # R-04
            notes += f"; R-04 PARTIAL FILL {filled:g} of {units:g}"
            logger.warning(f"   ⚠️ R-04: filled {filled:g} of intended {units:g}")
        risk_price = abs(result.fill_price - box['stop'])
        risk_usd = filled * risk_price * c.quote_home_rate(name)
        st = self.boxes[name]
        st['traded'] = True
        if reentry:
            st['reentries'] = st.get('reentries', 0) + 1
        self.active[result.trade_id] = {
            'trade_id': result.trade_id, 'instrument': name, 'wta_symbol': sym,
            'direction': direction, 'units': filled, 'entry': result.fill_price,
            'stop_loss': box['stop'], 'tp1': box['tp1'], 'risk_price': risk_price,
            'risk_usd': risk_usd, 'trailing_armed': False, 'mfe_price': 0.0,
            'box': box['key'], 'box_levels': st['levels'], 'grade': box['grade'],
            'granularity': s.granularity,       # only arrows on this timeframe may flip it
            'opened_at': self.now().strftime('%Y-%m-%d %H:%M:%S'),
        }
        self.daily_risk['total_risk'] = float(self.daily_risk.get('total_risk', 0)) + risk_usd
        self.daily_risk.setdefault('trades', []).append(
            {'time': self.now().strftime('%H:%M:%S'), 'instrument': name, 'risk': risk_usd})
        self._save_state()
        self.log.append({**row, 'trade_id': result.trade_id, 'actual_fill': result.fill_price,
                         'units': f"{filled:g}", 'risk_usd': f"{risk_usd:.2f}", 'notes': notes})
        return self._event('executed', sym, f"{direction} {filled:g} {name} @ {result.fill_price} "
                           f"(trade {result.trade_id}), SL {box['stop']:.5g}, grade {box['grade']}",
                           risk=risk_usd)

    # ---------------- management ----------------
    def monitor(self):
        """R-30 arm at +0.25R, R-29 trail 0.5R (IBKR server-side, from the
        favourable extreme), R-57 trail must clear one spread. Exits detected here."""
        if not self.active:
            return
        self._guard_exits()
        open_trades = {t['id']: t for t in self._bot_trades()}
        prices = self.client.pricing(*sorted({st['instrument'] for st in self.active.values()}))
        trail_values = self._trail_values(open_trades)
        for tid, st in list(self.active.items()):
            if tid not in open_trades:
                self.record_closed(tid)
                continue
            if st.get('trailing_armed') and 'trailingStopLossOrder' not in open_trades[tid]:
                # IBKR no longer lists the trail (2026-11-10: an OCA cascade cancelled it).
                # Clear the flag so the R-30 check below arms a fresh one.
                logger.error(f"   🛡️ Trade {tid}: its trailing stop is no longer working at IBKR "
                             f"— re-arming it")
                st['trailing_armed'] = False
            p = prices.get(st['instrument'])
            if st.get('trailing_armed'):
                self._log_trail_move(tid, st, trail_values.get(tid))
            if p is None or st.get('trailing_armed') or not st.get('risk_price'):
                if p is not None:
                    self._track_mfe(st, p)
                continue
            mfe = self._track_mfe(st, p)
            R = st['risk_price']
            if mfe < self.s.trail_arm_r * R:
                continue
            dist = self.s.trail_r * R
            if dist <= p.spread:                                          # R-57
                if not st.get('r57_logged'):
                    st['r57_logged'] = True
                    logger.info(f"   R-57: {tid} trail of {dist:.5g} would sit inside one spread "
                                f"({p.spread:.5g}) — leaving the existing stop, will retry")
                continue
            pip = self.client.instrument(st['instrument']).pip_size
            logger.info(f"🎯 {st.get('wta_symbol', st['instrument'])} trade {tid} reached "
                        f"+{mfe / R:.2f}R — arming a {dist / pip:.1f}-pip (0.5R) trailing stop (R-29/R-30)")
            try:
                self.client.activate_trailing(tid, dist, cancel_stop_loss=self.s.trail_cancels_hard_stop,
                                              instrument=st['instrument'])
                st['trailing_armed'] = True
                st['trail_distance'] = dist
            except IbkrError as e:
                logger.error(f"❌ Trail arm failed on {tid}: {e} — hard stop still in place")
        self._save_state()

    def _guard_exits(self):
        """Every cycle: compare our exit orders with IBKR's live order list and re-place any
        that IBKR has dropped (ibkr_adapter.ensure_protection). Never raises."""
        if self.s.dry_run:
            return
        try:
            self.client.ensure_protection()
        except Exception as e:                  # a failed check must not stop the loop
            logger.error(f"❌ Exit-order check failed: {e}")

    def _trail_values(self, open_trades):
        """{trade id: IBKR's current trailing-stop price}. Read from the open trade's
        trailingStopLossOrder; falls back to pending orders if a trade lacks the value."""
        armed = [tid for tid, st in self.active.items() if st.get('trailing_armed') and tid in open_trades]
        values = {}
        for tid in armed:
            v = (open_trades[tid].get('trailingStopLossOrder') or {}).get('trailingStopValue')
            if v not in (None, ''):
                values[tid] = float(v)
        if len(values) < len(armed):
            try:
                for o in self.client.pending_orders():
                    if o.get('type') == 'TRAILING_STOP_LOSS' and o.get('tradeID') in armed \
                            and o.get('trailingStopValue') not in (None, ''):
                        values.setdefault(o['tradeID'], float(o['trailingStopValue']))
            except IbkrError as e:
                logger.warning(f"   ⚠️ Could not read trailing-stop levels: {e}")
        return values

    def _log_trail_move(self, tid, st, value):
        """Print the trail's first level, then each advance of >= TrailLogMinMoveR."""
        R = st.get('risk_price')
        if value is None or not R:
            return
        long_ = st['direction'] == 'LONG'
        last = st.get('trail_logged')
        if last is not None:
            advance = (value - last) if long_ else (last - value)
            if advance < self.s.trail_log_min_r * R:
                return
        locked = ((value - st['entry']) if long_ else (st['entry'] - value)) / R
        name = st.get('wta_symbol', st['instrument'])
        fmt_px = lambda v: self.client.round_price(st['instrument'], v)   # noqa: E731
        if last is None:
            logger.info(f"🔼 {name} trade {tid} trail at {fmt_px(value)} (locks {locked:+.2f}R)")
        else:
            logger.info(f"🔼 {name} trade {tid} trail moved {fmt_px(last)} → {fmt_px(value)} "
                        f"(now locks {locked:+.2f}R)")
        st['trail_logged'] = value

    @staticmethod
    def _track_mfe(st, p):
        long_ = st['direction'] == 'LONG'
        exit_px = p.bid if long_ else p.ask
        move = (exit_px - st['entry']) if long_ else (st['entry'] - exit_px)
        st['mfe_price'] = max(st.get('mfe_price', 0.0), move)
        return st['mfe_price']

    def _read_closed_trade(self, tid, retry=True):
        """GET the closed trade. Right after a close IBKR can answer 404 NO_SUCH_TRADE
        for a moment (10/28, trade 33), so one retry after a second."""
        for attempt in (1, 2) if retry else (1,):
            try:
                return self.client.get_trade(tid)
            except IbkrError as e:
                if attempt == 2 or not retry:
                    logger.error(f"❌ Could not read closed trade {tid}: {e}")
                    return {}
                time.sleep(1)
        return {}

    def record_closed(self, tid, close_result=None):
        """Book a closed trade. close_result = the OrderResult of the bot's own close,
        whose fill carries the realized P/L — used whenever the trade read is incomplete."""
        st = self.active.pop(tid)
        fill = (close_result.closed_details.get(tid) if close_result is not None
                and close_result.filled else None)
        t = self._read_closed_trade(tid, retry=fill is None)
        if fill and not t.get('realizedPL'):
            t = {**t, 'realizedPL': fill.get('realizedPL'), 'financing': fill.get('financing', ''),
                 'averageClosePrice': fill.get('price') or close_result.fill_price,
                 'closeTime': t.get('closeTime') or (close_result.raw.get('orderFillTransaction') or {}).get('time')}
        reason = st.pop('pending_exit_reason', None)
        if not reason:
            for key, label in (('trailingStopLossOrder', 'trailing stop'), ('stopLossOrder', 'stop loss'),
                               ('takeProfitOrder', 'take profit')):
                if (t.get(key) or {}).get('state') == 'FILLED':
                    reason = label
                    break
        reason = reason or 'closed outside the bot'
        exit_px = float(t.get('averageClosePrice') or 'nan')
        pnl = float(t.get('realizedPL') or 0)                              # R-05: from the fill, never narrated
        risk_usd = float(st.get('risk_usd') or 0)
        mfe_r = st.get('mfe_price', 0.0) / st['risk_price'] if st.get('risk_price') else float('nan')
        closed_at = t.get('closeTime')
        exit_dt = (parse_ibkr_time(closed_at) if closed_at else None) or self.now()
        name = st['instrument']
        box_st = self.boxes.get(name)
        if box_st is not None and box_st.get('key') == st.get('box'):
            box_st['last_exit'] = {'reason': reason, 'price': exit_px, 'time': exit_dt.isoformat()}
        if reason == 'stop loss':                                          # R-27: stop-out bar
            self.lockouts[name] = (exit_dt + timedelta(minutes=self.s.post_flip_minutes)).isoformat()
        self.log.update(tid, exit_time_et=now_et(exit_dt).strftime('%H:%M'),
                        exit_price='' if math.isnan(exit_px) else exit_px, exit_reason=reason,
                        pnl_usd=f"{pnl:.2f}", pnl_r=f"{pnl / risk_usd:.2f}" if risk_usd else '',
                        mfe_r='' if math.isnan(mfe_r) else f"{mfe_r:.2f}",
                        trail_armed='yes' if st.get('trailing_armed') else 'no',
                        financing=t.get('financing', ''))
        self._save_state()
        return self._event('closed', st.get('wta_symbol', tid),
                           f"trade {tid} {st.get('direction')} closed by {reason} @ {exit_px} — "
                           f"P/L ${pnl:,.2f}", pnl=pnl)

    def close_bot_trade(self, tid, reason):
        """True when the trade is closed. A refused close (10/29 trade 22: MARKET_HALTED)
        leaves it open and tracked, so it is never booked as closed."""
        if self.s.dry_run:
            logger.info(f"   🧪 DRY RUN — would close trade {tid} ({reason})")
            return True
        try:
            result = self.client.close_trade(tid)
        except IbkrError as e:
            logger.error(f"❌ Could not close trade {tid} ({reason}): {e}")
            return False
        if not result.filled:
            logger.error(f"❌ Could not close trade {tid} ({reason}): IBKR refused it — "
                         f"{result.cancel_reason or 'no fill'}. The trade is still open.")
            return False
        if tid in self.active:
            self.active[tid]['pending_exit_reason'] = reason
            self.record_closed(tid, close_result=result)
        return True

    def _flatten_applies(self, instrument):
        return self.s.flatten_futures if is_future(instrument) else self.s.flatten_forex

    def flatten_all(self, reason='R-61 flatten 16:15 ET'):
        self.adopt_untracked_trades()
        everything = self._bot_trades()
        trades = [t for t in everything if self._flatten_applies(t['instrument'])]
        kept = len(everything) - len(trades)
        if kept:
            logger.info(f"   ↪️ {kept} trade(s) carried past the flatten by asset-class policy "
                        f"(futures {'flatten' if self.s.flatten_futures else 'carry'}, "
                        f"forex {'flatten' if self.s.flatten_forex else 'carry'})")
        logger.info(f"\n🔔 {reason}: closing {len(trades)} bot trade(s)")
        for t in trades:
            self.close_bot_trade(t['id'], reason)

    # ---------------- R-64 daily report ----------------
    # Styled like the WTA-TV-Indicator EOD report (WTA-TV-Indicator\programs\build_report_*.py
    # and wta_daily_pnl_strip.py): white page, inline styles only, h2 sections, accent cards,
    # a P&L tile for every day traded. A dark <style> block rendered unreadable in the user's
    # mail client on 2026-09-02, so every element carries its own colours.
    def report_about(self):
        """(description, [(label, value), ...]) for the report's 'About this bot' card.
        Supertrend-Bot-IBKR overrides this."""
        s = self.s
        hm = lambda t: f"{t[0]:02d}:{t[1]:02d}"
        desc = ("Trades the <b>WTA arrow/box strategy</b> on 5-minute IBKR bars. Direction is "
                "the most recent BUY/SELL arrow; entry, stop and targets come from that "
                "arrow's box. Every WTA_RULES.md gate is checked at signal time and again on a "
                "fresh quote at submit. A trade carries a hard stop and a TP2 take profit, then "
                "a server-side trailing stop once it is in profit. An opposite arrow closes and "
                "reverses it.")
        adx = (f"{s.adx_mode} (&ge; {s.adx_threshold:g}{', adaptive' if s.adx_adaptive else ''})"
               if s.adx_mode != 'off' else 'off')
        facts = [
            ('Strategy', 'WTA Pine v1.6 port &middot; M5 bars &middot; WTA_RULES.md gates'),
            ('Instruments', ', '.join(s.symbols) + ' (quarterly contracts, auto-rolled)'),
            ('Exits', f"hard stop + {s.take_profit_level.upper()} take profit (OCA); trail "
                      f"{s.trail_r:g}R behind, armed at +{s.trail_arm_r:g}R"),
            ('Gates', f"ADX {adx} &middot; margin &le; {s.max_margin_utilisation:.0%} of available"),
            ('Size', f"{s.futures_contracts:g} contract per trade"),
        ]
        return desc, facts

    def _report_session_fact(self):
        s = self.s
        hm = lambda t: f"{t[0]:02d}:{t[1]:02d}"
        return ('Session', f"entries {hm(s.entry_start)}&ndash;{hm(s.no_new_entries_after)} ET, "
                           f"flatten {hm(s.flatten_at)} ET")

    def daily_report(self):
        import html as _h
        esc = lambda v: _h.escape(str(v if v is not None else ''))
        now = self.now()
        today = now.strftime('%Y-%m-%d')
        rows = self.log.read()
        trades = [r for r in rows if r.get('row_type') == 'TRADE' and not r.get('dry_run')]
        closed = [r for r in trades if r.get('pnl_usd')]

        def num(v, default=0.0):
            try:
                return float(str(v).replace('$', '').replace(',', '').replace('+', ''))
            except (TypeError, ValueError):
                return default

        # every day traded -> P&L, count; trade stats across all days
        by_day, cnt = {}, {}
        for r in closed:
            by_day[r['date']] = by_day.get(r['date'], 0.0) + num(r['pnl_usd'])
            cnt[r['date']] = cnt.get(r['date'], 0) + 1
        cum = round(sum(by_day.values()), 2)
        all_w = sum(1 for r in closed if num(r['pnl_usd']) > 0)
        all_l = sum(1 for r in closed if num(r['pnl_usd']) < 0)

        today_rows = [r for r in rows if r.get('date') == today]
        today_trades = sorted([r for r in today_rows if r.get('row_type') == 'TRADE'],
                              key=lambda r: r.get('time_et') or '')
        today_other = [r for r in today_rows if r.get('row_type') != 'TRADE']
        today_closed = [r for r in today_trades if r.get('pnl_usd')]
        pnl = round(sum(num(r['pnl_usd']) for r in today_closed), 2)
        wins = [r for r in today_closed if num(r['pnl_usd']) > 0]
        losses = [r for r in today_closed if num(r['pnl_usd']) < 0]
        scratch = len(today_closed) - len(wins) - len(losses)
        total_r = sum(num(r.get('pnl_r')) for r in today_closed)

        grades = {}
        for r in closed:
            if r.get('pnl_r') and r.get('grade'):
                grades.setdefault(r['grade'], []).append(num(r['pnl_r']))
        rules = {}
        for e in self.events:
            if e['kind'] == 'skipped' and e.get('rule'):
                rules[e['rule']] = rules.get(e['rule'], 0) + 1
        open_risk = sum(float(st.get('risk_usd') or 0) for st in self.active.values())
        try:
            acct = self.client.account_summary()
            nav = num(acct.get('NAV'), None)
            ccy = acct.get('currency') or 'USD'
        except Exception:
            nav, ccy = None, 'USD'

        # ---- palette and building blocks (WTA-TV build_report_*.py) ----
        BG, CARD, INK, MUT, LINE = '#ffffff', '#f6f7f9', '#1b1d21', '#5c6370', '#d9dce1'
        GRN, RED, AMB, BLU = '#0f7b3f', '#b3261e', '#8a5a00', '#1a3a8f'
        F = "-apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"

        def money(v):
            if not v:
                return '$0.00'
            return ('+$' if v > 0 else '&minus;$') + f"{abs(v):,.2f}"

        def pcol(v):
            return GRN if v > 0 else (RED if v < 0 else MUT)

        def h2(t):
            return (f'<h2 style="font:600 19px {F};color:{INK};margin:30px 0 10px;'
                    f'padding-bottom:7px;border-bottom:2px solid {LINE}">{t}</h2>')

        def p(t):
            return f'<p style="font:15px/1.65 {F};color:{INK};margin:0 0 12px">{t}</p>'

        def b(t, col=INK):
            return f'<b style="color:{col}">{t}</b>'

        def card(title, body, accent=INK):
            return (f'<div style="background:{CARD};border-left:4px solid {accent};border-radius:4px;'
                    f'padding:13px 16px;margin:0 0 13px">'
                    f'<div style="font:700 14px {F};color:{accent};margin-bottom:6px">{title}</div>'
                    f'<div style="font:14px/1.6 {F};color:{INK}">{body}</div></div>')

        TD = f'padding:7px 9px;border-bottom:1px solid {LINE};font:13px {F};color:{INK}'
        TDN = TD + ';font-variant-numeric:tabular-nums'
        TDR = TDN + ';text-align:right'
        TH = f'padding:7px 9px;border-bottom:2px solid {LINE};font:700 12px {F};color:{MUT};text-align:left'
        THR = TH + ';text-align:right'

        def table(heads, body_rows, right=()):
            out = ['<table style="border-collapse:collapse;width:100%;margin:0 0 12px">', '<tr>']
            out += [f'<th style="{THR if i in right else TH}">{h}</th>' for i, h in enumerate(heads)]
            out.append('</tr>')
            out += body_rows
            out.append('</table>')
            return ''.join(out)

        env = self.client.environment
        dry = f' &middot; <b style="color:{AMB}">DRY RUN</b>' if self.s.dry_run else ''
        A = [f'<html><body style="margin:0;padding:0;background:{BG}">',
             f'<div style="max-width:880px;margin:0 auto;padding:26px 22px;background:{BG}">']

        # ---- header ----
        A.append(f'<div style="font:700 25px {F};color:{INK};margin:0 0 4px">'
                 f'{esc(REPORT_TITLE)} daily report</div>')
        A.append(f'<div style="font:14px {F};color:{MUT};margin:0 0 20px">'
                 f'{now:%A} {now.day} {now:%B %Y} &middot; Interactive Brokers {env.capitalize()} '
                 f'&middot; account {esc(self.client.account_id)}'
                 f'{dry}'
                 f'</div>')

        # ---- about this bot ----
        desc, facts = self.report_about()
        facts = list(facts) + [self._report_session_fact(),
                               ('Account', f"{esc(self.client.account_id)} ({env}) &middot; IB Gateway "
                                           f"port {esc(self.client.port)} &middot; client ID "
                                           f"{esc(self.client.client_id)}")]
        frows = ''.join(f'<tr><td style="padding:3px 14px 3px 0;font:600 13px {F};color:{MUT};'
                        f'white-space:nowrap;vertical-align:top">{k}</td>'
                        f'<td style="padding:3px 0;font:13px/1.5 {F};color:{INK}">{v}</td></tr>'
                        for k, v in facts)
        A.append(card(f'{esc(REPORT_TITLE)} &middot; {esc(BOT_TAG)}',
                      f'<div style="margin:0 0 10px">{desc}</div>'
                      f'<table style="border-collapse:collapse">{frows}</table>', BLU))

        # ---- result ----
        A.append(h2('Result'))
        if today_closed:
            A.append(p(f"{len(today_trades)} trade{'s' if len(today_trades) != 1 else ''} taken, "
                       f"{len(today_closed)} closed. Session P&amp;L {b(money(pnl), pcol(pnl))}"
                       + (f" ({total_r:+.2f}R)" if any(r.get('pnl_r') for r in today_closed) else '')
                       + '.'))
        elif today_trades:
            A.append(p(f"{len(today_trades)} trade(s) taken, none closed yet."))
        else:
            A.append(p("No trades today."))
        A.append(p(b(f"Wins {len(wins)} &middot; losses {len(losses)} &middot; scratch {scratch}")
                   + f" &middot; still open {len(self.active)}"
                   + (f" (designed risk ${open_risk:,.2f}, R-31 worst case "
                      f"${open_risk * self.s.realised_risk_multiple:,.2f})" if self.active else '')))
        A.append(p(f"Cumulative realised {b(money(cum), pcol(cum))} over {len(by_day)} trading "
                   f"day{'s' if len(by_day) != 1 else ''}"
                   + (f" &middot; net liquidation {b(f'{ccy} {nav:,.2f}')}" if nav is not None else '')
                   + '.'))

        # ---- daily P&L strip (wta_daily_pnl_strip.py) ----
        if by_day:
            A.append(h2('Daily P&amp;L &mdash; every day traded'))
            cells = []
            for d in sorted(by_day):
                v = by_day[d]
                bg = '#eef8f2' if v > 0 else ('#fdf1f0' if v < 0 else '#f4f6fa')
                bd, bw = ('#2f6b4f', '2px') if d == today else (LINE, '1px')
                cells.append(f'<td style="width:11%;border:{bw} solid {bd};border-radius:6px;background:{bg};'
                             f'padding:5px 7px;text-align:center;font-family:{F}">'
                             f'<div style="font-size:10px;color:{MUT}">{d[5:].replace("-", "/")}</div>'
                             f'<div style="font-size:13px;font-weight:bold;color:{pcol(v)}">'
                             f'{"+" if v > 0 else ""}{v:,.2f}</div>'
                             f'<div style="font-size:9px;color:{MUT}">{cnt[d]}</div></td>')
            per = 9
            strip = []
            for i in range(0, len(cells), per):
                chunk = cells[i:i + per] + ['<td style="width:11%;border:0"></td>'] * (per - len(cells[i:i + per]))
                strip.append('<tr>' + ''.join(chunk) + '</tr>')
            A.append('<table cellpadding="0" cellspacing="4" style="border-collapse:separate;'
                     'border-spacing:4px;width:100%">' + ''.join(strip) + '</table>')
            up = sum(1 for v in by_day.values() if v > 0)
            n = len(closed) or 1
            A.append(f'<div style="margin:10px 0 4px;color:{INK};font:13px {F}">'
                     f'<b>{len(by_day)} trading day{"s" if len(by_day) != 1 else ""}</b> &middot; {b(f"{up} up", GRN)} / '
                     f'{b(f"{len(by_day) - up} down", RED)} &middot; day win rate '
                     f'{b(f"{100.0 * up / len(by_day):.1f}%")} &middot; cumulative realised '
                     f'{b(money(cum), pcol(cum))}</div>')
            A.append(f'<div style="margin:2px 0 4px;color:{INK};font:13px {F}">'
                     f'<b>{len(closed)} trade{"s" if len(closed) != 1 else ""} closed</b> &middot; {b(f"{all_w} won", GRN)} / '
                     f'{b(f"{all_l} lost", RED)} &middot; trade win rate '
                     f'{b(f"{100.0 * all_w / n:.1f}%")}</div>')
            A.append(f'<div style="color:{MUT};font:11px {F};margin-bottom:4px">The small number '
                     f'under each figure is trades closed that day. Today is outlined in green.</div>')

        # ---- trades ----
        A.append(h2('Trades'))
        if today_trades:
            body = []
            for r in today_trades:
                v = num(r.get('pnl_usd'))
                done = bool(r.get('pnl_usd'))
                rr = f"{num(r['pnl_r']):+.2f}" if r.get('pnl_r') else '&ndash;'
                body.append(
                    f'<tr><td style="{TD}">{esc(r.get("instrument"))}</td>'
                    f'<td style="{TD}">{esc(r.get("direction"))}</td>'
                    f'<td style="{TDN}">{esc(r.get("time_et"))}</td>'
                    f'<td style="{TD}">{esc(r.get("grade")) or "&ndash;"}</td>'
                    f'<td style="{TDN}">{esc(r.get("actual_fill") or r.get("planned_entry"))}</td>'
                    f'<td style="{TDN}">{esc(r.get("stop_loss")) or "&ndash;"}</td>'
                    f'<td style="{TDN}">{esc(r.get("exit_time_et")) or "open"}</td>'
                    f'<td style="{TDN}">{esc(r.get("exit_price")) or "&ndash;"}</td>'
                    f'<td style="{TD}">{esc(r.get("exit_reason") or r.get("rule_tag")) or "&ndash;"}</td>'
                    f'<td style="{TDR};color:{pcol(v)}">{money(v) if done else "&ndash;"}</td>'
                    f'<td style="{TDR}">{rr}</td>'
                    f'<td style="{TDR}">{esc(r.get("mfe_r")) or "&ndash;"}</td></tr>')
            A.append(table(('Trade', 'Side', 'Entry', 'Grade', 'Fill', 'Stop', 'Exit', 'Exit px',
                            'Exit reason', 'P&amp;L', 'R', 'MFE R'), body, right=(9, 10, 11)))
            types = {}
            for r in today_closed:
                k = r.get('exit_reason') or 'unknown'
                types[k] = types.get(k, 0) + 1
            if types:
                A.append(p('Exit types: ' + b(', '.join(f"{esc(k)} &times;{v}"
                                                         for k, v in sorted(types.items())))))
            if len(today_closed) > 1:
                best = max(today_closed, key=lambda r: num(r['pnl_usd']))
                worst = min(today_closed, key=lambda r: num(r['pnl_usd']))
                A.append(p(f"Best trade {b(esc(best['instrument']) + ' ' + esc(best['direction']))} "
                           f"at {b(money(num(best['pnl_usd'])), pcol(num(best['pnl_usd'])))}; worst "
                           f"{b(esc(worst['instrument']) + ' ' + esc(worst['direction']))} at "
                           f"{b(money(num(worst['pnl_usd'])), pcol(num(worst['pnl_usd'])))}."))
            outside = [r for r in today_closed if 'outside the bot' in (r.get('exit_reason') or '')]
            if outside:
                A.append(card('Closed outside the bot',
                              f"{len(outside)} trade{'s' if len(outside) != 1 else ''} left the account without a bot order "
                              f"({', '.join(esc(r['instrument']) + ' ' + esc(r.get('exit_time_et')) for r in outside)}). "
                              "The account is shared, so this is reported, not attributed. The P&amp;L "
                              "shown is the bot's estimate at the time it noticed the position had gone.",
                              AMB))
        else:
            A.append(p('No trades today.'))

        if self.active:
            items = ''.join(f"<li>{esc(st.get('instrument'))} {esc(st.get('direction') or st.get('side'))} "
                            f"&middot; trade {esc(tid)} &middot; risk ${float(st.get('risk_usd') or 0):,.2f}</li>"
                            for tid, st in self.active.items())
            A.append(card('Still open at report time', f'<ul style="margin:0;padding-left:18px">{items}</ul>', AMB))

        if today_other:
            body = [f'<tr><td style="{TDN}">{esc(r.get("time_et"))}</td><td style="{TD}">{esc(r.get("row_type"))}</td>'
                    f'<td style="{TD}">{esc(r.get("instrument"))}</td><td style="{TD}">{esc(r.get("direction"))}</td>'
                    f'<td style="{TD}">{esc(r.get("rule_tag") or r.get("notes"))}</td></tr>' for r in today_other]
            A.append(h2('Other log rows'))
            A.append(table(('Time ET', 'Row', 'Instrument', 'Side', 'Rule / note'), body))

        # ---- rules ----
        if grades:
            A.append(h2('R-59 grade expectancy (all days)'))
            A.append(table(('Grade', 'Trades', 'Mean R'),
                           [f'<tr><td style="{TD}">{esc(g)}</td><td style="{TDN}">{len(v)}</td>'
                            f'<td style="{TDR};color:{pcol(sum(v))}">{sum(v) / len(v):+.2f}R</td></tr>'
                            for g, v in sorted(grades.items())], right=(2,)))
        A.append(h2('Rule calls today'))
        if rules:
            A.append(p('Signals skipped, by rule: ' + b(', '.join(f"{esc(k)} &times;{v}"
                                                                    for k, v in sorted(rules.items())))))
        else:
            A.append(p('No signals were skipped by a rule.'))
        if self.unavailable:
            A.append(card('Not tradeable on this account, skipped', esc(', '.join(self.unavailable)), AMB))

        A.append(f'<div style="font:12px {F};color:{MUT};margin:26px 0 0;padding-top:12px;'
                 f'border-top:1px solid {LINE}">Generated by {esc(REPORT_TITLE)} ({esc(BOT_TAG)}) at '
                 f'{now:%H:%M} from {esc(os.path.basename(self.log.path))} and the other daily trade logs. '
                 f'AI Key {esc(self.s.ai_key)}.</div>')
        A.append('</div></body></html>')
        html = ''.join(A)
        assert '<style' not in html, 'R-64: inline styles only'
        assert html.count('<table') == html.count('</table>'), 'unbalanced tables'
        assert html.count('<div') == html.count('</div>'), 'unbalanced divs'
        report_dir = self.s.report_dir or os.path.join(HERE, 'WTA-IBKR_reports')
        os.makedirs(report_dir, exist_ok=True)
        path = os.path.join(report_dir, f"{FILE_TAG}_report_{self.now():%y%m%d}.html")
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            fh.write(html)
        os.replace(tmp, path)
        logger.info(f"📊 IBKR daily report: {path} | today ${pnl:,.2f} | cumulative ${cum:,.2f}")
        if self.s.email_enabled:
            self.email_report(html, f"{REPORT_TITLE} {PLATFORM.upper()} {today}: ${pnl:,.2f} "
                                    f"({len(wins)}/{len(today_closed)} wins)")
        return path

    def email_report(self, html, subject):
        """The IBKR bot's OWN report email — a separate project from the WTA-TV
        report: its own sender, password and recipients from [Email] in
        WTA-Bot-IBKR.cfg, and only this bot's daily trade log attached."""
        s = self.s
        if not (s.email_from and s.email_password and s.email_to):
            logger.error("❌ IBKR report email FAILED: [Email] SendEmailFrom / password / "
                         "ReceiveEmailTo not all set")
            return False
        try:
            msg = MIMEMultipart()
            msg['From'] = s.email_from
            msg['To'] = ', '.join(s.email_to)
            msg['Subject'] = subject
            msg.attach(MIMEText(html, 'html'))
            if os.path.exists(self.log.path):
                part = MIMEBase('application', 'octet-stream')
                with open(self.log.path, 'rb') as fh:
                    part.set_payload(fh.read())
                encoders.encode_base64(part)
                part.add_header('Content-Disposition', f'attachment; filename="{os.path.basename(self.log.path)}"')
                msg.attach(part)
            with smtplib.SMTP(s.smtp_server, s.smtp_port) as srv:
                srv.starttls()
                srv.login(s.email_from, s.email_password)
                srv.send_message(msg, to_addrs=s.email_to)
            logger.info(f"📧 IBKR report emailed to {s.email_to}")
            return True
        except Exception as e:
            logger.error(f"❌ IBKR report email FAILED: {e}")
            return False

    # ---------------- loop ----------------
    def _next_entry_open(self, et):
        """ET datetime of the next session open (R-58), today's if still ahead."""
        h, m = self.s.entry_start
        for days in range(8):
            d = (et + timedelta(days=days)).replace(hour=h, minute=m, second=0, microsecond=0)
            if d > et and d.weekday() in self.s.trading_days:
                return d
        return None

    def heartbeat(self, session):
        """One status line every HeartbeatMinutes, so a quiet bot is visibly alive."""
        if not self.s.heartbeat_minutes:
            return
        now = self.now()
        if now < getattr(self, '_next_heartbeat', datetime.min):
            return
        self._next_heartbeat = now + timedelta(minutes=self.s.heartbeat_minutes)
        et = session['et']
        hm = lambda t: f"{t[0]:02d}:{t[1]:02d}"                          # noqa: E731

        def until(target):
            mins = int((target - et).total_seconds() // 60)
            return f"{mins // 60}h{mins % 60:02d}m"

        if session.get('anytime'):
            state = (f"TRADING ANY TIME (session hours off) — scanning {len(self.s.symbols)} symbols "
                     f"while IBKR reports the market open; no forced flatten")
        elif session['entries_open']:
            cutoff = et.replace(hour=self.s.no_new_entries_after[0], minute=self.s.no_new_entries_after[1],
                                second=0, microsecond=0)
            state = f"TRADING — scanning {len(self.s.symbols)} symbols; entries close {hm(self.s.no_new_entries_after)} ET in {until(cutoff)}"
        elif session['r62_window']:
            state = f"no new entries (R-62); flatten {hm(self.s.flatten_at)} ET in {session['minutes_to_flatten']}m"
        else:
            nxt = self._next_entry_open(et)
            state = ("idle — session closed" +
                     (f"; entries open {nxt:%a} {hm(self.s.entry_start)} ET in {until(nxt)}" if nxt else ''))
        cadence = (f"{self.s.granularity} bars, checked every {self.s.evaluate_every}s"
                   if self.s.evaluate_every else f"{self.s.granularity} bars, checked at each close")
        conn = 'connected' if self.client.is_connected() else 'NOT CONNECTED — retrying'
        logger.info(f"💓 alive {et:%a %H:%M} ET | IBKR {conn} | {state} | {cadence} | open trades "
                    f"{len(self.active)}{' | DRY RUN' if self.s.dry_run else ''}")

    def ensure_connected(self):
        """Reconnect to Gateway / TWS every ReconnectSeconds while the link is down,
        even when idle — otherwise an idle bot would only notice at its next scan."""
        if self.client.is_connected():
            return True
        now = time.time()
        if now < getattr(self, '_next_reconnect', 0.0):
            return False
        self._next_reconnect = now + self.s.reconnect_seconds
        try:
            self.client.connect()
            logger.info("🔌 IBKR reconnected")
            return True
        except IbkrError as e:
            logger.error(f"❌ {e} — retrying in {self.s.reconnect_seconds:g}s")
            return False

    def cycle(self):
        session = self.session_state()
        connected = self.ensure_connected()
        self.heartbeat(session)
        if not connected:
            return                              # nothing can be read or sent until IBKR is back
        today = self.now().strftime('%Y-%m-%d')
        if self.daily_risk.get('date') != today:
            self.daily_risk = {'date': today, 'total_risk': 0.0, 'trades': []}
            self.events = []
        if session['flatten_due']:
            if self.flattened_on != today:
                self.flatten_all()
                self.monitor()
                self.daily_report()
                self.flattened_on = today
            else:
                self.monitor()                  # carried (forex) trades still get trail / exit handling
            return
        if session['report_due'] and self.flattened_on != today:
            self.daily_report()                 # any-time mode: report, keep trading, no flatten
            self.flattened_on = today
        self.monitor()
        if session['trading_day']:
            self.scan_all()

    def status(self):
        s = self.session_state()
        print(f"{s['et']:%a %Y-%m-%d %H:%M} ET | entries {'OPEN' if s['entries_open'] else 'closed'} "
              f"| flatten due {s['flatten_due']} | dry run {self.s.dry_run}")
        for tid, st in self.active.items():
            print(f"  {tid} {st['instrument']} {st['direction']} {st['units']:g} @ {st['entry']} "
                  f"SL {st['stop_loss']} trail armed={st.get('trailing_armed')} grade {st.get('grade', '?')}")
        if not self.active:
            print("  no tracked trades")
        for name, lock in self.lockouts.items():
            if self.now() < datetime.fromisoformat(lock):
                print(f"  R-27 lockout {name} until {lock}")


def main():
    ap = argparse.ArgumentParser(description='WTA-Bot on Interactive Brokers via IB Gateway (paper or live)')
    ap.add_argument('--config', default=CONFIG_FILE)
    plat = ap.add_mutually_exclusive_group()
    plat.add_argument('--paper', action='store_const', const='paper', dest='platform',
                      help='paper account (Gateway 4002) for this run')
    plat.add_argument('--live', action='store_const', const='live', dest='platform',
                      help='LIVE account (Gateway 4001) for this run — orders only if AllowLiveOrders = true')
    ap.add_argument('--once', action='store_true', help='one monitor + scan pass, then exit')
    ap.add_argument('--status', action='store_true', help='print state and exit')
    ap.add_argument('--dry-run', action='store_true', help='force DryRun for this run')
    ap.add_argument('--granularity', help=f"override [Signals] Granularity "
                                          f"({', '.join(GRANULARITY_SECONDS)}); default M5")
    ap.add_argument('--anytime', action='store_true',
                    help='trade outside the session hours for this run: enter whenever the market '
                         'is open, no forced 16:15 flatten')
    args = ap.parse_args()

    try:
        client = IbkrClient.from_config(args.config, platform=args.platform, state_dir=HERE)
    except (ValueError, FileNotFoundError) as e:
        print(f"❌ {e}")
        return 2
    configure_paths(client.platform)
    setup_logging()
    if args.granularity:
        client.config.set('Signals', 'Granularity', args.granularity.upper())
    try:
        settings = Settings(client.config)
    except ValueError as e:
        logger.error(f"❌ {e}")
        return 2
    if args.dry_run:
        settings.dry_run = True
    if args.anytime:
        settings.restrict_hours = False
    client.names = sorted({settings.instrument_map[s] for s in settings.symbols if s in settings.instrument_map})

    logger.info("=" * 78)
    logger.info(f"WTA-BOT IBKR — {client.platform.upper()} — Gateway {client.host}:{client.port} "
                f"clientId {client.client_id} — {settings.symbols} on {settings.granularity}"
                f"{f' (re-checked every {settings.evaluate_every}s)' if settings.evaluate_every else ''}"
                f" | sizing {settings.sizing_mode} | trail arm +{settings.trail_arm_r:g}R, distance "
                f"{settings.trail_r:g}R | AI Key {settings.ai_key}")
    logger.info("=" * 78)
    if not settings.restrict_hours:
        logger.warning("🕒 ANY-TIME MODE — session hours OFF (R-58/R-61/R-62 not applied): entries "
                       "whenever IBKR's trading hours say open, no forced flatten. Open trades keep "
                       "their IBKR stop, TP2 and trail.")

    # Gateway restarts daily: a daemon waits for it; --once / --status fail fast
    while True:
        try:
            client.connect()
            break
        except IbkrError as e:
            logger.error(f"❌ {e}")
            if args.once or args.status or e.error_code in ('PLATFORM_MISMATCH', 'ACCOUNT'):
                return 1
            logger.info(f"   ⏳ retrying the Gateway in {settings.reconnect_seconds:g}s")
            time.sleep(settings.reconnect_seconds)
        except ImportError as e:
            logger.error(f"❌ {e}")
            return 2

    bot = WtaIbkrBot(client, settings)
    try:
        if not bot.preflight():
            return 1
    except IbkrError as e:
        logger.error(f"❌ Preflight failed: {e}")
        return 1

    if args.status:
        bot.status()
        client.disconnect()
        return 0
    # --status only reads; anything that can place orders needs the account to itself
    lock = refuse_if_running(f"{client.platform}-{client.account_id}")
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
                if not client.is_connected():
                    time.sleep(settings.reconnect_seconds)
            except Exception as e:
                logger.error(f"❌ Cycle error (continuing): {e}\n{traceback.format_exc()}")
            time.sleep(min(settings.poll_seconds, settings.granularity_seconds))
    finally:
        client.disconnect()
        lock.release()


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        logger.info("🛑 Stopped by user — open trades keep their IBKR-side stops / TP / trail")
        sys.exit(0)
