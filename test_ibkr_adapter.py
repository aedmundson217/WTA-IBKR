#!/usr/bin/env python3
"""
Offline tests for ibkr_adapter.py + WTA-Bot-IBKR.py — NO Gateway, NO orders.

A FakeApp stands in for the TWS API EClient: it answers placeOrder / cancelOrder /
reqMktData / ... by firing the same wrapper callbacks IBKR would (orderStatus,
execDetails, commissionReport, position), including OCA cancellation. The real
TWS API 10.x classes (Contract, Order, Execution, ContractDetails) are used.

    python test_ibkr_adapter.py
"""
import importlib.util
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ibkr_adapter as ia  # noqa: E402

API = ia._import_ibapi(ia.DEFAULT_API_PATH)
from ibapi.contract import ContractDetails  # noqa: E402
from ibapi.execution import Execution  # noqa: E402


class FakeApp:
    def __init__(self, owner, prices):
        self.o = owner
        self.prices = prices                     # conId -> (bid, ask)
        self.placed = {}                         # oid -> (contract, order)
        self.reject_types = set()
        self.perm = 9000
        self.exec_n = 0

    # connection
    def isConnected(self): return True
    def serverVersion(self): return 187
    def disconnect(self): pass
    def reqMarketDataType(self, t): pass

    # data
    def reqMktData(self, rid, contract, *a):
        bid, ask = self.prices[contract.conId]
        self.o._on_tick(rid, 1, bid)
        self.o._on_tick(rid, 2, ask)

    def reqExecutions(self, rid, f): self.o._end(rid)

    def reqAccountSummary(self, rid, group, tags):
        for tag, val in (('NetLiquidation', '100000'), ('TotalCashValue', '100000'), ('AvailableFunds', '90000')):
            self.o._append(rid, (self.o.account_id, tag, val, 'USD'))
        self.o._end(rid)

    def cancelAccountSummary(self, rid): pass

    # orders
    def _fill(self, oid, price):
        contract, order = self.placed[oid]
        qty = float(order.totalQuantity)
        self.perm += 1
        self.o._on_status(oid, 'Filled', qty, 0.0, price, self.perm)
        self.exec_n += 1
        ex = Execution()
        ex.execId, ex.orderId, ex.permId, ex.orderRef = f"e{self.exec_n}", oid, self.perm, order.orderRef
        ex.side = 'BOT' if order.action == 'BUY' else 'SLD'
        ex.shares, ex.price, ex.acctNumber = qty, price, self.o.account_id
        ex.time = datetime.now(timezone.utc).strftime('%Y%m%d-%H:%M:%S')
        self.o._on_exec(contract, ex)
        prev = self.o._positions.get(contract.conId, {}).get('pos', 0.0)
        new = prev + (qty if order.action == 'BUY' else -qty)
        ref_role = order.orderRef.rsplit(':', 1)[-1]
        realized = 1.7976931348623157e308 if ref_role == 'ENTRY' else 12.34
        self.o._on_commission(SimpleNamespace(execId=ex.execId, commission=0.62, realizedPNL=realized, currency='USD'))
        self.o._on_position(self.o.account_id, contract, new, price * 2)
        if order.ocaGroup:                       # OCA type 1: the rest of the group is cancelled
            self.filled_groups = getattr(self, 'filled_groups', set()) | {order.ocaGroup}
            for other, (_, o2) in self.placed.items():
                if other != oid and o2.ocaGroup == order.ocaGroup and self.o._working(other):
                    self.o._on_status(other, 'Cancelled', 0.0, float(o2.totalQuantity), 0.0, 0)

    def placeOrder(self, oid, contract, order):
        self.placed[oid] = (contract, order)
        if order.whatIf:
            self.o._on_open_order(oid, contract, order, SimpleNamespace(status='', initMarginChange='1234.5'))
            return
        filled_groups = getattr(self, 'filled_groups', set())
        if order.ocaGroup and order.ocaGroup in filled_groups:   # real IBKR 2026-11-16
            self.o._on_error(oid, 201, "Order rejected - reason:OCA group is already filled")
            self.o._on_status(oid, 'Cancelled', 0.0, float(order.totalQuantity), 0.0, 0)
            return
        if getattr(self, 'margin_tight', False) and order.orderRef.endswith(':CLOSE') and any(
                self.o._working(k) and v[1].action == order.action for k, v in self.placed.items() if k != oid):
            self.o._on_error(oid, 201, "Order rejected - reason:The Available Funds in your Commodities "
                                       "segment are insufficient to cover the change in the margin requirements")
            self.o._on_status(oid, 'Cancelled', 0.0, float(order.totalQuantity), 0.0, 0)
            return
        if order.orderType in self.reject_types:
            self.o._on_error(oid, 201, f"Order rejected - {order.orderType} not allowed")
            self.o._on_status(oid, 'Cancelled', 0.0, float(order.totalQuantity), 0.0, 0)
            return
        self.o._on_open_order(oid, contract, order, SimpleNamespace(status='Submitted'))
        self.o._on_status(oid, 'Submitted', 0.0, float(order.totalQuantity), 0.0, 0)
        if order.orderType == 'MKT':
            bid, ask = self.prices[contract.conId]
            self._fill(oid, ask if order.action == 'BUY' else bid)

    def cancelOrder(self, oid, oc):
        if self.o._working(oid):
            _, order = self.placed[oid]
            self.o._on_status(oid, 'Cancelled', 0.0, float(order.totalQuantity), 0.0, 0)
            if order.ocaGroup:                   # real IBKR (2026-11-10): cancelling one OCA
                for other, (_, o2) in self.placed.items():      # member cancels the group
                    if other != oid and o2.ocaGroup == order.ocaGroup and self.o._working(other):
                        self.o._on_status(other, 'Cancelled', 0.0, float(o2.totalQuantity), 0.0, 0)

    def drop_silently(self, *oids):
        """IBKR cancels orders and the client never hears (what the bot saw on 11-10)."""
        self.dropped = getattr(self, 'dropped', set()) | set(oids)

    def reqOpenOrders(self):
        dropped = getattr(self, 'dropped', set())
        for oid, (contract, order) in self.placed.items():
            if order.whatIf or oid in dropped or not self.o._working(oid):
                continue
            self.o._on_open_order(oid, contract, order,
                                  SimpleNamespace(status=self.o._orders[oid]['status']))
        self.o._on(lambda: self.o._ready.add('open_orders'))


