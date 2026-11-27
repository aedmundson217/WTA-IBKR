#!/usr/bin/env python3
"""
Offline tests for ORB-Botv2-IBKR.py — NO Gateway, NO orders. Reuses the FakeApp gateway from
test_ibkr_adapter.py. Run on its own (it re-points WTA-Bot-IBKR's globals):

    python test_orb_v2_ibkr.py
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

_spec = importlib.util.spec_from_file_location('orb_botv2_ibkr', os.path.join(HERE, 'ORB-Botv2-IBKR.py'))
V2 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(V2)
v1 = V2.v1
ET = ZoneInfo('America/New_York')


def load_cfg(orbv2=None, exits=None, session=None, drop_sessions=False):
    cfg = configparser.ConfigParser(inline_comment_prefixes=(';', '#'))
    cfg.read([V2.BASE_CONFIG_FILE, V2.CONFIG_FILE], encoding='utf-8')
    if drop_sessions:
        for k, _ in list(cfg.items('ORBv2')):
            if k.lower().startswith('session.'):
                cfg.remove_option('ORBv2', k)
    for sec, kv in (('ORBv2', orbv2), ('Exits', exits), ('Session', session)):
        for k, v in (kv or {}).items():
            cfg.set(sec, k, str(v))
    return cfg


def load_settings(**kw):
    return V2.Settings(load_cfg(**kw))


def local(day, hh, mm):
    """ET wall clock -> the naive LOCAL time the adapter's candles carry."""
    return datetime(*day, hh, mm, tzinfo=ET).astimezone().replace(tzinfo=None)


def bar(t, o, h, l, c, v=1000.0):
    return {'time': t, 'open': o, 'high': h, 'low': l, 'close': c, 'volume': v, 'complete': True}


def session_bars(day=(2026, 11, 10), breakout_at=(10, 15), direction=1, then=None, range_bars=6):
    """Quiet overnight bars from 04:00, a 09:30-09:59 range of 100..110 (6 M5 bars), quiet bars
    inside the range, a break bar at `breakout_at` closing 112 (or 98), then `then` =
    [(high, low, close)] bars after it."""
    bars, t = [], local(day, 4, 0)
    while t < local(day, 9, 30):
        bars.append(bar(t, 105, 106, 104, 105))
        t += timedelta(minutes=5)
    for k in range(6):                                   # 09:30 .. 09:55 = the NY range
        if k < range_bars:
            bars.append(bar(t, 105, 110, 100, 105))
        t += timedelta(minutes=5)
    while t < local(day, *breakout_at):
        bars.append(bar(t, 105, 108, 102, 106))
        t += timedelta(minutes=5)
    close = 112 if direction > 0 else 98
    bars.append(bar(t, 106, max(close, 106) + 0.5, min(close, 106) - 0.5, close, 3000))
    t += timedelta(minutes=5)
    for h, l, c in then or []:
        bars.append(bar(t, c, h, l, c))
        t += timedelta(minutes=5)
    return bars


