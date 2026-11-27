#!/usr/bin/env python3
"""
Offline tests for Supertrend-Bot-IBKR.py — NO Gateway, NO orders. Reuses the FakeApp
gateway from test_ibkr_adapter.py. Run on its own (it re-points WTA-Bot-IBKR's globals):

    python test_supertrend_ibkr.py
"""
import configparser
import importlib.util
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_ibkr_adapter as T  # noqa: E402   (FakeApp, make_client)
import ibkr_adapter as ia  # noqa: E402

_spec = importlib.util.spec_from_file_location('supertrend_bot_ibkr', os.path.join(HERE, 'Supertrend-Bot-IBKR.py'))
ST = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ST)
v1 = ST.v1


def session(entries_open=True, flatten_due=False, r62=False):
    return {'et': datetime.now(), 'trading_day': True, 'before_open': False, 'entries_open': entries_open,
            'r62_window': r62, 'minutes_to_flatten': 20 if r62 else 300, 'flatten_due': flatten_due,
            'report_due': False, 'anytime': False}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        ST.configure_paths('paper')
        for k in ('ACTIVE_TRADES_FILE', 'BOXES_FILE', 'DAILY_RISK_FILE'):
            setattr(v1, k, os.path.join(self.tmp, os.path.basename(getattr(v1, k))))
        v1.TRADE_LOG_DIR = self.tmp
        cfg = configparser.ConfigParser(inline_comment_prefixes=(';', '#'))
        cfg.read([ST.BASE_CONFIG_FILE, ST.CONFIG_FILE], encoding='utf-8')
        self.s = ST.Settings(cfg)
        self.c = T.make_client(self.tmp)
        self.c.book_tag = 'supertrend'
        self.bot = ST.SupertrendIbkrBot(self.c, self.s, trade_log=v1.TradeLog(directory=self.tmp))
        self.sess = session()
        self.bot.session_state = lambda: self.sess
        self.bar = datetime.now().replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)

    def flip(self, signal, bar=None, sym='MNQ'):
        bar = bar or self.bar
        return self.bot.consider(sym, sym, {'time': bar, 'close': 21000.0, 'signal': signal, 'trend': 1})


class Config(Base):
    def test_settings_layered_on_wta_cfg(self):
        s = self.s
        self.assertEqual(s.symbols, ['MNQ', 'MES'])
        self.assertEqual(s.granularity, 'H1')
        self.assertTrue(s.restrict_hours and s.flatten_futures)
        # USER 2026-11-09: trailing stop ON (SignalOnly false), every other exit off
        self.assertFalse(s.signal_only)
        self.assertEqual((s.trail_enabled, s.trailing_stop_pips), (True, 30.0))
        self.assertFalse(s.sl_enabled or s.tp_enabled or s.ep_enabled)
        self.assertFalse(s.allow_shared_account)
        self.assertEqual(s.ai_key, '02171972-SUPERTREND-IBKR')
        self.assertEqual(s.email_to, ['aedmundson.maatcapital@gmail.com'])     # inherited from WTA-Bot-IBKR
        self.assertTrue(s.email_password)                                       # via CredentialsFrom

    def test_client_ids_and_book(self):
        c = ia.IbkrClient.from_config([ST.BASE_CONFIG_FILE, ST.CONFIG_FILE], platform='paper',
                                      state_dir=self.tmp, book_tag='supertrend')
        self.assertEqual((c.port, c.client_id), (4004, 44))     # its own Gateway (DUR344341)
        live = ia.IbkrClient.from_config([ST.BASE_CONFIG_FILE, ST.CONFIG_FILE], platform='live', state_dir=self.tmp)
        self.assertEqual((live.port, live.client_id, live.allow_live_orders), (4001, 43, False))
        c.account_id = 'DUR342638'
        self.assertTrue(c.book_path.endswith('ibkr_trades_supertrend_DUR342638.json'))

    def test_shared_account_detected(self):
        self.assertEqual(ST.shared_account_conflict('DUR342638', 'paper', ['MNQ', 'MES']), ['MES', 'MNQ'])
        self.assertEqual(ST.shared_account_conflict('DU9999999', 'paper', ['MNQ', 'MES']), [])

    def test_wta_entries_still_need_a_stop(self):
        with self.assertRaises(ValueError):
            self.c.market_order('MNQ', 1, tag='WTA-Bot-IBKR')


