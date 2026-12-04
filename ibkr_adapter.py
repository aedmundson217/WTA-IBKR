#!/usr/bin/env python3
"""
IBKR ADAPTER — the broker transport for WTA-Bot-IBKR.py

The ONLY file in WTA-IBKR that talks to Interactive Brokers. It uses IBKR's own,
supported TWS API (`ibapi` — EClient / EWrapper), version 10.x, loaded from the
official install at C:\\TWS API\\source\\pythonclient ([IBKR] ApiPath). The old
9.81 copy from PyPI in the shared venv, and ib_insync, are NOT used.

It connects to IB GATEWAY (or TWS) on localhost:
    Live  4001  (TWS 7496)          Paper 4002  (TWS 7497)

It gives the bot the SAME surface as WTA-Oanda\\oanda_adapter.OandaClient, so the
WTA bot logic ports unchanged: open_trades / get_trade / market_order /
activate_trailing / close_trade / pricing / candles / sizing + precision helpers.

IBKR has no OANDA-style "trade" object — it nets positions per contract — so the
adapter keeps its own trade book (ibkr_trades_<account>.json):
  * entry  = a market order;  on fill, a protective STOP + TAKE-PROFIT are placed
             in one OCA group (ocaType 1 = cancel the rest, with overfill block)
  * trail  = an IBKR server-side TRAIL order added to that same OCA group; the
             hard stop is cancelled only AFTER the trail is confirmed working
  * close  = a market order in the same OCA group, then every leftover order of
             the trade is cancelled (no orphan stop can outlive the position)
  * every order carries orderRef "<tag>:<trade id>:<ROLE>" so fills, and the
             exit reason, are recovered from IBKR's executions after a restart
  * the book is reconciled against IBKR positions: a position the book does not
             explain (someone else's trade on a shared account) is reported as a
             FOREIGN trade, which the bot never manages and never trades against

Instruments
  Futures  MNQ, MES — front month on CME, rolled RollDaysBeforeExpiry before expiry.
           "pip" = 1 index point; tick = the contract's minTick (0.25).
  Forex    EUR_USD style names, traded as IBKR CFDs (secType CFD on SMART) by
           default — [IBKR] ForexSecType = CASH trades IDEALPRO spot instead.

Safety
  * The account type is checked at connect: a paper platform must land on a paper
    account (DU…/DF…), a live platform on a live one — otherwise refuse to run.
  * Every order-writing call on a LIVE account raises LiveOrdersBlocked unless the
    cfg has AllowLiveOrders = true (a manual, deliberate flip).
  * If the protective stop is rejected after an entry fills, the position is
    closed at once — the bot never holds an unprotected position.

Timezone rule (CLAUDE.md): every timestamp leaving this module is timezone-NAIVE
LOCAL time. IBKR epoch / exchange-zone times are converted with
.astimezone().replace(tzinfo=None).
"""

import configparser
import json
import logging
import math
import os
import re
import sys
import threading
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from math import isnan, nan
from types import SimpleNamespace
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)
# The TWS API logs every request / raw message at INFO — keep only its warnings
logging.getLogger('ibapi').setLevel(logging.WARNING)

DEFAULT_API_PATH = r'C:\TWS API\source\pythonclient'

# Candle granularity (OANDA-style names, so cfgs read the same) -> IBKR barSizeSetting.
# IBKR has no 4-minute, 6-hour or 12-hour bars.
IBKR_BAR_SIZES = {
    'S5': '5 secs', 'S10': '10 secs', 'S15': '15 secs', 'S30': '30 secs',
    'M1': '1 min', 'M2': '2 mins', 'M3': '3 mins', 'M5': '5 mins', 'M10': '10 mins',
    'M15': '15 mins', 'M30': '30 mins',
    'H1': '1 hour', 'H2': '2 hours', 'H3': '3 hours', 'H4': '4 hours', 'H8': '8 hours',
    'D': '1 day', 'W': '1 week', 'M': '1 month',
}
IBKR_GRANULARITY_SECONDS = {
    'S5': 5, 'S10': 10, 'S15': 15, 'S30': 30,
    'M1': 60, 'M2': 120, 'M3': 180, 'M5': 300, 'M10': 600, 'M15': 900, 'M30': 1800,
    'H1': 3600, 'H2': 7200, 'H3': 10800, 'H4': 14400, 'H8': 28800,
    'D': 86400, 'W': 604800, 'M': 2678400,
}

# IBKR messages that are status, not failure
_INFO_CODES = {2100, 2103, 2104, 2105, 2106, 2107, 2108, 2119, 2150, 2157, 2158, 2169,
               10167, 2109, 399, 10349}
_WORKING = {'PendingSubmit', 'ApiPending', 'PreSubmitted', 'Submitted', 'PendingCancel'}
_DONE = {'Filled', 'Cancelled', 'ApiCancelled', 'Inactive'}
_UNSET_BIG = 1e300                     # IBKR's UNSET_DOUBLE is 1.79e308
# History watchdog (12-03): on 12-02 Gateway 4002 stayed "connected" but answered no bar request
# from 06:00 to 12:09 ET, and the bot retried the dead link for 6 hours. After this many history
# timeouts in a row the link is dropped so the next request reconnects; at most one reset per GAP s.
HISTORY_WATCHDOG_FAILS = 5
HISTORY_WATCHDOG_GAP = 300.0


# ===================================================================
# Errors
# ===================================================================
class IbkrError(Exception):
    """A failed request or a rejected/cancelled order. `error_code` is IBKR's
    numeric code as a string (e.g. '201'), or an adapter code (NOT_CONNECTED...)."""

    def __init__(self, message, error_code='', body=None):
        super().__init__(message)
        self.error_code = str(error_code or '')
        self.body = body or {}


class LiveOrdersBlocked(IbkrError):
    pass


# ===================================================================
# Helpers
# ===================================================================
def _env(name):
    """Environment variable, falling back on Windows to the user environment in
    the registry — `setx` only reaches processes started after it ran."""
    value = os.environ.get(name, '')
    if value or sys.platform != 'win32':
        return value
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, 'Environment') as key:
            return str(winreg.QueryValueEx(key, name)[0])
    except OSError:
        return ''


def _f(value, default=nan):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return default if abs(v) > _UNSET_BIG else v


def _local_naive(dt):
    return dt.astimezone().replace(tzinfo=None)


def _zone(tz_id):
    try:
        return ZoneInfo(tz_id) if tz_id else None
    except Exception:
        return None


def parse_ibkr_time(value):
    """IBKR time strings -> naive LOCAL datetime.
    '1730995200' (epoch, formatDate=2) · '20261108 10:15:30 US/Eastern' ·
    '20261108-15:15:30' (UTC) · '20261108' (a daily bar) · ISO strings."""
    if value in (None, ''):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is None else _local_naive(value)
    s = str(value).strip()
    if s.isdigit() and len(s) > 8:
        return _local_naive(datetime.fromtimestamp(int(s), tz=timezone.utc))
    if s.isdigit() and len(s) == 8:
        return datetime.strptime(s, '%Y%m%d')
    m = re.match(r'^(\d{8})([ -])(\d{2}:\d{2}:\d{2})(?:\s+(\S+))?', s)
    if m:
        dt = datetime.strptime(f"{m.group(1)} {m.group(3)}", '%Y%m%d %H:%M:%S')
        tz = _zone(m.group(4)) if m.group(4) else (timezone.utc if m.group(2) == '-' else None)
        return _local_naive(dt.replace(tzinfo=tz)) if tz else dt
    try:
        return parse_ibkr_time(datetime.fromisoformat(s))
    except ValueError:
        return None


def parse_sessions(hours, tz_id):
    """ContractDetails.tradingHours -> [(start, end)] aware datetimes.
    '20261109:1700-20261110:1600;20261110:CLOSED' (10.x) and the older
    '20261109:0930-1600,1700-1800' are both accepted."""
    tz = _zone(tz_id) or timezone.utc
    out = []
    for day in (hours or '').split(';'):
        day = day.strip()
        if not day or 'CLOSED' in day:
            continue
        base = day.split(':', 1)[0]
        for rng in day.split(','):
            try:
                a, b = rng.split('-')
                if ':' not in a:
                    a = f"{base}:{a}"
                if ':' not in b:
                    b = f"{a.split(':')[0]}:{b}"
                start = datetime.strptime(a, '%Y%m%d:%H%M').replace(tzinfo=tz)
                end = datetime.strptime(b, '%Y%m%d:%H%M').replace(tzinfo=tz)
                if end <= start:
                    end += timedelta(days=1)
                out.append((start, end))
            except ValueError:
                continue
    return out


def history_duration(granularity, count):
    """IBKR durationStr covering `count` bars, with room for the futures daily
    break and weekends (the result is trimmed to the last `count` bars)."""
    secs = IBKR_GRANULARITY_SECONDS[granularity] * int(count)
    if secs <= 6 * 3600:
        return f"{max(60, int(secs * 1.2))} S"
    days = math.ceil(secs / 86400 * 7 / 5 * 1.15) + 3
    if days <= 365:
        return f"{days} D"
    return f"{math.ceil(days / 365)} Y"


QUARTERLY_MONTHS = (3, 6, 9, 12)                 # CME equity-index cycle: H M U Z
MONTH_CODES = {3: 'H', 6: 'M', 9: 'U', 12: 'Z'}


def third_friday(year, month):
    d = date(year, month, 15)
    return d + timedelta(days=(4 - d.weekday()) % 7)


def contract_expiry(details):
    """Last trade date of a futures ContractDetails (YYYYMMDD; a bare YYYYMM means
    the CME equity-index third Friday)."""
    raw = (details.contract.lastTradeDateOrContractMonth or '').strip()[:8]
    if len(raw) == 8:
        return datetime.strptime(raw, '%Y%m%d').date()
    if len(raw) == 6:
        return third_friday(int(raw[:4]), int(raw[4:]))
    return None