class Config(unittest.TestCase):
    def test_settings_layered_on_wta_cfg(self):
        s = load_settings()
        self.assertEqual(s.symbols, ['MNQ', 'MES'])
        self.assertEqual(s.granularity, 'M5')
        self.assertEqual(s.sessions, [('NY', (9, 30), (10, 0), (12, 0), '')])
        self.assertEqual((s.stop_mode, s.take_profit_level, s.trail_enabled), ('range', 'tp2', False))
        self.assertEqual((s.use_trend, s.trend_len, s.max_entries_per_session), (True, 288, 1))
        self.assertEqual(s.flatten_at, (16, 15))                     # user policy, not Pine's 16:00
        self.assertTrue(s.flatten_enabled and s.flatten_futures and s.restrict_hours)
        self.assertEqual((s.entry_start, s.no_new_entries_after), ((10, 0), (12, 0)))
        self.assertEqual(s.ai_key, '02171972-ORBV2-IBKR')

    def test_client_ids_and_book(self):
        for plat, cid in (('paper', 48), ('live', 47)):
            tmp = tempfile.mkdtemp()
            c = V2.orb1.OrbIbkrClient.from_config([V2.BASE_CONFIG_FILE, V2.CONFIG_FILE], platform=plat,
                                                  state_dir=tmp, book_tag='orbv2')
            self.assertEqual(c.client_id, cid)
            self.assertFalse(c.allow_live_orders)
            self.assertIn('orbv2', os.path.basename(c.book_path))

    def test_own_file_names(self):
        V2.configure_paths('paper')
        self.assertEqual(v1.FILE_TAG, 'ORBv2-IBKR-paper')
        self.assertTrue(v1.ACTIVE_TRADES_FILE.endswith('active_trades_orbv2_ibkr_paper.json'))
        self.assertEqual(v1.BOT_TAG, 'ORBv2-IBKR')
        self.assertTrue(load_settings().report_dir.endswith('ORBv2-IBKR_reports'))

    def test_refuses_the_other_bots_accounts(self):
        hits = V2.shared_account_conflicts('DUR342638', 'paper', ['MNQ', 'MES'])
        self.assertEqual([b for b, _ in hits], ['WTA-Bot-IBKR'])
        self.assertEqual(V2.shared_account_conflicts('DUR344341', 'paper', ['MNQ']),
                         [('Supertrend-Bot-IBKR', ['MNQ'])])
        self.assertEqual(V2.shared_account_conflicts('DUR347991', 'paper', ['MNQ']),
                         [('ORB-Bot-IBKR', ['MNQ'])])                 # ORB-Bot-IBKR's own (11/11)
        self.assertEqual(V2.shared_account_conflicts('DUR999999', 'paper', ['MNQ', 'MES']), [])

    def test_own_account_is_not_refused(self):
        # 2026-11-11: ORBv2 has its own linked paper account DUR348001 on Gateway 4008
        cfg = load_cfg()
        acct = cfg.get('IBKR', 'PaperAccountId')
        self.assertEqual(acct, 'DUR348001')
        self.assertEqual(cfg.get('IBKR', 'PaperPort'), '4008')
        self.assertEqual(V2.shared_account_conflicts(acct, 'paper', ['MNQ', 'MES']), [])
        self.assertFalse(load_settings().allow_shared_account)

    def test_entry_window_past_the_flatten_refused(self):
        with self.assertRaises(ValueError):
            load_settings(orbv2={'Session.LATE': '15:00 15:30 16:30'})
        with self.assertRaises(ValueError):                         # lastEntry before rangeEnd
            load_settings(orbv2={'Session.BAD': '09:30 10:00 09:45'})
        with self.assertRaises(ValueError):
            load_settings(drop_sessions=True)
        s = load_settings(orbv2={'Session.ASIA': '19:00 03:00 08:00'})   # crosses midnight: fine
        self.assertEqual([x[0] for x in s.sessions], ['NY', 'ASIA'])
        self.assertEqual(s.entry_start, (3, 0))

    def test_currency_filter_ignored(self):
        with self.assertLogs(v1.logger, 'WARNING') as cm:
            s = load_settings(orbv2={'Session.NY': '09:30 10:00 12:00 USD'})
        self.assertTrue(any('forex-only' in m for m in cm.output))
        self.assertEqual(s.signal_sessions, [('NY', (9, 30), (10, 0), (12, 0))])

    def test_range_over_cme_break_warns(self):
        with self.assertLogs(v1.logger, 'WARNING') as cm:
            load_settings(orbv2={'Session.EVE': '16:30 19:00 23:00'}, session={'FlattenAtET': '23:30'})
        self.assertTrue(any('CME' in m for m in cm.output))


