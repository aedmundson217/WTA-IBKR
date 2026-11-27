#!/usr/bin/env python3
"""
Offline tests for ORB-Bot-IBKR.py — NO Gateway, NO orders. Reuses the FakeApp gateway from
test_ibkr_adapter.py. Run on its own (it re-points WTA-Bot-IBKR's globals):

    python test_orb_ibkr.py
"""
import configparser
import importlib.util
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_ibkr_adapter as T  # noqa: E402   (FakeApp, make_client)
import ibkr_adapter as ia  # noqa: E402

_spec = importlib.util.spec_from_file_location('orb_bot_ibkr', os.path.join(HERE, 'ORB-Bot-IBKR.py'))
ORB = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ORB)
v1 = ORB.v1
ET = ZoneInfo('America/New_York')


def load_settings(**orb):
    cfg = configparser.ConfigParser(inline_comment_prefixes=(';', '#'))
    cfg.read([ORB.BASE_CONFIG_FILE, ORB.CONFIG_FILE], encoding='utf-8')
    for k, v in orb.items():
        cfg.set('ORB', k, str(v))
    return ORB.Settings(cfg)


def local(day, hh, mm):
    """ET wall clock -> the naive LOCAL time the adapter's candles carry."""
    return datetime(*day, hh, mm, tzinfo=ET).astimezone().replace(tzinfo=None)


def session_bars(day=(2026, 11, 10), breakout_at=(9, 50), direction=1, then=None, vol=1000.0):
    """Quiet overnight bars, a 09:30-09:44 range of 100..110, then a breakout bar with a
    volume spike, then `then` = [(high, low, close)] bars after it."""
    bars = []
    t = local(day, 4, 0)
    end = local(day, 9, 30)
    while t < end:
        bars.append({'time': t, 'open': 105, 'high': 106, 'low': 104, 'close': 105, 'volume': vol, 'complete': True})
        t += timedelta(minutes=5)
    for _ in range(3):                                  # 09:30, 09:35, 09:40 = the range
        bars.append({'time': t, 'open': 105, 'high': 110, 'low': 100, 'close': 105, 'volume': vol, 'complete': True})
        t += timedelta(minutes=5)
    while t < local(day, *breakout_at):
        bars.append({'time': t, 'open': 105, 'high': 108, 'low': 102, 'close': 106, 'volume': vol, 'complete': True})
        t += timedelta(minutes=5)
    close = 112 if direction > 0 else 98
    bars.append({'time': t, 'open': 106, 'high': max(close, 106) + 0.5, 'low': min(close, 106) - 0.5,
                 'close': close, 'volume': vol * 3, 'complete': True})
    t += timedelta(minutes=5)
    for h, l, c in then or []:
        bars.append({'time': t, 'open': c, 'high': h, 'low': l, 'close': c, 'volume': vol, 'complete': True})
        t += timedelta(minutes=5)
    return bars


class Config(unittest.TestCase):
    def test_settings_layered_on_wta_cfg(self):
        s = load_settings()
        self.assertEqual(s.symbols, ['MNQ', 'MES'])
        self.assertEqual(s.granularity, 'M5')
        self.assertEqual((s.or_minutes, s.max_entries, s.atr_len), (15, 2, 14))
        self.assertEqual((s.stop_mult, s.arm_r, s.trail_dist_r), (1.0, 0.5, 0.5))
        self.assertTrue(s.use_vol and not s.use_ema)
        self.assertEqual((s.last_entry, s.flatten_at, s.entry_start), ((14, 0), (16, 0), (9, 45)))
        self.assertEqual(s.ai_key, '02171972-ORB-IBKR')

    def test_client_ids_and_book(self):
        for plat, cid in (('paper', 46), ('live', 45)):
            c = ORB.OrbIbkrClient.from_config([ORB.BASE_CONFIG_FILE, ORB.CONFIG_FILE], platform=plat,
                                              state_dir=tempfile.mkdtemp(), book_tag='orb')
            self.assertEqual(c.client_id, cid)
            self.assertFalse(c.allow_live_orders)

    def test_refuses_wta_account_by_default(self):
        hits = ORB.shared_account_conflicts('DUR342638', 'paper', ['MNQ', 'MES'])
        self.assertEqual([b for b, _ in hits], ['WTA-Bot-IBKR'])
        self.assertEqual(ORB.shared_account_conflicts('DUR344341', 'paper', ['MNQ']),
                         [('Supertrend-Bot-IBKR', ['MNQ'])])
        self.assertEqual(ORB.shared_account_conflicts('DUR999999', 'paper', ['MNQ', 'MES']), [])