def contract_month(details):
    cm = (getattr(details, 'contractMonth', '') or '').strip()
    if len(cm) >= 6:
        return int(cm[:4]), int(cm[4:6])
    exp = contract_expiry(details)
    return (exp.year, exp.month) if exp else None


def select_quarterly(details, symbol, today, roll_days=8):
    """The quarterly (Mar/Jun/Sep/Dec) futures contract to trade today: the nearest
    one whose roll date (expiry - roll_days) is still ahead. On the roll date the
    bot moves to the next quarter - 8 days = CME's equity-index roll Thursday.
    Returns (details, expiry, roll_date), or None."""
    cands = []
    for d in details:
        c = d.contract
        if c.secType != 'FUT' or (c.symbol or '').upper() != symbol.upper():
            continue
        if c.tradingClass and c.tradingClass.upper() != symbol.upper():
            continue
        ym, exp = contract_month(d), contract_expiry(d)
        if not ym or not exp or ym[1] not in QUARTERLY_MONTHS:
            continue
        roll = exp - timedelta(days=roll_days)
        if today < roll:
            cands.append((exp, roll, d))
    if not cands:
        return None
    exp, roll, d = min(cands, key=lambda x: x[0])
    return d, exp, roll


def load_instrument_map(cfg):
    """[Instruments] section -> {WTA ticker (upper): adapter instrument name}."""
    if not cfg.has_section('Instruments'):
        return {}
    return {k.upper(): v.strip().upper() for k, v in cfg.items('Instruments') if v.strip()}


def _import_ibapi(path):
    """Load IBKR's official TWS API from `path` (ahead of any old PyPI copy)."""
    if path and os.path.isdir(path) and path not in sys.path:
        sys.path.insert(0, path)
    for mod in [m for m in sys.modules if m == 'ibapi' or m.startswith('ibapi.')]:
        if not (getattr(sys.modules[mod], '__file__', '') or '').startswith(path or '\0'):
            del sys.modules[mod]                    # an older ibapi imported earlier
    import ibapi
    from ibapi.client import EClient
    from ibapi.wrapper import EWrapper
    from ibapi.contract import Contract
    from ibapi.order import Order
    from ibapi.execution import ExecutionFilter
    version = getattr(ibapi, 'get_version_string', lambda: '0')()
    if int(str(version).split('.')[0] or 0) < 10:
        raise ImportError(f"ibapi {version} at {os.path.dirname(ibapi.__file__)} is too old — "
                          f"install the official TWS API 10.x and set [IBKR] ApiPath")
    try:
        from ibapi.order_cancel import OrderCancel
    except ImportError:
        OrderCancel = None
    return SimpleNamespace(EClient=EClient, EWrapper=EWrapper, Contract=Contract, Order=Order,
                           ExecutionFilter=ExecutionFilter, OrderCancel=OrderCancel,
                           version=version, path=os.path.dirname(ibapi.__file__))


# ===================================================================
# Value objects (same fields the bot reads from the OANDA adapter)
# ===================================================================
class InstrumentSpec:
    def __init__(self, name, kind, details):
        c = details.contract
        self.name = name
        self.kind = kind                                       # FUT | FX
        self.details = details
        self.contract = c
        self.con_id = int(c.conId)
        self.sec_type = c.secType
        self.local_symbol = c.localSymbol or c.symbol
        self.expiry = c.lastTradeDateOrContractMonth or ''
        self.multiplier = float(c.multiplier or 1) if kind == 'FUT' else 1.0
        self.min_tick = float(details.minTick or 0.0001)
        dec = Decimal(str(self.min_tick)).normalize().as_tuple().exponent
        self.display_precision = max(0, -int(dec))
        self.trade_units_precision = 0
        self.minimum_trade_size = 1.0
        self.maximum_order_units = math.inf
        self.trading_hours = details.tradingHours or ''
        self.liquid_hours = details.liquidHours or ''
        self.tz_id = details.timeZoneId or ''
        self.sessions = parse_sessions(self.trading_hours, self.tz_id)
        if kind == 'FX':
            self.base_currency, self.quote_currency = name.split('_')[0], name.split('_')[-1]
            self.pip_location = -2 if self.quote_currency == 'JPY' else -4
        else:
            self.base_currency = self.quote_currency = c.currency or 'USD'
            self.pip_location = 0                                # 1 "pip" = 1 index point
        self.type = 'FUTURE' if kind == 'FUT' else ('CFD' if self.sec_type == 'CFD' else 'CURRENCY')

    @property
    def pip_size(self):
        return 10 ** self.pip_location

    @property
    def tick_size(self):
        return self.min_tick

    def in_session(self, now=None):
        if not self.sessions:
            return True                         # hours not parseable: the quote decides
        now = now or datetime.now(timezone.utc)
        return any(a <= now < b for a, b in self.sessions)

    def __repr__(self):
        return (f"InstrumentSpec({self.name}, {self.sec_type} {self.local_symbol} conId={self.con_id}, "
                f"tick={self.min_tick}, mult={self.multiplier:g})")


class Price:
    def __init__(self, instrument, bid, ask, tradeable, when=None, delayed=False):
        self.instrument = instrument
        self.bid = bid
        self.ask = ask
        self.tradeable = bool(tradeable)
        self.time = when
        self.delayed = delayed

    @property
    def mid(self):
        if isnan(self.bid) or isnan(self.ask):
            return nan
        return (self.bid + self.ask) / 2

    @property
    def spread(self):
        return self.ask - self.bid

    def __repr__(self):
        return f"Price({self.instrument}, bid={self.bid}, ask={self.ask}, tradeable={self.tradeable})"


class OrderResult:
    """Outcome of a market entry or a close. `filled` False = not executed
    (reason in `cancel_reason`)."""

    def __init__(self):
        self.raw = {}
        self.order_id = ''
        self.filled = False
        self.fill_price = nan
        self.fill_time = None
        self.units = 0.0
        self.trade_id = ''
        self.trades_closed = []
        self.closed_details = {}
        self.cancel_reason = ''

    def __repr__(self):
        if not self.filled:
            return f"OrderResult(NOT FILLED, reason={self.cancel_reason or '?'})"
        return (f"OrderResult(filled {self.units:g} @ {self.fill_price}, trade={self.trade_id or '-'}, "
                f"closed={self.trades_closed})")