def details(con_id, sec_type, symbol, currency, tick, mult='', expiry='20261218', local='', tclass=None):
    d = ContractDetails()
    c = d.contract
    c.conId, c.secType, c.symbol, c.currency, c.multiplier = con_id, sec_type, symbol, currency, mult
    c.localSymbol = local or (f"{symbol}Z6" if sec_type == 'FUT' else f"{symbol}.{currency}")
    c.lastTradeDateOrContractMonth = expiry if sec_type == 'FUT' else ''
    c.tradingClass = symbol if tclass is None else tclass
    d.contractMonth = expiry[:6] if sec_type == 'FUT' else ''
    d.minTick, d.tradingHours, d.timeZoneId = tick, '', ''
    return d


class Quarterly(unittest.TestCase):
    LISTED = [details(11, 'FUT', 'MNQ', 'USD', 0.25, '2', '20270319', 'MNQH7'),
              details(10, 'FUT', 'MNQ', 'USD', 0.25, '2', '20261218', 'MNQZ6'),
              details(12, 'FUT', 'MNQ', 'USD', 0.25, '2', '20270618', 'MNQM7'),
              details(13, 'FUT', 'MNQ', 'USD', 0.25, '2', '20261120', 'MNQX6'),      # non-quarterly month
              details(14, 'FUT', 'MNQ', 'USD', 0.25, '2', '20261204', 'XX', 'MNQW')]  # other trading class

    def pick(self, today):
        return ia.select_quarterly(self.LISTED, 'MNQ', today, 8)

    def test_nearest_quarter_today(self):
        d, exp, roll = self.pick(date(2026, 11, 8))
        self.assertEqual(d.contract.localSymbol, 'MNQZ6')
        self.assertEqual((exp, roll), (date(2026, 12, 18), date(2026, 12, 10)))

    def test_rolls_on_roll_thursday(self):
        self.assertEqual(self.pick(date(2026, 12, 9))[0].contract.localSymbol, 'MNQZ6')
        self.assertEqual(self.pick(date(2026, 12, 10))[0].contract.localSymbol, 'MNQH7')
        self.assertEqual(date(2026, 12, 10).weekday(), 3)                 # a Thursday
        self.assertEqual(self.pick(date(2027, 3, 11))[0].contract.localSymbol, 'MNQM7')

    def test_month_only_expiry_is_third_friday(self):
        d = details(20, 'FUT', 'MES', 'USD', 0.25, '5', '202703', 'MESH7')
        self.assertEqual(ia.contract_expiry(d), date(2027, 3, 19))
        self.assertEqual(ia.select_quarterly([d], 'MES', date(2027, 1, 5))[1], date(2027, 3, 19))

    def test_none_left(self):
        self.assertIsNone(self.pick(date(2027, 6, 20)))

    def test_open_trade_stays_on_its_quarter_after_roll(self):
        c = make_client(tempfile.mkdtemp())
        z6 = ia.InstrumentSpec('MNQ', 'FUT', self.LISTED[1])
        c._specs['MNQ'] = z6
        c._by_con = {s.con_id: s for s in c._specs.values()}
        c.app.prices[10] = c.app.prices[11] = (21000.0, 21000.25)
        r = c.market_order('MNQ', 1, stop_loss=20980.0, take_profit=21040.0, tag='WTA-Bot-IBKR')
        self.assertEqual(c.app.placed[int(r.order_id)][0].conId, 10)
        c._specs['MNQ'] = ia.InstrumentSpec('MNQ', 'FUT', self.LISTED[0])   # roll day: H7 is current
        c._by_con[11] = c._specs['MNQ']
        [v] = c.open_trades('MNQ')                                          # still seen as the bot's
        self.assertEqual(v['clientExtensions']['tag'], 'WTA-Bot-IBKR')
        c.activate_trailing(r.trade_id, 10.0)
        res = c.close_trade(r.trade_id)
        self.assertTrue(res.filled)
        t = c.book[r.trade_id]
        for role in ('TRAIL', 'CLOSE'):
            self.assertEqual(c.app.placed[t['orders'][role]][0].conId, 10)   # Z6, not H7
        nxt = c.market_order('MNQ', 1, stop_loss=20980.0, tag='WTA-Bot-IBKR')
        self.assertEqual(c.app.placed[int(nxt.order_id)][0].conId, 11)      # new entries: H7