class Signals(unittest.TestCase):
    def setUp(self):
        self.s = load_settings()

    def test_range_stop_and_targets(self):
        df = V2.orbv2_frame(session_bars(), self.s)
        r = df.iloc[-1]
        self.assertEqual(r['et'].strftime('%H:%M'), '10:15')
        self.assertTrue(r['new_buy'] and not r['new_sell'])
        self.assertEqual((r['or_low'], r['or_high']), (100, 110))
        self.assertEqual((r['trigger'], r['stop']), (112, 100))           # stop = the range's low
        self.assertEqual((r['tp1'], r['tp2']), (124, 136))                # 1R / 2R off the break close
        self.assertEqual(r['session_key'], 'NY 2026-11-10')
        self.assertEqual(int(df['new_buy'].sum() + df['new_sell'].sum()), 1)

    def test_short_break(self):
        r = V2.orbv2_frame(session_bars(direction=-1), self.s).iloc[-1]
        self.assertTrue(r['new_sell'])
        self.assertEqual((r['stop'], r['tp2']), (110, 74))

    def test_only_the_first_break(self):
        # a long break, back inside, then a short break: only the first is a signal
        then = [(111, 104, 105), (105, 96, 97), (99, 90, 92)]
        df = V2.orbv2_frame(session_bars(then=then), self.s)
        self.assertEqual(int(df['new_buy'].sum()), 1)
        self.assertFalse(df['new_sell'].any())

    def test_no_break_inside_the_range_window_or_after_last_entry(self):
        bars = session_bars(breakout_at=(10, 15))[:-1]
        bars[-7]['close'] = 115                           # 09:55, still the range: not a break
        self.assertFalse(V2.orbv2_frame(bars, self.s)['new_buy'].any())
        self.assertFalse(V2.orbv2_frame(session_bars(breakout_at=(12, 0)), self.s)['new_buy'].any())
        self.assertTrue(V2.orbv2_frame(session_bars(breakout_at=(11, 55)), self.s)['new_buy'].any())

    def test_short_range_not_traded(self):
        df = V2.orbv2_frame(session_bars(range_bars=4), self.s)          # 4 of 6 bars < 80%
        self.assertFalse(df['new_buy'].any())

    def test_trend_filter_blocks_first_break(self):
        bars = session_bars()
        for b in bars[:-1]:                                # everything far above: EMA > 112
            if b['time'] < local((2026, 11, 10), 9, 30):
                b.update(open=200, high=201, low=199, close=200)
        self.assertFalse(V2.orbv2_frame(bars, self.s)['new_buy'].any())
        s = load_settings(orbv2={'UseTrend': 'false'})
        self.assertTrue(V2.orbv2_frame(bars, s)['new_buy'].any())

    def test_midnight_crossing_session(self):
        s = load_settings(orbv2={'Session.ASIA': '19:00 03:00 08:00'})
        bars, t = [], local((2026, 11, 9), 19, 0)
        while t < local((2026, 11, 10), 3, 0):
            bars.append(bar(t, 105, 110, 100, 105))
            t += timedelta(minutes=5)
        bars.append(bar(t, 105, 108, 102, 106))
        t += timedelta(minutes=5)
        bars.append(bar(t, 106, 112.5, 105, 112, 3000))
        r = V2.orbv2_frame(bars, s).iloc[-1]
        self.assertTrue(r['new_buy'])
        self.assertEqual(r['session_key'], 'ASIA 2026-11-10')
        self.assertEqual(r['stop'], 100)

    def test_session_ranges(self):
        df = V2.orbv2_frame(session_bars(), self.s)
        d, lo, hi, n, exp, state = V2.session_ranges(df, self.s)['NY']
        self.assertEqual((d, lo, hi, n, exp, state), ('2026-11-10', 100, 110, 6, 6, 'tradeable'))

    def test_simulate_target(self):
        then = [(120, 111, 119), (137, 118, 130)]
        trades = V2.simulate(V2.orbv2_frame(session_bars(then=then), self.s), self.s)
        self.assertEqual(len(trades), 1)
        t = trades[0]
        self.assertEqual((t['dir'], t['entry'], t['exit'], t['reason']), ('LONG', 112, 136, 'target'))
        self.assertAlmostEqual(t['r'], 2.0)

    def test_simulate_stop_and_both_touched(self):
        trades = V2.simulate(V2.orbv2_frame(session_bars(then=[(113, 99, 101)]), self.s), self.s)
        self.assertEqual((trades[0]['reason'], trades[0]['exit']), ('stop', 100))
        self.assertAlmostEqual(trades[0]['r'], -1.0)
        trades = V2.simulate(V2.orbv2_frame(session_bars(then=[(140, 99, 120)]), self.s), self.s)
        self.assertEqual(trades[0]['reason'], 'stop')                    # both in one bar = the stop

    def test_simulate_flatten_at_1615(self):
        bars = session_bars()
        t = bars[-1]['time'] + timedelta(minutes=5)
        while t < local((2026, 11, 10), 16, 30):
            bars.append(bar(t, 113, 114, 112, 113))
            t += timedelta(minutes=5)
        trades = V2.simulate(V2.orbv2_frame(bars, self.s), self.s)
        self.assertEqual(trades[0]['reason'], 'EOD')
        self.assertEqual(trades[0]['exit_time'].strftime('%H:%M'), '16:10')   # the bar ending 16:15