# ===================================================================
# The client
# ===================================================================
class IbkrClient:
    def __init__(self, platform='paper', host='127.0.0.1', port=None, client_id=None, account='',
                 allow_live_orders=False, api_path=DEFAULT_API_PATH, state_dir='.',
                 forex_sec_type='CFD', market_data_type=1, roll_days=8, timeout=10,
                 fill_timeout=20, instrument_names=(), futures_exchange='CME'):
        platform = (platform or 'paper').strip().lower()
        if platform not in ('paper', 'live'):
            raise ValueError(f"[IBKR] Platform must be paper or live, got {platform!r}")
        self.platform = platform
        self.environment = platform               # what the bot logs / gates on
        self.host = host
        self.port = int(port or (4001 if platform == 'live' else 4002))
        self.client_id = int(client_id or (41 if platform == 'live' else 42))
        self.account_id = account or ''
        self.allow_live_orders = bool(allow_live_orders)
        self.api_path = api_path or DEFAULT_API_PATH
        self.state_dir = state_dir
        self.forex_sec_type = (forex_sec_type or 'CFD').upper()
        if self.forex_sec_type not in ('CFD', 'CASH'):
            raise ValueError(f"[IBKR] ForexSecType must be CFD or CASH, got {forex_sec_type!r}")
        self.market_data_type = int(market_data_type or 1)
        self.roll_days = int(roll_days)
        self.timeout = float(timeout)
        self.fill_timeout = float(fill_timeout)
        self.futures_exchange = futures_exchange
        self.names = [n.upper() for n in instrument_names]
        self.config = None

        self.api = None
        self.app = None
        self._thread = None
        self._cv = threading.Condition(threading.RLock())
        self._next_order_id = None
        self._next_req = 500_000_000     # far above any order id: IBKR's error() mixes the two
        self._hist_fails = 0             # history watchdog: timeouts in a row
        self._hist_resets = 0            #   links dropped since bars last arrived
        self._hist_reset_at = 0.0        #   time of the last drop
        self._managed = []
        self._req = {}                  # reqId -> {'data': [], 'done': bool, 'error': (code,msg)}
        self._tick_req = {}             # reqId -> conId
        self._tickers = {}              # conId -> {'bid','ask','last','time','delayed','req'}
        self._positions = {}            # conId -> {'pos', 'avg_cost', 'contract'}
        self._orders = {}               # orderId -> {'contract','order','status','filled','avg','error',...}
        self._fills = {}                # execId -> fill dict
        self._what_if = {}              # orderId -> orderState
        self._what_if_ids = set()
        self._ready = set()             # 'positions', 'open_orders'
        self._open_orders_seen = set()
        self._specs = {}
        self._by_con = {}               # conId -> spec, incl. contracts rolled out of (open trades)
        self._specs_day = None
        self._today = date.today
        self._unavailable = {}
        self._fx_specs = {}             # conversion-only CASH contracts
        self._summary = ({}, 0.0)
        self._home_currency = ''
        self.book = {}
        self.book_tag = ''              # '' = ibkr_trades_<account>.json (WTA-Bot-IBKR's book)
        self._warned = set()

    # ---------------- construction from cfg ----------------
    @classmethod
    def from_config(cls, cfg_path, platform=None, state_dir=None, book_tag=''):
        """cfg_path: one cfg, or a list read in order (later files override earlier ones,
        e.g. [WTA-Bot-IBKR.cfg, Supertrend-Bot-IBKR.cfg]). book_tag gives a bot its own
        trade book when several bots share an account."""
        paths = [cfg_path] if isinstance(cfg_path, str) else list(cfg_path)
        missing = [p for p in paths if not os.path.isfile(p)]
        if missing:
            raise FileNotFoundError(f"Config not found: {', '.join(missing)}")
        cfg = configparser.ConfigParser(inline_comment_prefixes=(';', '#'))
        cfg.read(paths, encoding='utf-8')
        cfg_path = paths[-1]
        sec = cfg['IBKR'] if cfg.has_section('IBKR') else {}
        unq = lambda v: (v or '').strip().strip('"\'').strip()       # noqa: E731
        truth = lambda v: str(v).strip().lower() in ('1', 'true', 'yes', 'on')   # noqa: E731
        plat = (platform or unq(sec.get('Platform', 'paper'))).lower()
        pre = 'Live' if plat == 'live' else 'Paper'
        account = unq(_env(f'IBKR_{pre.upper()}_ACCOUNT') or sec.get(f'{pre}AccountId', ''))
        client = cls(
            platform=plat, host=unq(sec.get('Host', '127.0.0.1')),
            port=int(sec.get(f'{pre}Port', 4001 if plat == 'live' else 4002)),
            client_id=int(sec.get(f'{pre}ClientId', 41 if plat == 'live' else 42)),
            account=account, allow_live_orders=truth(sec.get('AllowLiveOrders', 'false')),
            api_path=unq(sec.get('ApiPath', DEFAULT_API_PATH)),
            state_dir=state_dir or os.path.dirname(os.path.abspath(cfg_path)),
            forex_sec_type=unq(sec.get('ForexSecType', 'CFD')),
            market_data_type=int(sec.get('MarketDataType', 1) or 1),
            roll_days=int(sec.get('RollDaysBeforeExpiry', 8) or 8),
            timeout=float(sec.get('RequestTimeoutSeconds', 10) or 10),
            fill_timeout=float(sec.get('FillTimeoutSeconds', 20) or 20),
            futures_exchange=unq(sec.get('FuturesExchange', 'CME')),
            instrument_names=list(load_instrument_map(cfg).values()))
        client.config = cfg
        client.book_tag = book_tag
        return client

    # ===================================================================
    # Connection + wrapper callbacks
    # ===================================================================
    def _make_app(self):
        api, owner = self.api, self

        class _App(api.EWrapper, api.EClient):
            def __init__(self):
                api.EWrapper.__init__(self)
                api.EClient.__init__(self, self)

            def nextValidId(self, orderId):
                # 2026-11-16: after a Gateway restart IBKR re-sent an id the bot had already used
                owner._on(lambda: setattr(owner, '_next_order_id',
                                          max(orderId, owner._next_order_id or 0, owner._oid_floor())))

            def managedAccounts(self, accountsList):
                owner._on(lambda: setattr(owner, '_managed', [a for a in accountsList.split(',') if a]))

            def error(self, reqId, *args):
                # 10.30: (code, msg, json) — newer builds prepend errorTime
                if len(args) >= 3 and isinstance(args[1], int) and isinstance(args[0], int) \
                        and args[0] > 100000:
                    args = args[1:]
                code, msg = (args + (0, ''))[:2]
                owner._on_error(reqId, int(code), str(msg))

            def connectionClosed(self):
                if not getattr(owner, '_closing', False):      # our own disconnect() is not news
                    logger.error("❌ IBKR connection closed")
                owner._on(lambda: None)

            def contractDetails(self, reqId, contractDetails):
                owner._append(reqId, contractDetails)

            def contractDetailsEnd(self, reqId):
                owner._end(reqId)

            def historicalData(self, reqId, bar):
                owner._append(reqId, bar)

            def historicalDataEnd(self, reqId, start, end):
                owner._end(reqId)

            def tickPrice(self, reqId, tickType, price, attrib):
                owner._on_tick(reqId, int(tickType), price)

            def marketDataType(self, reqId, marketDataType):
                pass

            def position(self, account, contract, position, avgCost):
                owner._on_position(account, contract, float(position), avgCost)

            def positionEnd(self):
                owner._on(lambda: owner._ready.add('positions'))

            def openOrder(self, orderId, contract, order, orderState):
                owner._on_open_order(orderId, contract, order, orderState)

            def openOrderEnd(self):
                owner._on(lambda: owner._ready.add('open_orders'))

            def orderStatus(self, orderId, status, filled, remaining, avgFillPrice, permId,
                            parentId, lastFillPrice, clientId, whyHeld, mktCapPrice=0.0):
                owner._on_status(orderId, status, float(filled), float(remaining), avgFillPrice, permId)

            def execDetails(self, reqId, contract, execution):
                owner._on_exec(contract, execution)

            def execDetailsEnd(self, reqId):
                owner._end(reqId)

            def commissionReport(self, commissionReport):
                owner._on_commission(commissionReport)

            def accountSummary(self, reqId, account, tag, value, currency):
                owner._append(reqId, (account, tag, value, currency))

            def accountSummaryEnd(self, reqId):
                owner._end(reqId)

        return _App()

    # --- callback plumbing (reader thread) ---
    def _on(self, fn):
        with self._cv:
            fn()
            self._cv.notify_all()

    def _append(self, req_id, item):
        with self._cv:
            r = self._req.get(req_id)
            if r is not None:
                r['data'].append(item)

    def _end(self, req_id):
        with self._cv:
            r = self._req.get(req_id)
            if r is not None:
                r['done'] = True
            self._cv.notify_all()

    def _on_error(self, req_id, code, msg):
        with self._cv:
            if code in _INFO_CODES or 2100 <= code < 2200:
                if code not in (2104, 2106, 2158, 2107, 2108):
                    logger.info(f"   ℹ️ IBKR [{code}] {msg}")
            elif req_id in self._orders:
                o = self._orders[req_id]
                if code == 202:                          # cancel confirmation
                    o['status'] = o.get('status') if o.get('status') == 'Filled' else 'Cancelled'
                else:
                    o['error'] = (code, msg)
                    logger.error(f"   ❌ IBKR order {req_id} [{code}] {msg}")
            elif req_id in self._req:
                self._req[req_id]['error'] = (code, msg)
                self._req[req_id]['done'] = True
                if code not in (162, 366):
                    logger.error(f"   ❌ IBKR request {req_id} [{code}] {msg}")
            elif req_id in self._tick_req:
                if code in (354, 10168, 10197, 10089, 10090):
                    key = ('mkt', self._tick_req[req_id], code)
                    if key not in self._warned:
                        self._warned.add(key)
                        logger.warning(f"   ⚠️ IBKR market data conId {self._tick_req[req_id]} [{code}] {msg}")
                else:
                    logger.error(f"   ❌ IBKR market data {req_id} [{code}] {msg}")
            elif code in (1100, 1101, 1102, 502, 504, 509, 326):
                logger.error(f"   ❌ IBKR connectivity [{code}] {msg}")
            else:
                logger.warning(f"   ⚠️ IBKR [{code}] (req {req_id}) {msg}")
            self._cv.notify_all()

    def _on_tick(self, req_id, tick_type, price):
        field = {1: 'bid', 2: 'ask', 4: 'last', 66: 'bid', 67: 'ask', 68: 'last'}.get(tick_type)
        if field is None or price is None or price <= 0:
            return
        with self._cv:
            con = self._tick_req.get(req_id)
            t = self._tickers.get(con)
            if t is not None:
                t[field] = float(price)
                t['time'] = datetime.now()
                t['delayed'] = tick_type >= 66
                self._cv.notify_all()

    def _on_position(self, account, contract, pos, avg_cost):
        with self._cv:
            if self.account_id and account != self.account_id:
                return
            self._positions[int(contract.conId)] = {'pos': pos, 'avg_cost': avg_cost, 'contract': contract,
                                                    'time': time.time()}
            self._cv.notify_all()

    def _on_open_order(self, order_id, contract, order, state):
        with self._cv:
            if order_id in self._what_if_ids or getattr(order, 'whatIf', False):
                self._what_if[order_id] = state
            else:
                o = self._orders.setdefault(order_id, {'filled': 0.0, 'avg': nan, 'error': None})
                o.update({'contract': contract, 'order': order, 'ref': order.orderRef or '',
                          'status': state.status or o.get('status', '')})
                self._open_orders_seen.add(order_id)
            self._cv.notify_all()

    def _on_status(self, order_id, status, filled, remaining, avg, perm_id):
        with self._cv:
            o = self._orders.setdefault(order_id, {'filled': 0.0, 'avg': nan, 'error': None})
            o.update({'status': status, 'filled': filled, 'remaining': remaining,
                      'avg': _f(avg) if filled else o.get('avg', nan), 'perm_id': perm_id})
            self._cv.notify_all()

    def _on_exec(self, contract, ex):
        with self._cv:
            if self.account_id and ex.acctNumber and ex.acctNumber != self.account_id:
                return
            f = self._fills.setdefault(ex.execId, {})
            f.update({'exec_id': ex.execId, 'order_id': ex.orderId, 'perm_id': ex.permId,
                      'ref': ex.orderRef or '', 'side': ex.side, 'shares': float(ex.shares),
                      'price': float(ex.price), 'time': parse_ibkr_time(ex.time),
                      'con_id': int(contract.conId), 'currency': contract.currency})
            self._cv.notify_all()

    def _on_commission(self, cr):
        with self._cv:
            f = self._fills.setdefault(cr.execId, {})
            f['commission'] = _f(getattr(cr, 'commission', None), 0.0)
            f['realized'] = _f(getattr(cr, 'realizedPNL', None))
            f['comm_currency'] = getattr(cr, 'currency', '')
            self._cv.notify_all()

    # --- waiting / ids ---
    def _wait(self, pred, timeout):
        end = time.time() + timeout
        with self._cv:
            while not pred():
                left = end - time.time()
                if left <= 0:
                    return False
                self._cv.wait(min(left, 0.25))
            return True

    def _new_req(self):
        with self._cv:
            self._next_req += 1
            rid = self._next_req
            self._req[rid] = {'data': [], 'done': False, 'error': None}
            return rid

    def _request(self, send, timeout=None, what='request'):
        """Send one request (send(reqId)), wait for its End callback. Returns data."""
        self._ensure()
        rid = self._new_req()
        send(rid)
        ok = self._wait(lambda: self._req[rid]['done'], timeout or self.timeout)
        r = self._req.pop(rid)
        history = 'history' in what
        if r['error'] and not r['data']:
            code, msg = r['error']
            raise IbkrError(f"{what}: [{code}] {msg}", error_code=code)
        if not ok:
            if history:
                self._history_stalled(what)
            raise IbkrError(f"{what}: no answer in {timeout or self.timeout:g}s", error_code='TIMEOUT')
        if history:
            self._history_ok()
        return r['data']

    def _history_stalled(self, what):
        """Watchdog: a history request got no answer. After HISTORY_WATCHDOG_FAILS in a row, drop
        the Gateway link (at most once per HISTORY_WATCHDOG_GAP s); the next request reconnects."""
        self._hist_fails += 1
        if self._hist_fails < HISTORY_WATCHDOG_FAILS:
            return
        now = time.time()
        if now - self._hist_reset_at < HISTORY_WATCHDOG_GAP:
            return
        self._hist_reset_at = now
        self._hist_resets += 1
        again = (f" — reset #{self._hist_resets}, bars did NOT come back after the last one"
                 if self._hist_resets > 1 else '')
        logger.warning(f"   🐕 Watchdog: {self._hist_fails} bar requests in a row got no answer (last: "
                       f"{what}). IBKR looks connected but sends no bars — dropping the Gateway link "
                       f"to reconnect{again}")
        self.disconnect()

    def _history_ok(self):
        if self._hist_resets or self._hist_fails >= HISTORY_WATCHDOG_FAILS:
            logger.info(f"   🐕 Watchdog: bars are arriving again (after {self._hist_fails} failed "
                        f"requests, {self._hist_resets} link reset(s))")
        self._hist_fails = 0
        self._hist_resets = 0

    def _oid_floor(self):
        """1 + the highest order id this client has used (orders seen + the trade book), so a
        Gateway that forgot its ids never makes the bot re-use one (trade 261116-76 twice)."""
        ids = [0]
        for k in list(getattr(self, '_orders', {}) or {}):
            try: ids.append(int(k))
            except (TypeError, ValueError): pass
        for t in list((getattr(self, 'book', {}) or {}).values()):
            for v in (t.get('orders') or {}).values():
                try: ids.append(int(v))
                except (TypeError, ValueError): pass
        return max(ids) + 1

    @staticmethod
    def _oca_filled(err):
        return 'oca group is already filled' in str(err or '').lower()

    def _fresh_oca(self, t, why=''):
        """Move a trade to a NEW OCA group: IBKR refuses every new member of a group one of
        whose orders already filled."""
        old = t.get('oca')
        t['oca'] = f"WTA-{t['id']}-{int(time.time() * 1000) % 10**9}"
        self._save_book()
        logger.warning(f"   ♻️ Trade {t['id']}: OCA group {old} is already filled at IBKR{why} — "
                       f"its exits now use the new group {t['oca']}")

    def _order_id(self):
        with self._cv:
            oid = max(self._next_order_id, self._oid_floor())   # never re-use an id (11-16)
            self._next_order_id = oid + 1
            return oid

    # --- connect ---
    def connect(self):
        if self.api is None:
            self.api = _import_ibapi(self.api_path)
            logger.info(f"   🔧 IBKR TWS API {self.api.version} from {self.api.path}")
        self.disconnect()
        self._next_order_id = None
        self._managed = []
        self._ready = set()
        self._positions = {}
        self.app = self._make_app()
        logger.info(f"🔌 Connecting to IBKR Gateway ({self.platform.upper()}) {self.host}:{self.port} "
                    f"clientId={self.client_id} ...")
        try:
            self.app.connect(self.host, self.port, self.client_id)
        except Exception as e:
            raise IbkrError(f"connect {self.host}:{self.port} failed: {e}", error_code='NOT_CONNECTED') from e
        if not self.app.isConnected():
            raise IbkrError(f"IB Gateway is not accepting API connections on {self.host}:{self.port} — "
                            f"is it running and logged in to the {self.platform} account, with "
                            f"'Enable ActiveX and Socket Clients' on?", error_code='NOT_CONNECTED')
        self._thread = threading.Thread(target=self.app.run, name='ibkr-reader', daemon=True)
        self._thread.start()
        if not self._wait(lambda: self._next_order_id is not None and self._managed, self.timeout):
            self.disconnect()
            raise IbkrError("connected, but IBKR sent no order id / account list (clientId in use?)",
                            error_code='HANDSHAKE')
        self._select_account()
        self.app.reqMarketDataType(self.market_data_type)
        self.app.reqPositions()
        self._wait(lambda: 'positions' in self._ready, self.timeout)
        self._open_orders_seen = set()
        self.app.reqOpenOrders()
        self._wait(lambda: 'open_orders' in self._ready, self.timeout)
        with self._cv:                  # orders that finished while we were away are not 'working'
            for oid, o in self._orders.items():
                if o.get('status') in _WORKING and oid not in self._open_orders_seen:
                    o['status'] = 'Inactive'
        self._refresh_executions()
        for con, t in list(self._tickers.items()):            # resubscribe after a reconnect
            t['req'] = None
            self._subscribe(con, t['contract'])
        self._load_book()
        self._reconcile_book()
        logger.info(f"✅ IBKR {self.platform.upper()} connected — account {self.account_id} "
                    f"(server v{self.app.serverVersion()})")
        return True

    def _select_account(self):
        accounts = self._managed
        if self.account_id and self.account_id not in accounts:
            raise IbkrError(f"Account {self.account_id} is not on this Gateway login (it has {accounts})",
                            error_code='ACCOUNT')
        if not self.account_id:
            self.account_id = accounts[0]
            if len(accounts) > 1:
                logger.warning(f"   ⚠️ {len(accounts)} accounts on this login, using {self.account_id} — "
                               f"set [IBKR] {self.platform.title()}AccountId to choose")
        is_paper = self.account_id.upper().startswith(('DU', 'DF'))
        if is_paper != (self.platform == 'paper'):
            acct, plat = self.account_id, self.platform.upper()
            self.disconnect()
            raise IbkrError(f"Platform {plat} but account {acct} is a "
                            f"{'PAPER' if is_paper else 'LIVE'} account — wrong Gateway / port. "
                            f"Refusing to run.", error_code='PLATFORM_MISMATCH')

    def is_connected(self):
        return bool(self.app and self.app.isConnected())

    def _ensure(self):
        if self.is_connected():
            return
        logger.warning("   ⚠️ IBKR not connected — reconnecting")
        self.connect()

    def disconnect(self):
        if self.app is not None:
            self._closing = True
            try:
                self.app.disconnect()
            except Exception:
                pass
            finally:
                self._closing = False
        self.app = None

    def sleep(self, secs):
        time.sleep(secs)                    # callbacks run on the reader thread meanwhile

    def _assert_can_write(self):
        if self.environment == 'live' and not self.allow_live_orders:
            raise LiveOrdersBlocked("Refusing to send an order to a LIVE IBKR account: set "
                                    "AllowLiveOrders = true in [IBKR] to enable (manual decision).",
                                    error_code='LIVE_ORDERS_BLOCKED')

    # ===================================================================
    # Account
    # ===================================================================
    def account_summary(self):
        cached, at = self._summary
        if cached and time.time() - at < 5:
            return cached
        tags = 'NetLiquidation,TotalCashValue,AvailableFunds,BuyingPower,FullInitMarginReq'

        rid_holder = {}

        def send(rid):
            rid_holder['rid'] = rid
            self.app.reqAccountSummary(rid, 'All', tags)
        rows = self._request(send, what='account summary')
        try:
            self.app.cancelAccountSummary(rid_holder['rid'])
        except Exception:
            pass
        vals, cur = {}, ''
        for account, tag, value, currency in rows:
            if account == self.account_id:
                vals[tag] = value
                if tag == 'NetLiquidation':
                    cur = currency
        out = {'id': self.account_id, 'currency': cur or self._home_currency or 'USD',
               'NAV': vals.get('NetLiquidation'), 'balance': vals.get('TotalCashValue'),
               'marginAvailable': vals.get('AvailableFunds'), 'buyingPower': vals.get('BuyingPower'),
               'marginUsed': vals.get('FullInitMarginReq'), 'hedgingEnabled': False}
        self._home_currency = out['currency']
        self._summary = (out, time.time())
        return out

    @property
    def home_currency(self):
        if not self._home_currency:
            self.account_summary()
        return self._home_currency

    # ===================================================================
    # Instruments
    # ===================================================================
    def _contract(self, **kw):
        c = self.api.Contract()
        for k, v in kw.items():
            setattr(c, k, v)
        return c

    def _details(self, contract, what):
        return self._request(lambda rid: self.app.reqContractDetails(rid, contract), what=what)

    def _resolve(self, name):
        if '_' in name:                                        # forex pair
            base, quote = name.split('_')[0], name.split('_')[-1]
            st = self.forex_sec_type
            c = self._contract(symbol=base, currency=quote, secType=st,
                               exchange='SMART' if st == 'CFD' else 'IDEALPRO')
            details = self._details(c, f"{name} {st} contract")
            if not details:
                raise IbkrError(f"no {st} contract for {name}", error_code='200')
            return InstrumentSpec(name, 'FX', details[0])
        c = self._contract(symbol=name, secType='FUT', exchange=self.futures_exchange, currency='USD')
        details = self._details(c, f"{name} futures contracts")
        pick = select_quarterly(details, name, self._today(), self.roll_days)
        if pick is None:
            raise IbkrError(f"no quarterly {name} futures contract before its roll date "
                            f"({len(details)} listed)", error_code='200')
        d, exp, roll = pick
        spec = InstrumentSpec(name, 'FUT', d)
        spec.expiry_date, spec.roll_date = exp, roll
        return spec

    def _spec_for_trade(self, t):
        """The contract a trade was OPENED in. After a quarterly roll this is not the
        current front month, and the trade's stop / trail / close must stay on it."""
        spec = self._by_con.get(t['conId'])
        if spec is not None:
            return spec
        cur = self.instruments().get(t['instrument'])
        if cur is not None and cur.con_id == t['conId']:
            return cur
        fut = '_' not in t['instrument']
        c = self._contract(conId=t['conId'], exchange=self.futures_exchange if fut else '')
        details = self._details(c, f"{t['instrument']} contract {t.get('local_symbol') or t['conId']}")
        if not details:
            raise IbkrError(f"contract {t['conId']} of trade {t['id']} no longer resolvable",
                            error_code='200')
        spec = InstrumentSpec(t['instrument'], 'FUT' if fut else 'FX', details[0])
        self._by_con[spec.con_id] = spec
        return spec

    def instruments(self, refresh=False):
        """{name: InstrumentSpec} for every configured instrument IBKR resolves.
        Futures are re-resolved daily so a long-running bot rolls the front month."""
        today = self._today()
        if refresh or self._specs_day != today:
            specs, bad = {}, {}
            for name in self.names:
                try:
                    specs[name] = self._resolve(name)
                except IbkrError as e:
                    bad[name] = str(e)
            for name, spec in specs.items():
                old = self._specs.get(name)
                if old and old.con_id != spec.con_id:
                    logger.warning(f"   🔄 {name}: front month rolled {old.local_symbol} -> {spec.local_symbol}")
                if spec.kind == 'FUT' and (not old or old.con_id != spec.con_id):
                    logger.info(f"   📄 {name} -> {spec.local_symbol} quarterly "
                                f"{MONTH_CODES.get(spec.expiry_date.month, '?')}{spec.expiry_date:%y} "
                                f"(expires {spec.expiry_date}, rolls to the next quarter on "
                                f"{spec.roll_date}) x{spec.multiplier:g}, tick {spec.min_tick:g}")
            for spec in specs.values():
                self._by_con[spec.con_id] = spec
            self._specs, self._unavailable, self._specs_day = specs, bad, today
            if bad:
                logger.error(f"   ⚠️ IBKR could not resolve: {bad}")
        return self._specs

    def unavailable_reasons(self):
        return dict(self._unavailable)

    def instrument(self, name):
        spec = self.instruments().get(name)
        if spec is None:
            raise IbkrError(f"Instrument {name} is not tradeable on IBKR account {self.account_id}"
                            f"{': ' + self._unavailable[name] if name in self._unavailable else ''}",
                            error_code='INSTRUMENT_NOT_AVAILABLE')
        return spec

    def has_instrument(self, name):
        return name in self.instruments()

    # ===================================================================
    # Market data
    # ===================================================================
    def _subscribe(self, con_id, contract):
        with self._cv:
            t = self._tickers.setdefault(con_id, {'bid': nan, 'ask': nan, 'last': nan, 'time': None,
                                                  'delayed': False, 'req': None, 'contract': contract})
            if t['req'] is not None:
                return False
            rid = self._next_req = self._next_req + 1
            t['req'] = rid
            self._tick_req[rid] = con_id
        self.app.reqMktData(rid, contract, '', False, False, [])
        return True

    def _quote(self, spec, wait=3.0):
        self._ensure()
        new = self._subscribe(spec.con_id, spec.contract)
        t = self._tickers[spec.con_id]
        if new or isnan(t['bid']) or isnan(t['ask']):
            self._wait(lambda: not isnan(t['bid']) and not isnan(t['ask']), wait)
        return t

    def pricing(self, *names):
        out = {}
        for n in [n for n in names if n]:
            spec = self.instruments().get(n)
            if spec is None:
                continue
            t = self._quote(spec)
            tradeable = (not isnan(t['bid']) and not isnan(t['ask']) and t['ask'] >= t['bid']
                         and spec.in_session())
            out[n] = Price(n, t['bid'], t['ask'], tradeable, t['time'], t['delayed'])
            if t['delayed'] and ('delayed', n) not in self._warned:
                self._warned.add(('delayed', n))
                logger.warning(f"   ⚠️ {n}: IBKR is sending DELAYED quotes (no market-data "
                               f"subscription) — gates run on stale prices")
        return out

    def price(self, name):
        p = self.pricing(name).get(name)
        if p is None or isnan(p.bid) or isnan(p.ask):
            raise IbkrError(f"No bid/ask from IBKR for {name}", error_code='NO_PRICE')
        return p

    def is_tradeable(self, name):
        try:
            return self.price(name).tradeable
        except IbkrError:
            return False

    def candles(self, name, granularity='M5', count=576):
        """[{time, open, high, low, close, volume, complete}] oldest first, time naive
        local (bar OPEN time). Futures use TRADES bars (real volume); forex CFD / cash
        use MIDPOINT bars, which carry no volume (volume = NaN, so R-14 is not applied)."""
        spec = self.instrument(name)
        bar = IBKR_BAR_SIZES.get(granularity)
        if bar is None:
            raise IbkrError(f"granularity {granularity} has no IBKR bar size", error_code='BAR_SIZE')
        show = 'TRADES' if spec.kind == 'FUT' else 'MIDPOINT'
        dur = history_duration(granularity, count)
        bars = self._request(lambda rid: self.app.reqHistoricalData(
            rid, spec.contract, '', dur, bar, show, 0, 2, False, []),
            timeout=max(30.0, self.timeout), what=f"{name} {bar} history")
        step = timedelta(seconds=IBKR_GRANULARITY_SECONDS[granularity])
        now = datetime.now()
        out = []
        for b in bars:
            when = parse_ibkr_time(b.date)
            if when is None:
                continue
            vol = _f(b.volume) if show == 'TRADES' else nan
            out.append({'time': when, 'open': float(b.open), 'high': float(b.high), 'low': float(b.low),
                        'close': float(b.close), 'volume': vol if (isnan(vol) or vol >= 0) else nan,
                        'complete': when + step <= now})
        return out[-int(count):]

    # ===================================================================
    # Precision / sizing
    # ===================================================================
    def round_price(self, name, price):
        spec = self.instrument(name)
        v = round(float(price) / spec.min_tick) * spec.min_tick
        return f"{v:.{spec.display_precision}f}"

    def _px(self, name, price):
        return float(self.round_price(name, price))

    def round_units(self, name, units):
        """Whole contracts (futures) / whole units (forex), truncated toward zero."""
        return str(int(math.trunc(round(float(units), 6))))

    def points_to_price_distance(self, name, points, unit='pips'):
        if unit == 'price':
            return float(points)
        if unit != 'pips':
            raise ValueError(f"unit must be pips or price, got {unit!r}")
        return float(points) * self.instrument(name).pip_size

    def _fx_rate(self, currency):
        """Home-currency value of 1 unit of `currency`."""
        home = self.home_currency
        if currency == home:
            return 1.0
        specs = self.instruments()
        pairs = ((f"{currency}_{home}", False), (f"{home}_{currency}", True))
        known = [(p, inv) for p, inv in pairs if p in specs or p in self._fx_specs]   # no extra lookup
        for pair, invert in known + [x for x in pairs if x not in known]:
            spec = specs.get(pair) or self._fx_specs.get(pair)
            if spec is None:
                try:
                    c = self._contract(symbol=pair.split('_')[0], currency=pair.split('_')[1],
                                       secType='CASH', exchange='IDEALPRO')
                    d = self._details(c, f"{pair} conversion rate")
                    if not d:
                        continue
                    spec = self._fx_specs[pair] = InstrumentSpec(pair, 'FX', d[0])
                except IbkrError:
                    continue
            t = self._quote(spec)
            mid = (t['bid'] + t['ask']) / 2 if not (isnan(t['bid']) or isnan(t['ask'])) else t['last']
            if not isnan(mid) and mid > 0:
                return 1.0 / mid if invert else mid
        raise IbkrError(f"Cannot convert {currency} to {home}", error_code='NO_HOME_CONVERSION')

    def quote_home_rate(self, name):
        """Home currency per 1.0 PRICE move per 1 unit — the quote-currency rate,
        times the contract multiplier for futures (MNQ 2, MES 5). The bot only ever
        uses it as units x price distance x this."""
        spec = self.instrument(name)
        return self._fx_rate(spec.quote_currency) * spec.multiplier

    def pip_value_home(self, name, units):
        return abs(float(units)) * self.instrument(name).pip_size * self.quote_home_rate(name)

    def units_for_risk(self, name, entry, stop, risk_home, max_units=None):
        spec = self.instrument(name)
        distance = abs(float(entry) - float(stop))
        if distance <= 0:
            raise ValueError(f"{name}: entry {entry} == stop {stop}, cannot size")
        units = float(risk_home) / (distance * self.quote_home_rate(name))
        units = min(units, float(max_units) if max_units else math.inf)
        units = float(self.round_units(name, units))
        if units < spec.minimum_trade_size:
            logger.warning(f"   ⚠️ {name}: risk sizing gives {units:g} units, below the minimum — not trading")
            return 0.0
        return units

    def margin_required_home(self, name, units, price=None):
        """Initial margin of the order, from an IBKR what-if order (nothing is sent to
        the market). Falls back to a 10%-of-notional estimate if IBKR does not answer."""
        spec = self.instrument(name)
        try:
            self._ensure()
            o = self._base_order('BUY' if float(units) > 0 else 'SELL', abs(float(units)), 'MKT')
            o.whatIf = True
            oid = self._order_id()
            self._what_if_ids.add(oid)
            self.app.placeOrder(oid, spec.contract, o)
            if self._wait(lambda: oid in self._what_if, self.timeout):
                m = _f(str(self._what_if.pop(oid).initMarginChange).replace(',', ''))
                if not isnan(m):
                    return abs(m)
        except IbkrError:
            pass
        px = float(price) if price else self.price(name).mid
        est = abs(float(units)) * px * self.quote_home_rate(name) * 0.10
        logger.warning(f"   ⚠️ {name}: IBKR what-if margin unavailable — estimating ${est:,.2f}")
        return est

    # ===================================================================
    # Trade book
    # ===================================================================
    @property
    def book_path(self):
        safe = re.sub(r'[^A-Za-z0-9_-]', '_', self.account_id or 'unknown')
        tag = re.sub(r'[^A-Za-z0-9_-]', '_', self.book_tag or '')
        return os.path.join(self.state_dir, f"ibkr_trades_{tag + '_' if tag else ''}{safe}.json")

    def _load_book(self):
        try:
            with open(self.book_path, 'r', encoding='utf-8') as fh:
                self.book = json.load(fh)
        except FileNotFoundError:
            self.book = {}
        except Exception as e:
            logger.error(f"❌ Could not read {self.book_path}: {e} — starting an empty trade book")
            self.book = {}

    def _save_book(self):
        tmp = self.book_path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump(self.book, fh, indent=2, default=str)
        os.replace(tmp, self.book_path)

    def _trade_fills(self, t, roles=None):
        prefix = f"{t['tag']}:{t['id']}:"
        return sorted((f for f in self._fills.values()
                       if f.get('ref', '').startswith(prefix) and f.get('con_id') == t['conId']
                       and (roles is None or f['ref'][len(prefix):] in roles)),
                      key=lambda f: f.get('time') or datetime.min)

    def _working(self, oid):
        o = self._orders.get(oid) if oid is not None else None
        return bool(o) and o.get('status') in _WORKING

    def _refresh_executions(self):
        try:
            self._request(lambda rid: self.app.reqExecutions(rid, self.api.ExecutionFilter()),
                          what='executions')
            self._wait(lambda: False, 0.3)                    # let commission reports land
        except IbkrError as e:
            logger.warning(f"   ⚠️ Could not refresh IBKR executions: {e}")

    def _reconcile_book(self):
        """After (re)connect: settle trades left PENDING by a crash, cancel orders of
        trades already closed, re-place a missing hard stop, and flag orphans."""
        changed = False
        for t in self.book.values():
            if t['state'] == 'PENDING':
                fills = self._trade_fills(t, {'ENTRY'})
                if fills:
                    qty = sum(f['shares'] for f in fills)
                    t['units'] = qty if t['units'] > 0 else -qty
                    t['price'] = sum(f['price'] * f['shares'] for f in fills) / qty
                    t['state'] = 'OPEN'
                    logger.warning(f"   ⚠️ Trade {t['id']} {t['instrument']} was PENDING at restart — "
                                   f"its entry filled, now OPEN")
                else:
                    t['state'] = 'ABANDONED'
                    self._cancel_trade_orders(t)
                changed = True
        for t in self.book.values():
            if t['state'] in ('CLOSED', 'ABANDONED', 'CANCELLED', 'REJECTED'):
                if any(self._working(t['orders'].get(r)) for r in ('SL', 'TP', 'TRAIL', 'CLOSE')):
                    logger.warning(f"   ⚠️ Trade {t['id']} is closed but has working orders — cancelling")
                    self._cancel_trade_orders(t)
        if self.ensure_protection(refresh=False):
            changed = True
        known = {f"{t['tag']}:{t['id']}:" for t in self.book.values()}
        for oid in self._open_orders_seen:
            o = self._orders.get(oid, {})
            ref = o.get('ref', '')
            if ref.count(':') == 2 and self._working(oid) and not any(ref.startswith(k) for k in known):
                logger.error(f"   ⚠️ Working IBKR order {oid} ({ref}) belongs to no trade in "
                             f"{os.path.basename(self.book_path)} — left alone; check it in TWS")
        if changed:
            self._save_book()

    def _view(self, t):
        """A book trade in OANDA's trade-dict shape."""
        o = t['orders']
        sl = {'price': str(t['sl_price']), 'state': 'PENDING'} if self._working(o.get('SL')) else None
        tp = {'price': str(t['tp_price']), 'state': 'PENDING'} if self._working(o.get('TP')) else None
        trail = None
        if self._working(o.get('TRAIL')):
            ib_val = _f(getattr(self._orders[o['TRAIL']].get('order'), 'trailStopPrice', None))
            local = t.get('trail_value')
            trail = {'distance': str(t.get('trail_distance')), 'state': 'PENDING',
                     'trailingStopValue': ib_val if not isnan(ib_val) and ib_val > 0 else local}
        view = {'id': t['id'], 'instrument': t['instrument'], 'state': t['state'],
                'currentUnits': str(t.get('current_units', t['units'])), 'initialUnits': str(t['units']),
                'price': str(t['price']), 'openTime': t.get('open_time'),
                'clientExtensions': {'tag': t['tag'], 'comment': t.get('comment', ''), 'id': t['id']}}
        if sl:
            view['stopLossOrder'] = sl
        if tp:
            view['takeProfitOrder'] = tp
        if trail:
            view['trailingStopLossOrder'] = trail
        if t['state'] == 'CLOSED':
            role = t.get('exit_role')
            for r, key in (('SL', 'stopLossOrder'), ('TP', 'takeProfitOrder'), ('TRAIL', 'trailingStopLossOrder')):
                if role == r:
                    view[key] = {'state': 'FILLED'}
            view.update({'realizedPL': '' if t.get('realized_pl') is None else str(t['realized_pl']),
                         'averageClosePrice': '' if t.get('close_price') is None else str(t['close_price']),
                         'closeTime': t.get('close_time'), 'financing': ''})
        return view

    def _track_trail(self, t, spec):
        if not self._working(t['orders'].get('TRAIL')):
            return
        tk = self._tickers.get(spec.con_id) if spec else None
        if not tk:
            return
        long_ = t['units'] > 0
        px = tk['bid'] if long_ else tk['ask']
        if isnan(px):
            return
        ext = t.get('trail_extreme')
        ext = px if ext is None else (max(ext, px) if long_ else min(ext, px))
        t['trail_extreme'] = ext
        d = float(t.get('trail_distance') or 0)
        t['trail_value'] = ext - d if long_ else ext + d

    def open_trades(self, instrument=None):
        """Open trades in OANDA's shape. Bot trades come from the book, checked against
        the IBKR position; any position the book does not explain is a FOREIGN trade
        (clientExtensions tag '') which the bot never manages."""
        self._ensure()
        specs = self.instruments()
        book_open = [t for t in self.book.values() if t['state'] == 'OPEN']
        cons = {s.con_id: n for n, s in specs.items()}
        cons.update({t['conId']: t['instrument'] for t in book_open})
        out, changed = [], False
        for con, name in cons.items():
            if instrument and name != instrument:
                continue
            p = self._positions.get(con, {})
            pos = float(p.get('pos', 0.0))
            claimed, mine_signed = 0.0, 0.0
            for t in [t for t in book_open if t['conId'] == con]:
                sign = 1.0 if t['units'] > 0 else -1.0
                avail = pos * sign - claimed
                if avail <= 0:
                    if time.time() - t.get('opened_epoch', 0) < 15:      # position report lagging the fill
                        out.append(self._view(t))
                        claimed += abs(t['units'])
                        mine_signed += t['units']
                        continue
                    self._finalize(t)
                    changed = True
                    continue
                cur = min(abs(t['units']), avail)
                claimed += cur
                t['current_units'] = sign * cur
                mine_signed += sign * cur
                self._track_trail(t, self._by_con.get(con))
                out.append(self._view(t))
            residual = pos - mine_signed
            if abs(residual) > 1e-9:
                spec = specs.get(name)
                mult = spec.multiplier if spec else 1.0
                out.append({'id': f"ext-{con}", 'instrument': name, 'currentUnits': str(residual),
                            'price': str(_f(p.get('avg_cost'), 0.0) / (mult or 1.0)),
                            'clientExtensions': {'tag': '', 'comment': 'IBKR position not opened by this bot'}})
        if changed:
            self._save_book()
        return out

    def get_trade(self, trade_id):
        t = self.book.get(str(trade_id))
        if t is None:
            raise IbkrError(f"No trade {trade_id} in the IBKR trade book", error_code='NO_SUCH_TRADE')
        if t['state'] == 'OPEN':
            pos = self._positions.get(t['conId'], {}).get('pos', 0.0)
            if pos * t['units'] <= 0:
                self._finalize(t)
                self._save_book()
        return self._view(t)

    def pending_orders(self):
        return []           # trail levels are carried on the open-trade view

    def _finalize(self, t, close_fills=None):
        """Book a trade whose position is gone: exit price / time / reason / realised
        P&L from its own exit fills; cancel whatever is still working."""
        self._refresh_executions()
        self._cancel_trade_orders(t)
        fills = close_fills or self._trade_fills(t, {'SL', 'TP', 'TRAIL', 'CLOSE'})
        spec = self._by_con.get(t['conId']) or self._specs.get(t['instrument'])
        if fills:
            qty = sum(f['shares'] for f in fills)
            px = sum(f['price'] * f['shares'] for f in fills) / qty
            role = fills[-1]['ref'].rsplit(':', 1)[-1]
            entry_fills = self._trade_fills(t, {'ENTRY'})
            realized = [f.get('realized') for f in fills]
            if all(r is not None and not isnan(r) for r in realized):
                pnl = sum(realized)
                cur = fills[-1].get('currency') or (spec.quote_currency if spec else 'USD')
                try:
                    pnl *= self._fx_rate(cur)
                except IbkrError:
                    pass
            else:
                sign = 1.0 if t['units'] > 0 else -1.0
                mult_rate = self.quote_home_rate(t['instrument']) if spec else 1.0
                comm = sum(_f(f.get('commission'), 0.0) for f in fills + entry_fills)
                pnl = sign * (px - t['price']) * qty * mult_rate - comm
            t.update({'close_price': px, 'close_time': fills[-1]['time'].isoformat() if fills[-1].get('time')
                      else datetime.now().isoformat(), 'exit_role': role, 'realized_pl': round(pnl, 2)})
        else:
            t.update({'close_price': None, 'close_time': datetime.now().isoformat(), 'exit_role': None,
                      'realized_pl': None})
            logger.warning(f"   ⚠️ Trade {t['id']} {t['instrument']}: position gone with no exit fill of this "
                           f"bot — closed outside the bot; P&L unknown")
        t['state'] = 'CLOSED'

    # ===================================================================
    # Orders (write)
    # ===================================================================
    def _base_order(self, action, qty, order_type, **kw):
        o = self.api.Order()
        o.action = action
        o.orderType = order_type
        o.totalQuantity = Decimal(str(int(qty)))
        o.account = self.account_id
        o.transmit = True
        for k, v in kw.items():
            setattr(o, k, v)
        return o

    def _place(self, spec, order, oid=None):
        oid = oid or self._order_id()
        with self._cv:
            self._orders[oid] = {'contract': spec.contract, 'order': order, 'status': 'PendingSubmit',
                                 'filled': 0.0, 'avg': nan, 'error': None, 'ref': order.orderRef}
        self.app.placeOrder(oid, spec.contract, order)
        return oid

    def _wait_status(self, oid, statuses, timeout):
        def done():
            o = self._orders.get(oid, {})
            return o.get('status') in statuses or o.get('status') in _DONE or \
                (o.get('error') is not None and o.get('status') in ('PendingSubmit', 'ApiPending'))
        self._wait(done, timeout)
        return self._orders.get(oid, {})

    def _cancel(self, oid):
        if oid is None or not self._working(oid):
            return
        self.app.cancelOrder(oid, self.api.OrderCancel())
        self._wait(lambda: self._orders.get(oid, {}).get('status') in _DONE, 5)

    def _cancel_trade_orders(self, t, roles=('SL', 'TP', 'TRAIL', 'CLOSE', 'ENTRY')):
        for r in roles:
            self._cancel(t['orders'].get(r))

    def _ref(self, t, role):
        return f"{t['tag']}:{t['id']}:{role}"

    def _place_protection(self, t, qty, stop, tp):
        """Hard stop and / or take profit for `qty`, in the trade's OCA group. Waits until
        each is working; raises IbkrError if IBKR refuses one. Either may be None."""
        spec = self._spec_for_trade(t)
        exit_action = 'SELL' if t['units'] > 0 else 'BUY'
        common = dict(tif='GTC', outsideRth=True, ocaGroup=t['oca'], ocaType=1)
        if stop is not None:
            sl = self._base_order(exit_action, qty, 'STP', auxPrice=self._px(t['instrument'], stop),
                                  orderRef=self._ref(t, 'SL'), **common)
            t['orders']['SL'] = self._place(spec, sl)
        if tp is not None:
            lim = self._base_order(exit_action, qty, 'LMT', lmtPrice=self._px(t['instrument'], tp),
                                   orderRef=self._ref(t, 'TP'), **common)
            t['orders']['TP'] = self._place(spec, lim)
        for role, what in (('SL', 'stop'), ('TP', 'take-profit')):
            if role not in t['orders'] or (role == 'SL' and stop is None) or (role == 'TP' and tp is None):
                continue
            st = self._wait_status(t['orders'][role], {'PreSubmitted', 'Submitted', 'Filled'}, self.timeout)
            if st.get('status') not in ('PreSubmitted', 'Submitted', 'Filled'):
                code, msg = st.get('error') or ('', st.get('status') or 'no confirmation')
                raise IbkrError(f"{what} order refused [{code}] {msg}",
                                error_code=code or f"{role}_REJECTED")

    def market_order(self, name, units, stop_loss=None, take_profit=None, trailing_distance=None,
                     price_bound=None, tag='WTA-Bot-IBKR', comment='', require_stop=True):
        """Market entry (units > 0 buys, < 0 sells); on fill a hard stop and take profit
        are placed in one OCA group, and a trailing stop joins it if trailing_distance is
        given. require_stop=False allows an entry with no stop at all (Supertrend's
        signal-only mode: the opposite flip is the exit). Returns OrderResult; raises
        IbkrError on refusal."""
        self._assert_can_write()
        self._ensure()
        spec = self.instrument(name)
        qty = int(float(self.round_units(name, abs(float(units)))))
        if qty <= 0:
            raise ValueError(f"{name}: units {units} round to zero")
        if stop_loss is None and require_stop:
            raise ValueError(f"{name}: an entry needs a stop — refused")
        action = 'BUY' if float(units) > 0 else 'SELL'
        oid = self._order_id()
        tid = f"{datetime.now():%y%m%d}-{oid}"
        while tid in self.book:                     # never overwrite a trade (or share its OCA group)
            tid += 'r'
        t = {'id': tid, 'tag': tag, 'comment': comment[:120], 'instrument': name, 'conId': spec.con_id,
             'local_symbol': spec.local_symbol, 'units': qty if action == 'BUY' else -qty, 'price': nan,
             'state': 'PENDING', 'oca': f"WTA-{tid}-{int(time.time()) % 10**6}", 'orders': {}, 'sl_price': stop_loss,
             'tp_price': take_profit, 'open_time': datetime.now().isoformat(), 'opened_epoch': time.time()}
        self.book[tid] = t
        self._save_book()
        if price_bound is not None:
            entry = self._base_order(action, qty, 'LMT', lmtPrice=self._px(name, price_bound), tif='DAY',
                                     orderRef=self._ref(t, 'ENTRY'), outsideRth=True)
        else:
            entry = self._base_order(action, qty, 'MKT', tif='DAY', orderRef=self._ref(t, 'ENTRY'))
        logger.info(f"   📤 IBKR {action} {qty} {spec.local_symbol} ({spec.sec_type}) {entry.orderType} | "
                    f"SL {self.round_price(name, stop_loss) if stop_loss is not None else '-'} TP "
                    f"{self.round_price(name, take_profit) if take_profit is not None else '-'} TRAIL "
                    f"{trailing_distance if trailing_distance is not None else '-'} | trade {tid}")
        t['orders']['ENTRY'] = self._place(spec, entry, oid)
        st = self._wait_status(oid, {'Filled'}, self.fill_timeout)
        filled = float(st.get('filled') or 0)
        if st.get('status') != 'Filled':
            self._cancel(oid)
            st = self._orders.get(oid, {})
            filled = float(st.get('filled') or 0)
        if filled <= 0:
            code, msg = st.get('error') or ('', f"not filled in {self.fill_timeout:g}s ({st.get('status')})")
            t['state'] = 'REJECTED' if st.get('error') else 'CANCELLED'
            self._save_book()
            raise IbkrError(f"{name} entry not filled: [{code}] {msg}", error_code=code or 'NOT_FILLED')
        t['units'] = filled if action == 'BUY' else -filled
        t['price'] = _f(st.get('avg'))
        if isnan(t['price']):
            ef = self._trade_fills(t, {'ENTRY'})
            t['price'] = ((sum(f['price'] * f['shares'] for f in ef) / sum(f['shares'] for f in ef))
                          if ef else self.price(name).mid)
        t['opened_epoch'] = time.time()
        if filled < qty:
            logger.warning(f"   ⚠️ IBKR partial fill {filled:g} of {qty} — protecting the filled size")
        try:
            self._place_protection(t, filled, stop_loss, take_profit)
            t['state'] = 'OPEN'
            self._save_book()
            if trailing_distance is not None:            # a trail requested on fill joins the OCA group
                self.activate_trailing(tid, trailing_distance, cancel_stop_loss=False)
        except IbkrError as e:
            logger.error(f"   🚨 {e} — closing the {name} position NOW rather than hold it without "
                         f"the protection it was opened with")
            t['state'] = 'OPEN'
            self._save_book()
            self.close_trade(tid)
            raise IbkrError(f"{name}: protective order refused, position closed: {e}",
                            error_code=e.error_code or 'STOP_REJECTED')
        t['state'] = 'OPEN'
        self._save_book()
        self._wait(lambda: self._positions.get(spec.con_id, {}).get('pos', 0.0) * t['units'] > 0, 5)
        r = OrderResult()
        r.order_id, r.trade_id, r.filled = str(oid), tid, True
        r.fill_price, r.units, r.fill_time = t['price'], t['units'], datetime.now()
        logger.info(f"   ✅ IBKR filled {r}")
        return r

    def refresh_open_orders(self, max_age=60.0):
        """Re-read this client's working orders from IBKR (at most every max_age s). Any
        order we think is working that IBKR no longer lists is marked Inactive. This is the
        check that was missing on 2026-11-10, when IBKR cancelled a whole OCA group and
        the bot went on believing the trail was live."""
        now = time.time()
        if now - getattr(self, '_orders_refreshed_at', 0.0) < max_age:
            return False
        self._orders_refreshed_at = now
        with self._cv:
            self._ready.discard('open_orders')
            self._open_orders_seen = set()
        self.app.reqOpenOrders()
        if not self._wait(lambda: 'open_orders' in self._ready, self.timeout):
            return False
        with self._cv:
            for oid, o in self._orders.items():
                if o.get('status') in _WORKING and oid not in self._open_orders_seen \
                        and o.get('status') not in ('PendingSubmit', 'ApiPending'):
                    o['status'] = 'Inactive'
        return True

    def ensure_protection(self, trade_id=None, refresh=True):
        """Every OPEN bot trade still held at IBKR gets back any exit order it should have
        and has lost: its hard stop (sl_price), its take profit (tp_price), and - for a
        trade with no hard stop (Supertrend) - its trail. Re-placed orders rejoin the
        trade's OCA group. Returns True if anything was re-placed."""
        if not self.is_connected() or (self.environment == 'live' and not self.allow_live_orders):
            return False
        if refresh:
            self.refresh_open_orders()
        changed = False
        for t in list(self.book.values()):
            if t['state'] != 'OPEN' or (trade_id is not None and t['id'] != str(trade_id)):
                continue
            pos = self._positions.get(t['conId'], {}).get('pos', 0.0)
            if pos * t['units'] <= 0:
                continue                                    # flat / closing: nothing to protect
            o, qty = t['orders'], abs(float(t.get('current_units', t['units'])))
            if any(self._orders.get(o.get(r), {}).get('status') == 'Filled'
                   for r in ('SL', 'TP', 'TRAIL', 'CLOSE')):
                continue                                    # an exit already filled: it is closing
            stop = t.get('sl_price') if not self._working(o.get('SL')) else None
            tp = t.get('tp_price') if not self._working(o.get('TP')) else None
            if stop is not None or tp is not None:
                what = ' and '.join(x for x, v in (('hard stop %s' % stop, stop),
                                                   ('take profit %s' % tp, tp)) if v is not None)
                logger.error(f"   🛡️ Trade {t['id']} {t['instrument']} lost its exit order(s) at IBKR "
                             f"— re-placing {what}")
                try:
                    try:
                        self._place_protection(t, qty, stop=stop, tp=tp)
                    except IbkrError as e:
                        self._wait(lambda: False, 0.3)          # the 201 reason can trail the status
                        if not (self._oca_filled(e) or any(
                                self._oca_filled((self._orders.get(t['orders'].get(r), {}).get('error')
                                                  or ('', ''))[1]) for r in ('SL', 'TP'))):
                            raise
                        self._fresh_oca(t, ' (re-placing exits)')
                        self._place_protection(t, qty, stop=stop, tp=tp)
                    changed = True
                except IbkrError as e:
                    logger.error(f"   ❌ Could not re-place exits on {t['id']}: {e}")
            if t.get('sl_price') is None and t.get('trail_distance') and not self._working(o.get('TRAIL')):
                logger.error(f"   🛡️ Trade {t['id']} {t['instrument']} has no stop and lost its trail "
                             f"— re-placing the {t['trail_distance']} trail")
                try:
                    self.activate_trailing(t['id'], t['trail_distance'], cancel_stop_loss=False)
                    changed = True
                except IbkrError as e:
                    logger.error(f"   ❌ Could not re-place the trail on {t['id']}: {e}")
        if changed:
            self._save_book()
        return changed

    def activate_trailing(self, trade_id, distance, cancel_stop_loss=False, instrument=None):
        """The trail arm: an IBKR TRAIL order joins the trade's OCA group. The hard stop
        and take profit STAY: the first of the three to fill cancels the others.
        cancel_stop_loss is ignored for a hard stop in the OCA group, because cancelling
        one OCA member makes IBKR cancel the whole group (2026-11-10: trades 261110-33 and
        261110-48 were left with no exit order at all)."""
        self._assert_can_write()
        self._ensure()
        t = self.book[str(trade_id)]
        spec = self._spec_for_trade(t)
        long_ = t['units'] > 0
        qty = abs(float(t.get('current_units', t['units'])))
        dist = max(self._px(t['instrument'], distance), spec.min_tick)
        tk = self._quote(spec)
        ref_px = tk['bid'] if long_ else tk['ask']
        o = self._base_order('SELL' if long_ else 'BUY', qty, 'TRAIL', auxPrice=dist, tif='GTC',
                             outsideRth=True, ocaGroup=t['oca'], ocaType=1, orderRef=self._ref(t, 'TRAIL'))
        if not isnan(ref_px):
            o.trailStopPrice = self._px(t['instrument'], ref_px - dist if long_ else ref_px + dist)
        oid = self._place(spec, o)
        st = self._wait_status(oid, {'PreSubmitted', 'Submitted'}, self.timeout)
        if st.get('status') not in ('PreSubmitted', 'Submitted'):
            code, msg = st.get('error') or ('', st.get('status') or 'no confirmation')
            self._cancel(oid)
            if self._oca_filled(msg):
                self._fresh_oca(t, ' (trail)')          # the next arm attempt joins the new group
            raise IbkrError(f"trailing stop refused [{code}] {msg}", error_code=code or 'TRAIL_REJECTED')
        t['orders']['TRAIL'] = oid
        t['trail_distance'] = dist
        t['trail_extreme'] = ref_px if not isnan(ref_px) else None
        t['trail_value'] = getattr(o, 'trailStopPrice', None)
        kept = self._working(t['orders'].get('SL'))
        if cancel_stop_loss and kept and not getattr(self, '_oca_cancel_warned', False):
            self._oca_cancel_warned = True
            logger.warning("   ⚠️ Not cancelling the hard stop: it shares the OCA group with the "
                           "trail, and IBKR would cancel the whole group. Set "
                           "[Exits] TrailReplacesHardStop = false.")
        self._wait(lambda: False, 0.5)                    # let any OCA cascade report back
        lost = [r for r in ('SL', 'TP') if t['orders'].get(r) is not None
                and not self._working(t['orders'][r])]
        self._save_book()
        logger.info(f"   🔧 IBKR trade {trade_id}: TRAIL {dist} working (order {oid})"
                    f"{', hard stop kept' if kept else ''}")
        if lost:
            self.ensure_protection(trade_id, refresh=False)
        return {'trail_order': oid}

    def close_trade(self, trade_id, units='ALL'):
        """Close a bot trade at market (in its OCA group), then cancel its leftovers.
        Returns OrderResult; filled False = still open (reason in cancel_reason)."""
        self._assert_can_write()
        self._ensure()
        t = self.book.get(str(trade_id))
        r = OrderResult()
        if t is None:
            r.cancel_reason = 'NO_SUCH_TRADE'
            return r
        try:
            spec = self._spec_for_trade(t)
        except IbkrError:
            spec = None
        pos = self._positions.get(t['conId'], {}).get('pos', 0.0)
        if spec is None or pos * t['units'] <= 0:
            if pos * t['units'] <= 0:
                self._finalize(t)
                self._save_book()
                r.filled = True
                r.fill_price = _f(t.get('close_price'))
                r.trades_closed = [t['id']]
                r.closed_details = {t['id']: {'realizedPL': t.get('realized_pl'), 'price': t.get('close_price'),
                                              'financing': ''}}
                return r
            r.cancel_reason = 'contract no longer resolvable'
            return r
        qty = min(abs(float(t.get('current_units', t['units']))), abs(pos))
        for attempt in (1, 2):
            o = self._base_order('SELL' if t['units'] > 0 else 'BUY', qty, 'MKT', tif='DAY',
                                 ocaGroup=t['oca'], ocaType=1, orderRef=self._ref(t, 'CLOSE'))
            oid = self._place(spec, o)
            t['orders']['CLOSE'] = oid
            st = self._wait_status(oid, {'Filled'}, self.fill_timeout)
            if st.get('status') != 'Filled' and float(st.get('filled') or 0) <= 0:
                self._wait(lambda: self._orders.get(oid, {}).get('error') is not None, 1.5)
                st = self._orders.get(oid, {})       # the 201 reason trails the Cancelled status
            if attempt == 1 and st.get('status') != 'Filled' and float(st.get('filled') or 0) <= 0 \
                    and self._oca_filled((st.get('error') or ('', ''))[1]):
                self._fresh_oca(t, ' (close)')          # 2026-11-16: a dead group refuses the close
                continue
            break
        err = ' '.join(str(x) for x in (st.get('error') or ()))
        if st.get('status') != 'Filled' and float(st.get('filled') or 0) <= 0 and                 'insufficient' in err.lower() and 'margin' in err.lower():
            # 2026-11-16 ORBv3 261116-43: under-margined account; IBKR counts the working stop +
            # TP (same side as the close) as new exposure and refuses the close. Cancel the exits,
            # close with a plain market order, and put the stop back if that is refused too.
            logger.warning(f"   ⚠️ Close of {trade_id} refused for margin — cancelling its exits and "
                           f"closing with a plain market order")
            self._cancel_trade_orders(t, roles=('TRAIL', 'TP', 'SL'))
            self._wait(lambda: not any(self._working(t['orders'].get(r)) for r in ('SL', 'TP', 'TRAIL')), 5)
            o = self._base_order('SELL' if t['units'] > 0 else 'BUY', qty, 'MKT', tif='DAY',
                                 orderRef=self._ref(t, 'CLOSE'))
            oid = self._place(spec, o)
            t['orders']['CLOSE'] = oid
            st = self._wait_status(oid, {'Filled'}, self.fill_timeout)
            if st.get('status') != 'Filled' and float(st.get('filled') or 0) <= 0:
                self._cancel(oid)
                self._fresh_oca(t, ' (exits cancelled for the close)')
                self.ensure_protection(trade_id)
                st = self._orders.get(oid, {})
        if st.get('status') != 'Filled':
            self._cancel(oid)
            st = self._orders.get(oid, {})
            if float(st.get('filled') or 0) <= 0:
                code, msg = st.get('error') or ('', f"not filled in {self.fill_timeout:g}s")
                r.cancel_reason = f"[{code}] {msg}"
                logger.error(f"   ❌ IBKR close of {trade_id} not filled: {r.cancel_reason}")
                self._save_book()
                return r
        self._wait(lambda: self._positions.get(t['conId'], {}).get('pos', 0.0) * t['units'] <= 0, 5)
        self._wait(lambda: all(f.get('realized') is not None for f in self._trade_fills(t, {'CLOSE'})), 3)
        if self._positions.get(t['conId'], {}).get('pos', 0.0) * t['units'] > 0:
            r.cancel_reason = 'partially closed — position still open'
            logger.error(f"   ❌ IBKR close of {trade_id}: {r.cancel_reason}")
            self._save_book()
            return r
        self._finalize(t)
        self._save_book()
        r.filled, r.order_id = True, str(oid)
        r.fill_price = _f(t.get('close_price'))
        r.units = -t['units']
        r.trades_closed = [t['id']]
        r.closed_details = {t['id']: {'realizedPL': t.get('realized_pl'), 'price': t.get('close_price'),
                                      'financing': ''}}
        r.raw = {'orderFillTransaction': {'time': t.get('close_time')}}
        logger.info(f"   🔒 IBKR close trade {trade_id}: {r}")
        return r