def make_client(tmp, platform='paper', allow_live=False):
    c = ia.IbkrClient(platform=platform, allow_live_orders=allow_live, state_dir=tmp,
                      instrument_names=['MNQ', 'EUR_USD', 'USD_JPY'], fill_timeout=2, timeout=2)
    c.api = API
    c.account_id = 'DU1234567' if platform == 'paper' else 'U7654321'
    c._managed = [c.account_id]
    c._next_order_id = 100
    c._home_currency = 'USD'
    c._specs = {'MNQ': ia.InstrumentSpec('MNQ', 'FUT', details(1, 'FUT', 'MNQ', 'USD', 0.25, '2')),
                'EUR_USD': ia.InstrumentSpec('EUR_USD', 'FX', details(2, 'CFD', 'EUR', 'USD', 0.00005)),
                'USD_JPY': ia.InstrumentSpec('USD_JPY', 'FX', details(3, 'CFD', 'USD', 'JPY', 0.005))}
    c._specs_day = date.today()
    c.app = FakeApp(c, {1: (21000.0, 21000.25), 2: (1.08000, 1.08010), 3: (150.000, 150.010)})
    c.book = {}
    return c


class HistoryWatchdog(unittest.TestCase):
    """12-03: a Gateway that stays connected but never answers bar requests gets its link dropped."""
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.c = make_client(self.tmp)
        self.reconnects = 0
        self.answer = False

        def fake_connect():
            self.reconnects += 1
            self.c.app = self.app_with_history()
        self.c.connect = fake_connect
        self.c.app = self.app_with_history()

    def app_with_history(self):
        app = FakeApp(self.c, {1: (21000.0, 21000.25)})

        def reqHistoricalData(rid, *a):
            if self.answer:
                self.c._append(rid, 'bar')
                self.c._end(rid)
        app.reqHistoricalData = reqHistoricalData
        return app

    def bars(self, what='MNQ 5 mins history'):
        return self.c._request(lambda rid: self.c.app.reqHistoricalData(rid), timeout=0.05, what=what)

    def timeouts(self, n):
        for _ in range(n):
            with self.assertRaises(ia.IbkrError) as e:
                self.bars()
            self.assertEqual(e.exception.error_code, 'TIMEOUT')

    def test_drops_link_after_five_timeouts_then_reconnects(self):
        self.timeouts(ia.HISTORY_WATCHDOG_FAILS - 1)
        self.assertIsNotNone(self.c.app)                          # 4 timeouts: link kept
        with self.assertLogs(ia.logger, 'WARNING') as log:
            self.timeouts(1)
        self.assertIsNone(self.c.app)                             # 5th: link dropped
        self.assertIn('Watchdog', ' '.join(log.output))
        self.answer = True
        self.assertEqual(self.bars(), ['bar'])                    # next request reconnects
        self.assertEqual(self.reconnects, 1)
        self.assertEqual((self.c._hist_fails, self.c._hist_resets), (0, 0))

    def test_at_most_one_reset_per_gap_and_says_when_it_did_not_help(self):
        self.timeouts(ia.HISTORY_WATCHDOG_FAILS)
        self.assertIsNone(self.c.app)
        self.timeouts(ia.HISTORY_WATCHDOG_FAILS)                      # reconnected, still dead, within GAP
        self.assertIsNotNone(self.c.app)
        self.c._hist_reset_at -= ia.HISTORY_WATCHDOG_GAP          # GAP has passed
        with self.assertLogs(ia.logger, 'WARNING') as log:
            self.timeouts(1)
        self.assertIsNone(self.c.app)
        self.assertIn('reset #2', ' '.join(log.output))
        self.answer = True
        with self.assertLogs(ia.logger, 'INFO') as log:
            self.bars()
        self.assertIn('bars are arriving again', ' '.join(log.output))

    def test_other_requests_and_success_reset_the_count(self):
        self.timeouts(ia.HISTORY_WATCHDOG_FAILS - 1)
        with self.assertRaises(ia.IbkrError):                     # a non-history timeout is not counted
            self.bars(what='MNQ contract details')
        self.assertEqual(self.c._hist_fails, ia.HISTORY_WATCHDOG_FAILS - 1)
        self.answer = True
        self.bars()
        self.assertEqual(self.c._hist_fails, 0)
        self.answer = False
        self.timeouts(ia.HISTORY_WATCHDOG_FAILS - 1)
        self.assertIsNotNone(self.c.app)
        self.assertEqual(self.reconnects, 0)