class Bot(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        V2.configure_paths('paper')
        for k in ('ACTIVE_TRADES_FILE', 'BOXES_FILE', 'DAILY_RISK_FILE'):
            setattr(v1, k, os.path.join(self.tmp, os.path.basename(getattr(v1, k))))
        v1.TRADE_LOG_DIR = self.tmp
        self.s = load_settings()
        self.s.symbols = ['MNQ']
        self.s.email_enabled = False
        self.s.report_dir = self.tmp
        self.c = T.make_client(self.tmp)
        self.c.__class__ = V2.orb1.OrbIbkrClient
        self.c.book_tag = 'orbv2'
        self.c.app.prices[1] = (112.0, 112.25)
        self.bars = session_bars()
        self.now = self.bars[-1]['time'] + timedelta(minutes=5, seconds=6)
        self.bot = V2.OrbV2IbkrBot(self.c, self.s, now_fn=lambda: self.now,
                                   trade_log=v1.TradeLog(directory=self.tmp))
        self.session = {'trading_day': True, 'flatten_due': False, 'et': self.now}
        self.bot.session_state = lambda: self.session

    def frame(self, bars=None):
        return V2.orbv2_frame(bars or self.bars, self.s)

    def set_price(self, bid, ask):
        self.c.app.prices[1] = (bid, ask)
        for rid, con in list(self.c._tick_req.items()):
            if con == 1:
                self.c._on_tick(rid, 1, bid)
                self.c._on_tick(rid, 2, ask)

    def order(self, tid, role):
        return self.c.app.placed[self.c.book[tid]['orders'][role]][1]

    def open_one(self):
        self.assertTrue(self.bot.consider('MNQ', 'MNQ', self.frame()))
        (tid, st), = self.bot.active.items()
        return tid, st

    def test_break_opens_with_range_stop_and_tp_in_one_oca(self):
        tid, st = self.open_one()
        self.assertEqual((st['direction'], st['entry'], st['box']), ('LONG', 112.25, 'NY 2026-11-10'))
        sl, tp = self.order(tid, 'SL'), self.order(tid, 'TP')
        self.assertEqual((sl.orderType, sl.auxPrice), ('STP', 100.0))      # the range low, as is
        self.assertEqual((tp.orderType, tp.lmtPrice), ('LMT', 136.0))      # 2R off the break close
        self.assertEqual(sl.ocaGroup, tp.ocaGroup)
        self.assertEqual(sl.ocaGroup, self.c.book[tid]['oca'])
        self.assertEqual(self.c.book[tid]['tag'], 'ORBv2-IBKR')
        self.assertEqual(self.bot.entries_this_session('MNQ', 'NY 2026-11-10'), 1)
        self.assertFalse(self.bot.consider('MNQ', 'MNQ', self.frame()))   # same bar: once
        row = self.bot.log.read()[-1]
        self.assertEqual((row['rule_tag'], row['box'], row['tp2']), ('ORBv2', 'NY 2026-11-10', '136.00'))

    def test_no_target_when_none(self):
        self.s.take_profit_level = 'none'
        tid, _ = self.open_one()
        self.assertNotIn('TP', self.c.book[tid]['orders'])
        self.assertIsNone(self.c.book[tid]['tp_price'])

    def test_entry_cap_per_session(self):
        self.bot._contract_state('MNQ')['sessions']['NY 2026-11-10'] = 1
        self.assertFalse(self.bot.consider('MNQ', 'MNQ', self.frame()))
        self.assertEqual(self.bot.active, {})
        self.assertIn('MAX/SESSION', str(self.bot.events[-1]))

    def test_opposite_break_never_flips(self):
        tid, st = self.open_one()
        bars = self.bars + [bar(self.bars[-1]['time'] + timedelta(minutes=5), 105, 106, 96, 97)]
        df = self.frame(bars)
        df.loc[df.index[-1], ['new_buy', 'new_sell']] = [False, True]   # force an opposite break
        df.loc[df.index[-1], 'session_key'] = 'NY 2026-11-10'
        self.now += timedelta(minutes=5)
        self.assertFalse(self.bot.consider('MNQ', 'MNQ', df))
        self.assertEqual(list(self.bot.active), [tid])
        self.assertTrue(self.c._working(self.c.book[tid]['orders']['SL']))

    def test_take_profit_fill_booked(self):
        tid, _ = self.open_one()
        self.c.app._fill(self.c.book[tid]['orders']['TP'], 136.0)
        self.assertFalse(self.c._working(self.c.book[tid]['orders']['SL']))   # OCA cancelled the stop
        self.c.book[tid]['opened_epoch'] = 0
        self.bot.monitor()
        self.assertEqual(self.bot.active, {})
        self.assertEqual(self.bot.log.read()[-1]['exit_reason'], 'take profit')

    def test_stop_fill_booked(self):
        tid, _ = self.open_one()
        self.c.app._fill(self.c.book[tid]['orders']['SL'], 100.0)
        self.c.book[tid]['opened_epoch'] = 0
        self.bot.monitor()
        self.assertEqual(self.bot.log.read()[-1]['exit_reason'], 'stop loss')

    def test_trail_off_by_default_on_when_enabled(self):
        tid, st = self.open_one()
        risk = st['orb']['risk']
        hi = 112.25 + 1.5 * risk
        bars = self.bars + [bar(self.bars[-1]['time'] + timedelta(minutes=5), 113, hi, 112.5, hi - 0.25)]
        self.set_price(hi - 0.25, hi)
        self.bot.manage_trails('MNQ', 'MNQ', self.frame(bars))
        self.assertEqual(self.order(tid, 'SL').auxPrice, 100.0)                # untouched
        self.s.trail_enabled = True
        self.bot.manage_trails('MNQ', 'MNQ', self.frame(bars))
        want = self.c._px('MNQ', hi - 1.0 * risk)                              # arm 1R, 1R behind
        self.assertAlmostEqual(self.order(tid, 'SL').auxPrice, want)
        self.assertTrue(self.c._working(self.c.book[tid]['orders']['TP']))     # target still working

    def test_reward_risk_gate_at_the_fill(self):
        self.set_price(124.0, 124.25)                     # filled late: 11.75 to the target vs 24.25 risk
        self.assertTrue(self.bot.consider('MNQ', 'MNQ', self.frame()))
        self.assertEqual(self.bot.active, {})
        self.assertFalse([o for o in self.c.app.placed.values() if not o[1].whatIf])

    def test_max_risk_usd(self):
        self.s.max_risk_usd = 10.0                        # 12.25 pts x $2 = $24.50 > $10
        self.bot.consider('MNQ', 'MNQ', self.frame())
        self.assertEqual(self.bot.active, {})

    def test_stale_break_not_chased(self):
        self.now += timedelta(minutes=10)
        self.assertFalse(self.bot.consider('MNQ', 'MNQ', self.frame()))
        self.assertEqual(self.bot.active, {})

    def test_foreign_position_left_alone(self):
        self.c._on_position(self.c.account_id, self.c._specs['MNQ'].contract, 1.0, 42000.0)
        self.bot.consider('MNQ', 'MNQ', self.frame())
        self.assertEqual(self.bot.active, {})

    def test_dry_run_sends_nothing(self):
        self.s.dry_run = True
        self.bot.consider('MNQ', 'MNQ', self.frame())
        self.assertEqual(self.bot.active, {})
        self.assertFalse([o for o in self.c.app.placed.values() if not o[1].whatIf])
        self.assertEqual(self.bot.entries_this_session('MNQ', 'NY 2026-11-10'), 1)

    def test_flatten_at_1615_closes_and_reports(self):
        tid, _ = self.open_one()
        self.session = {'trading_day': True, 'flatten_due': True, 'et': self.now}
        self.bot.cycle()
        self.assertEqual(self.bot.active, {})
        self.assertTrue(self.bot.log.read()[-1]['exit_reason'].startswith('flatten 16:15 ET'))
        self.assertTrue(any(f.startswith('ORBv2-IBKR-paper_report_') for f in os.listdir(self.tmp)))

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
        self.session['flatten_due'] = True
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