class Flips(Base):
    def test_buy_then_sell_flips_the_position(self):
        self.assertTrue(self.flip('BUY'))
        [long_] = self.c.open_trades('MNQ')
        self.assertEqual(long_['clientExtensions']['tag'], 'Supertrend-IBKR')
        self.assertGreater(float(long_['currentUnits']), 0)
        t = self.c.book[long_['id']]
        self.assertNotIn('SL', t['orders'])                     # signal only: no stop, no TP
        self.assertNotIn('TP', t['orders'])
        self.assertTrue(os.path.exists(self.c.book_path) and 'supertrend' in self.c.book_path)

        t['opened_epoch'] -= 60
        self.assertTrue(self.flip('SELL', self.bar + timedelta(hours=1)))
        [short] = self.c.open_trades('MNQ')
        self.assertLess(float(short['currentUnits']), 0)
        self.assertEqual(self.c.book[long_['id']]['state'], 'CLOSED')
        self.assertEqual(self.c._positions[1]['pos'], -1.0)

    def test_outside_window_closes_but_does_not_open(self):
        self.flip('BUY')
        [long_] = self.c.open_trades('MNQ')
        self.c.book[long_['id']]['opened_epoch'] -= 60
        self.sess = session(entries_open=False)
        self.flip('SELL', self.bar + timedelta(hours=1))
        self.assertEqual(self.c.open_trades('MNQ'), [])
        self.assertEqual(self.c._positions[1]['pos'], 0.0)
        self.assertTrue(any(e['rule'] == 'SESSION' for e in self.bot.events))

    def test_stale_and_duplicate_bars_ignored(self):
        old = self.bar - timedelta(hours=5)
        self.assertFalse(self.flip('BUY', old))                 # closed long before the run started
        self.assertEqual(self.c.app.placed, {})
        self.assertTrue(self.flip('BUY'))
        n = len(self.c.app.placed)
        self.assertFalse(self.flip('BUY'))                      # same bar again
        self.assertEqual(len(self.c.app.placed), n)

    def test_foreign_position_left_alone(self):
        self.c._on_position(self.c.account_id, self.c._specs['MNQ'].contract, 1.0, 42000.0)
        self.flip('SELL')
        self.assertEqual(self.c.app.placed, {})
        self.assertEqual(self.c._positions[1]['pos'], 1.0)

    def test_flatten_at_1615(self):
        self.flip('BUY')
        [long_] = self.c.open_trades('MNQ')
        self.bot.adopt_untracked_trades()
        self.bot.flatten_all()
        self.assertEqual(self.c._positions[1]['pos'], 0.0)
        self.assertEqual(self.c.book[long_['id']]['state'], 'CLOSED')

    def test_optional_stop_and_trail(self):
        s = self.s
        s.signal_only, s.sl_enabled, s.trail_enabled = False, True, True
        s.stop_loss_pips, s.trailing_stop_pips = 50, 30
        self.flip('BUY')
        [v] = self.c.open_trades('MNQ')
        t = self.c.book[v['id']]
        sl = self.c.app.placed[t['orders']['SL']][1]
        tr = self.c.app.placed[t['orders']['TRAIL']][1]
        self.assertEqual((sl.orderType, sl.auxPrice), ('STP', 20950.25))     # ask 21000.25 - 50 points
        self.assertEqual((tr.orderType, tr.auxPrice, tr.ocaGroup), ('TRAIL', 30.0, sl.ocaGroup))


class Signal(unittest.TestCase):
    def test_engine_reads_adapter_bars(self):
        """Adapter-shaped bars (volume NaN, complete flag) through the shared engine."""
        t0 = datetime(2026, 11, 2, 0, 0)
        closes = [100 + i for i in range(60)] + [160 - 3 * i for i in range(40)]
        bars = [{'time': t0 + timedelta(hours=i), 'open': c, 'high': c + 1, 'low': c - 1, 'close': c,
                 'volume': float('nan'), 'complete': True} for i, c in enumerate(closes)]
        bars.append({**bars[-1], 'time': bars[-1]['time'] + timedelta(hours=1), 'complete': False})
        rows = ST.engine.compute(ST.engine.closed_bars(bars), 10, 3.0, True, 'hl2')
        self.assertEqual(len(rows), 100)                        # the forming bar is dropped
        self.assertTrue(any(r['sell'] for r in rows[60:]))      # the down-leg flips the trend


if __name__ == '__main__':
    unittest.main(verbosity=2)