class Helpers(unittest.TestCase):
    def test_official_api_loaded(self):
        self.assertGreaterEqual(int(API.version.split('.')[0]), 10)
        self.assertIn('TWS API', API.path)

    def test_app_class_builds(self):
        c = make_client(tempfile.mkdtemp())
        app = c._make_app()
        self.assertTrue(hasattr(app, 'placeOrder') and hasattr(app, 'orderStatus'))

    def test_parse_times(self):
        self.assertEqual(ia.parse_ibkr_time('20261108'), datetime(2026, 11, 8))
        epoch = ia.parse_ibkr_time('1762617600')
        self.assertIsNone(epoch.tzinfo)
        utc = ia.parse_ibkr_time('20261108-15:00:00')
        self.assertEqual(utc, datetime(2026, 11, 8, 15, tzinfo=timezone.utc).astimezone().replace(tzinfo=None))
        et = ia.parse_ibkr_time('20261108 10:00:00 US/Eastern')
        self.assertEqual(et, utc)

    def test_sessions(self):
        s = ia.parse_sessions('20261108:CLOSED;20261108:1700-20261109:1600;20261109:1700-20261110:1600', 'US/Central')
        self.assertEqual(len(s), 2)
        self.assertEqual(s[0][1] - s[0][0], timedelta(hours=23))
        old = ia.parse_sessions('20261109:0930-1600,1700-1800', 'US/Eastern')
        self.assertEqual(len(old), 2)

    def test_duration(self):
        self.assertEqual(ia.history_duration('M5', 576), '7 D')     # 2 trading days + weekend room
        self.assertTrue(ia.history_duration('S5', 576).endswith(' S'))
        self.assertTrue(ia.history_duration('D', 576).endswith(' Y'))

    def test_rates_and_rounding(self):
        c = make_client(tempfile.mkdtemp())
        self.assertEqual(c.quote_home_rate('MNQ'), 2.0)                       # multiplier
        self.assertAlmostEqual(c.quote_home_rate('USD_JPY'), 1 / 150.005, 9)  # JPY -> USD
        self.assertEqual(c.round_price('MNQ', 21000.13), '21000.25')
        self.assertEqual(c.round_price('EUR_USD', 1.080023), '1.08000')
        self.assertEqual(c.instrument('USD_JPY').pip_size, 0.01)
        self.assertEqual(c.margin_required_home('MNQ', 1), 1234.5)


class OrderFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.c = make_client(self.tmp)

    def test_entry_trail_close(self):
        c = self.c
        r = c.market_order('MNQ', 1, stop_loss=20980.0, take_profit=21040.0, tag='WTA-Bot-IBKR',
                           comment='WTA MNQ LONG tf=M5')
        self.assertTrue(r.filled)
        self.assertEqual(r.fill_price, 21000.25)
        t = c.book[r.trade_id]
        self.assertEqual(t['state'], 'OPEN')
        oc = c.app.placed[t['orders']['SL']][1]
        self.assertEqual((oc.orderType, oc.action, oc.tif, oc.ocaType), ('STP', 'SELL', 'GTC', 1))
        self.assertEqual(oc.ocaGroup, c.app.placed[t['orders']['TP']][1].ocaGroup)
        [v] = c.open_trades('MNQ')
        self.assertEqual(v['clientExtensions']['tag'], 'WTA-Bot-IBKR')
        self.assertIn('tf=M5', v['clientExtensions']['comment'])
        self.assertEqual(float(v['stopLossOrder']['price']), 20980.0)
        self.assertIn('takeProfitOrder', v)

        c.activate_trailing(r.trade_id, 10.1, cancel_stop_loss=True)
        tr = c.app.placed[t['orders']['TRAIL']][1]
        self.assertEqual((tr.orderType, tr.auxPrice, tr.ocaGroup), ('TRAIL', 10.0, t['oca']))
        [v] = c.open_trades('MNQ')
        self.assertIn('stopLossOrder', v)        # 11-10: the hard stop is KEPT (OCA cascade)
        self.assertIn('trailingStopLossOrder', v)
        self.assertIn('takeProfitOrder', v)

        res = c.close_trade(r.trade_id)
        self.assertTrue(res.filled)
        self.assertEqual(res.closed_details[r.trade_id]['realizedPL'], 12.34)
        self.assertFalse(c._working(t['orders']['TP']))
        self.assertFalse(c._working(t['orders']['TRAIL']))
        self.assertEqual(c.book[r.trade_id]['state'], 'CLOSED')
        self.assertEqual(c.open_trades('MNQ'), [])

    def test_trail_arm_never_strips_the_exits(self):
        """2026-11-10: arming the trail cancelled the hard stop, IBKR cancelled the whole
        OCA group, and the trade had no exit order at all."""
        c = self.c
        r = c.market_order('MNQ', 1, stop_loss=20980.0, take_profit=21040.0, tag='WTA-Bot-IBKR')
        t = c.book[r.trade_id]
        c.activate_trailing(r.trade_id, 10.0, cancel_stop_loss=True)
        for role in ('SL', 'TP', 'TRAIL'):
            self.assertTrue(c._working(t['orders'][role]), role)

    def test_dropped_exits_are_re_placed(self):
        c = self.c
        r = c.market_order('MNQ', 1, stop_loss=20980.0, take_profit=21040.0, tag='WTA-Bot-IBKR')
        t = c.book[r.trade_id]
        c.activate_trailing(r.trade_id, 10.0)
        old = dict(t['orders'])
        c.app.drop_silently(old['SL'], old['TP'], old['TRAIL'])
        self.assertTrue(c._working(old['SL']))   # the client still believes they are live
        self.assertTrue(c.ensure_protection())
        self.assertNotEqual(t['orders']['SL'], old['SL'])
        self.assertNotEqual(t['orders']['TP'], old['TP'])
        self.assertFalse(c._working(old['TRAIL']))
        [v] = c.open_trades('MNQ')
        self.assertEqual(float(v['stopLossOrder']['price']), 20980.0)
        self.assertEqual(float(v['takeProfitOrder']['price']), 21040.0)
        self.assertNotIn('trailingStopLossOrder', v)            # the bot re-arms it (R-30)
        sl = c.app.placed[t['orders']['SL']][1]
        self.assertEqual(sl.ocaGroup, t['oca'])
        c._orders_refreshed_at = 0
        self.assertFalse(c.ensure_protection())                 # nothing missing now

    def test_trail_only_trade_gets_its_trail_back(self):
        c = self.c                               # Supertrend: no SL / TP, trail on fill
        r = c.market_order('MNQ', -1, trailing_distance=30.0, tag='Supertrend-IBKR', require_stop=False)
        t = c.book[r.trade_id]
        old = t['orders']['TRAIL']
        c.app.drop_silently(old)
        self.assertTrue(c.ensure_protection())
        self.assertNotEqual(t['orders']['TRAIL'], old)
        self.assertTrue(c._working(t['orders']['TRAIL']))
        self.assertEqual(c.app.placed[t['orders']['TRAIL']][1].auxPrice, 30.0)

    def test_closed_trade_is_not_re_protected(self):
        c = self.c
        r = c.market_order('MNQ', 1, stop_loss=20980.0, take_profit=21040.0, tag='WTA-Bot-IBKR')
        t = c.book[r.trade_id]
        c.app._fill(t['orders']['SL'], 20980.0)              # stop hit, OCA cancels the TP
        n = len(c.app.placed)
        self.assertFalse(c.ensure_protection())
        self.assertEqual(len(c.app.placed), n)

    def test_gateway_reissuing_a_used_id_is_ignored(self):
        """2026-11-16: after a Gateway restart nextValidId repeated 76 - trade 261116-76 twice."""
        c = self.c
        r = c.market_order('MNQ', 1, stop_loss=20980.0, take_profit=21040.0, tag='WTA-Bot-IBKR')
        used = max(c._orders)
        c._next_order_id = 1                          # the Gateway forgot its ids
        r2 = c.market_order('MNQ', 1, stop_loss=20980.0, take_profit=21040.0, tag='WTA-Bot-IBKR')
        self.assertNotEqual(r2.trade_id, r.trade_id)
        self.assertGreater(min(c.book[r2.trade_id]['orders'].values()), used)
        self.assertNotEqual(c.book[r2.trade_id]['oca'], c.book[r.trade_id]['oca'])

    def test_dead_oca_group_gets_a_new_one(self):
        """2026-11-16: the trade's OCA group had a filled order; IBKR refused its stop, its
        trail and its close. The exits and the close must go out in a fresh group."""
        c = self.c
        r = c.market_order('MNQ', 1, stop_loss=20980.0, take_profit=21040.0, tag='WTA-Bot-IBKR')
        t = c.book[r.trade_id]
        dead = t['oca']
        c.app.filled_groups = {dead}
        c.app.drop_silently(t['orders']['SL'], t['orders']['TP'])
        self.assertTrue(c.ensure_protection())
        self.assertNotEqual(t['oca'], dead)
        self.assertTrue(c._working(t['orders']['SL']))
        self.assertEqual(c.app.placed[t['orders']['SL']][1].ocaGroup, t['oca'])
        c.app.filled_groups.add(t['oca'])
        res = c.close_trade(r.trade_id)
        self.assertTrue(res.filled, res.cancel_reason)
        self.assertEqual(c._positions[t['conId']]['pos'], 0.0)

    def test_margin_refused_close_cancels_exits_first(self):
        """2026-11-16 ORBv3: an under-margined account refused the flatten while the stop + TP
        (same side) were working."""
        c = self.c
        r = c.market_order('MNQ', -1, stop_loss=21040.0, take_profit=20900.0, tag='ORBv2-IBKR')
        t = c.book[r.trade_id]
        c.app.margin_tight = True
        res = c.close_trade(r.trade_id)
        self.assertTrue(res.filled, res.cancel_reason)
        self.assertEqual(c._positions[t['conId']]['pos'], 0.0)
        for role in ('SL', 'TP'):
            self.assertFalse(c._working(t['orders'][role]), role)

    def test_stop_hit_is_booked(self):
        c = self.c
        r = c.market_order('EUR_USD', -10000, stop_loss=1.0820, take_profit=1.0760, tag='WTA-Bot-IBKR')
        t = c.book[r.trade_id]
        t['opened_epoch'] -= 60
        c.app._fill(t['orders']['SL'], 1.0820)                  # IBKR triggers the stop
        self.assertEqual(c.open_trades('EUR_USD'), [])
        g = c.get_trade(r.trade_id)
        self.assertEqual(g['stopLossOrder']['state'], 'FILLED')
        self.assertEqual(float(g['realizedPL']), 12.34)
        self.assertAlmostEqual(float(g['averageClosePrice']), 1.0820)
        self.assertFalse(c._working(t['orders']['TP']))         # OCA cancelled the take profit

    def test_foreign_position(self):
        c = self.c
        c._on_position(c.account_id, c._specs['EUR_USD'].contract, 20000.0, 1.08)
        [v] = c.open_trades('EUR_USD')
        self.assertEqual(v['clientExtensions']['tag'], '')
        self.assertEqual(float(v['currentUnits']), 20000.0)

    def test_stop_rejected_closes_position(self):
        c = self.c
        c.app.reject_types = {'STP'}
        with self.assertRaises(ia.IbkrError):
            c.market_order('MNQ', 1, stop_loss=20980.0, take_profit=21040.0, tag='WTA-Bot-IBKR')
        self.assertEqual(c._positions[1]['pos'], 0.0)

    def test_live_blocked(self):
        live = make_client(tempfile.mkdtemp(), platform='live', allow_live=False)
        with self.assertRaises(ia.LiveOrdersBlocked):
            live.market_order('MNQ', 1, stop_loss=20980.0, tag='WTA-Bot-IBKR')
        self.assertEqual(live.app.placed, {})

    def test_platform_mismatch(self):
        c = make_client(tempfile.mkdtemp(), platform='live', allow_live=True)
        c.account_id, c._managed = 'DU1234567', ['DU1234567']
        with self.assertRaises(ia.IbkrError) as e:
            c._select_account()
        self.assertEqual(e.exception.error_code, 'PLATFORM_MISMATCH')

    def test_book_persists(self):
        c = self.c
        r = c.market_order('MNQ', 1, stop_loss=20980.0, tag='WTA-Bot-IBKR')
        c2 = make_client(self.tmp)
        c2._load_book()
        self.assertEqual(c2.book[r.trade_id]['state'], 'OPEN')