class Signals(unittest.TestCase):
    def setUp(self):
        self.s = load_settings()

    def test_range_and_long_breakout(self):
        df = ORB.orb_frame(session_bars(), self.s)
        r = df.iloc[-1]
        self.assertEqual(r['et'].strftime('%H:%M'), '09:50')
        self.assertEqual((r['or_h'], r['or_l']), (110, 100))
        self.assertTrue(r['long_sig'] and not r['short_sig'])
        self.assertEqual(int(df['long_sig'].sum()), 1)

    def test_short_breakout(self):
        r = ORB.orb_frame(session_bars(direction=-1), self.s).iloc[-1]
        self.assertTrue(r['short_sig'] and not r['long_sig'])

    def test_no_signal_inside_the_range_window(self):
        # a close above the high DURING the range is not a breakout (range still forming)
        bars = session_bars(breakout_at=(9, 45))[:-1]
        bars[-1]['close'] = 115
        bars[-1]['volume'] = 5000
        df = ORB.orb_frame(bars, self.s)
        self.assertFalse(df['long_sig'].any())

    def test_volume_filter(self):
        bars = session_bars()
        bars[-1]['volume'] = 1000                       # no expansion
        self.assertFalse(ORB.orb_frame(bars, self.s).iloc[-1]['long_sig'])
        s = load_settings(UseVolume='false')
        self.assertTrue(ORB.orb_frame(bars, s).iloc[-1]['long_sig'])

    def test_last_entry_cutoff(self):
        df = ORB.orb_frame(session_bars(breakout_at=(14, 0)), self.s)
        self.assertFalse(df.iloc[-1]['long_sig'])
        df = ORB.orb_frame(session_bars(breakout_at=(13, 55)), self.s)
        self.assertTrue(df.iloc[-1]['long_sig'])

    def test_range_resets_each_et_date(self):
        b1 = session_bars(day=(2026, 11, 9))
        b2 = session_bars(day=(2026, 11, 10))
        for b in b2:                                    # day 2's range is 200..210
            for k in ('open', 'high', 'low', 'close'):
                b[k] += 100
        df = ORB.orb_frame(b1 + b2, self.s)
        last = df.iloc[-1]
        self.assertEqual((last['or_h'], last['or_l']), (210, 200))

    def test_trail_step(self):
        st = {'direction': 'LONG', 'entry': 100.0, 'risk': 10.0, 'stop': 90.0}
        ORB.trail_step(st, 104, 99, 0.5, 0.5)          # +0.4R: not armed
        self.assertEqual((st['stop'], st.get('armed')), (90.0, None))
        ORB.trail_step(st, 106, 101, 0.5, 0.5)          # +0.6R: breakeven, then 106 - 5 = 101
        self.assertTrue(st['armed'])
        self.assertEqual(st['stop'], 101.0)
        ORB.trail_step(st, 103, 100, 0.5, 0.5)          # never loosened
        self.assertEqual(st['stop'], 101.0)
        st = {'direction': 'SHORT', 'entry': 100.0, 'risk': 10.0, 'stop': 110.0}
        ORB.trail_step(st, 101, 92, 0.5, 0.5)
        self.assertEqual(st['stop'], 97.0)

    def test_simulate_trail_exit(self):
        then = [(118, 111, 117), (119, 116, 118), (118, 110, 111)]
        df = ORB.orb_frame(session_bars(then=then), self.s)
        trades = ORB.simulate(df, self.s)
        self.assertEqual(len(trades), 1)
        t = trades[0]
        self.assertEqual((t['dir'], t['entry'], t['reason']), ('LONG', 112, 'trail'))
        self.assertGreater(t['r'], 0)

    def test_simulate_max_two_entries(self):
        # stopped out, re-entered, stopped out — the third breakout is not taken
        then = [(112, 90, 95), (113, 106, 112.5), (112.6, 90, 95), (113, 106, 112.7)]
        bars = session_bars(then=then)
        for b in bars[-4:]:
            b['volume'] = 3000
        trades = ORB.simulate(ORB.orb_frame(bars, self.s), self.s)
        self.assertEqual(len(trades), 2)