def load_bot():
    spec = importlib.util.spec_from_file_location('wta_bot_ibkr', os.path.join(HERE, 'WTA-Bot-IBKR.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class BotIntegration(unittest.TestCase):
    def setUp(self):
        import configparser
        self.bot_mod = load_bot()
        self.tmp = tempfile.mkdtemp()
        m = self.bot_mod
        m.HERE = m.TRADE_LOG_DIR = self.tmp
        m.configure_paths('paper')
        for k in ('ACTIVE_TRADES_FILE', 'BOXES_FILE', 'DAILY_RISK_FILE'):
            setattr(m, k, os.path.join(self.tmp, os.path.basename(getattr(m, k))))
        cfg = configparser.ConfigParser(inline_comment_prefixes=(';', '#'))
        cfg.read(os.path.join(HERE, 'WTA-Bot-IBKR.cfg'), encoding='utf-8')
        self.settings = m.Settings(cfg)
        self.c = make_client(self.tmp)

    def test_settings(self):
        s = self.settings
        self.assertEqual(s.symbols[:2], ['MNQ', 'MES'])
        self.assertEqual(s.symbols, ['MNQ', 'MES'])                         # futures only
        self.assertEqual(s.granularity, 'M5')
        self.assertTrue(s.flatten_futures and not s.flatten_forex)

    def test_adopt_monitor_close_and_flatten_policy(self):
        m, c = self.bot_mod, self.c
        bot = m.WtaIbkrBot(c, self.settings, trade_log=m.TradeLog(directory=self.tmp))
        fut = c.market_order('MNQ', 1, stop_loss=20980.0, take_profit=21040.0, tag=m.BOT_TAG,
                             comment='WTA MNQ LONG tf=M5')
        fx = c.market_order('EUR_USD', 10000, stop_loss=1.0780, take_profit=1.0840, tag=m.BOT_TAG,
                            comment='WTA EURUSD LONG tf=M5')
        for r, inst in ((fut, 'MNQ'), (fx, 'EUR_USD')):           # the TRADE rows try_enter writes
            bot.log.append({'row_type': 'TRADE', 'trade_id': r.trade_id, 'instrument': inst, 'date': 'x'})
        bot.adopt_untracked_trades()
        self.assertEqual(set(bot.active), {fut.trade_id, fx.trade_id})
        self.assertEqual(bot.units_for('MNQ', 21000, 20980), 1.0)
        self.assertEqual(bot.units_for('EUR_USD', 1.08, 1.078), 10000.0)   # $1 / pip
        self.assertEqual(bot.units_for('USD_JPY', 150, 149.8), 15000.0)    # 1 / (0.01 / 150.005)
        bot.flatten_all()                          # futures flatten, forex carried
        self.assertNotIn(fut.trade_id, bot.active)
        self.assertIn(fx.trade_id, bot.active)
        t = c.book[fx.trade_id]
        t['opened_epoch'] -= 60
        c.app._fill(t['orders']['SL'], 1.0780)
        bot.monitor()
        self.assertEqual(bot.active, {})
        rows = bot.log.read()
        reasons = {r['trade_id']: r['exit_reason'] for r in rows}
        self.assertEqual(reasons[fx.trade_id], 'stop loss')
        self.assertTrue(reasons[fut.trade_id].startswith('R-61'))
        self.assertTrue(all(f.startswith(os.path.join(self.tmp, 'WTA-IBKR-paper_trade_log_'))
                            for f in bot.log.files()))
        self.assertIn('EUR_USD', bot.lockouts)                              # R-27 after a stop-out


if __name__ == '__main__':
    unittest.main(verbosity=2)