class Bot(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        ORB.configure_paths('paper')
        for k in ('ACTIVE_TRADES_FILE', 'BOXES_FILE', 'DAILY_RISK_FILE'):
            setattr(v1, k, os.path.join(self.tmp, os.path.basename(getattr(v1, k))))
        v1.TRADE_LOG_DIR = self.tmp
        self.s = load_settings()
        self.s.symbols = ['MNQ']
        self.c = T.make_client(self.tmp)
        self.c.__class__ = ORB.OrbIbkrClient
        self.c.book_tag = 'orb'
        self.c.app.prices[1] = (112.0, 112.25)
        self.bars = session_bars()
        self.now = self.bars[-1]['time'] + timedelta(minutes=5, seconds=6)
        self.bot = ORB.OrbIbkrBot(self.c, self.s, now_fn=lambda: self.now,
                                  trade_log=v1.TradeLog(directory=self.tmp))
        self.bot.session_state = lambda: {'trading_day': True, 'flatten_due': False, 'et': self.now}

    def frame(self, bars=None):
        return ORB.orb_frame(bars or self.bars, self.s)

    def set_price(self, bid, ask):
        self.c.app.prices[1] = (bid, ask)
        for rid, con in list(self.c._tick_req.items()):
            if con == 1:
                self.c._on_tick(rid, 1, bid)
                self.c._on_tick(rid, 2, ask)

    def sl_order(self, tid):
        return self.c.app.placed[self.c.book[tid]['orders']['SL']][1]

    def test_breakout_opens_with_atr_stop(self):
        df = self.frame()
        self.assertTrue(self.bot.consider('MNQ', 'MNQ', df))
        (tid, st), = self.bot.active.items()
        risk = df.iloc[-1]['atr']
        self.assertEqual(st['direction'], 'LONG')
        self.assertEqual(st['entry'], 112.25)
        self.assertAlmostEqual(self.sl_order(tid).auxPrice, self.c._px('MNQ', 112.25 - risk))
        self.assertEqual(self.bot.boxes['MNQ']['entries'], 1)
        self.assertFalse(self.bot.consider('MNQ', 'MNQ', df))       # same bar: once

    def test_stale_breakout_not_chased(self):
        self.now += timedelta(minutes=10)
        self.assertFalse(self.bot.consider('MNQ', 'MNQ', self.frame()))
        self.assertEqual(self.bot.active, {})

    def test_max_entries(self):
        self.bot._day_state('MNQ', self.frame().iloc[-1]['day'])['entries'] = 2
        self.assertFalse(self.bot.consider('MNQ', 'MNQ', self.frame()))
        self.assertEqual(self.bot.active, {})

    def test_trail_moves_the_ibkr_stop_in_place(self):
        self.bot.consider('MNQ', 'MNQ', self.frame())
        (tid, st), = self.bot.active.items()
        oid = self.c.book[tid]['orders']['SL']
        risk = st['orb']['risk']
        hi = 112.25 + risk                                         # +1R bar
        bars = self.bars + [{'time': self.bars[-1]['time'] + timedelta(minutes=5), 'open': 113, 'high': hi,
                             'low': 112.5, 'close': hi - 0.25, 'volume': 1000, 'complete': True}]
        self.set_price(hi - 0.25, hi)
        self.bot.manage_trails('MNQ', 'MNQ', self.frame(bars))
        o = st['orb']
        self.assertTrue(o['armed'] and st['trailing_armed'])
        want = self.c._px('MNQ', hi - 0.5 * risk)
        self.assertEqual(self.c.book[tid]['orders']['SL'], oid)               # same order, modified
        self.assertAlmostEqual(self.sl_order(tid).auxPrice, want)
        self.assertEqual(self.sl_order(tid).ocaGroup, self.c.book[tid]['oca'])
        self.assertTrue(self.c._working(oid))
        self.assertEqual(self.c.book[tid]['sl_price'], want)

    def test_stop_through_market_closes(self):
        self.bot.consider('MNQ', 'MNQ', self.frame())
        (tid, st), = self.bot.active.items()
        risk = st['orb']['risk']
        hi = 112.25 + 2 * risk
        bars = self.bars + [{'time': self.bars[-1]['time'] + timedelta(minutes=5), 'open': 113, 'high': hi,
                             'low': 112.5, 'close': 112.5, 'volume': 1000, 'complete': True}]
        self.set_price(112.5, 112.75)                              # already below the new stop
        self.bot.manage_trails('MNQ', 'MNQ', self.frame(bars))
        self.assertEqual(self.bot.active, {})
        rows = self.bot.log.read()
        self.assertEqual(rows[-1]['exit_reason'], 'trailing stop')

    def test_stop_fill_booked_as_trailing_stop(self):
        self.bot.consider('MNQ', 'MNQ', self.frame())
        (tid, st), = self.bot.active.items()
        st['orb']['armed'] = True
        self.c.app._fill(self.c.book[tid]['orders']['SL'], 113.0)
        self.c.book[tid]['opened_epoch'] = 0
        self.bot.monitor()
        self.assertEqual(self.bot.active, {})
        self.assertEqual(self.bot.log.read()[-1]['exit_reason'], 'trailing stop')

    def test_foreign_position_left_alone(self):
        self.c._on_position(self.c.account_id, self.c._specs['MNQ'].contract, 1.0, 42000.0)
        self.bot.consider('MNQ', 'MNQ', self.frame())
        self.assertEqual(self.bot.active, {})

    def test_dry_run_sends_nothing(self):
        self.s.dry_run = True
        self.bot.consider('MNQ', 'MNQ', self.frame())
        self.assertEqual(self.bot.active, {})
        self.assertFalse([o for o in self.c.app.placed.values() if not o[1].whatIf])
        self.assertEqual(self.bot.boxes['MNQ']['entries'], 1)

    def test_eod_report_is_emailed_at_flatten(self):
        """EOD report like WTA-Bot-IBKR / Supertrend-Bot-IBKR: at the flatten a cycle closes the
        bot's trades, writes the HTML report and emails it (SMTP stubbed, dummy credentials)."""
        from unittest import mock
        sent = []

        class FakeSMTP:
            def __init__(self, host, port): pass
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def starttls(self): pass
            def login(self, user, password): pass
            def send_message(self, msg, to_addrs=None):
                sent.append((msg['Subject'], list(to_addrs), [p.get_content_type() for p in msg.get_payload()]))

        s = self.s
        s.report_dir, s.heartbeat_minutes = self.tmp, 0
        s.email_enabled, s.email_from, s.email_password, s.email_to = True, 'bot@example.com', 'x', ['me@example.com']
        self.bot.session_state = lambda: {'trading_day': True, 'flatten_due': True, 'et': self.now}
        with mock.patch.object(v1.smtplib, 'SMTP', FakeSMTP):
            self.bot.cycle()
            self.bot.cycle()                                   # once per day, not every cycle
        self.assertEqual(len(sent), 1)
        subject, to, parts = sent[0]
        self.assertTrue(subject.startswith(v1.REPORT_TITLE + ' PAPER '))
        self.assertEqual(to, ['me@example.com'])
        self.assertEqual(parts[0], 'text/html')
        self.assertTrue(any(f.startswith(v1.FILE_TAG + '_report_') for f in os.listdir(self.tmp)))


if __name__ == '__main__':
    unittest.main(verbosity=2)
