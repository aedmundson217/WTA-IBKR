#!/usr/bin/env python3
"""
Offline tests for dollar_trail.py and the four dollar-trail bots — NO Gateway, NO orders
(the FakeApp gateway from test_ibkr_adapter.py). Each bot re-points its parent's globals, so
each runs in its own process:

    python test_dollar_trail.py            # parse tests + every bot (subprocesses)
    python test_dollar_trail.py WTA2       # one bot: WTA2 | ORB2 | ORBv3 | ST2
"""
import configparser
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

BOTS = {   # key: (file, module name, expected account, port, clientId, MNQ rule, MES rule, trail tag)
    'WTA2': ('WTA-Bot2-IBKR.py', 'wta_bot2_ibkr', 'DUR342638', 4002, 42, (200, 100), (100, 50)),
    'ORB2': ('ORB-Bot2-IBKR.py', 'orb_bot2_ibkr', 'DUR347991', 4006, 46, (400, 150), (100, 50)),
    'ORBv3': ('ORB-Botv3-IBKR.py', 'orb_botv3_ibkr', 'DUR348001', 4008, 48, (400, 150), (100, 50)),
    'ST2': ('Supertrend-Bot2-IBKR.py', 'supertrend_bot2_ibkr', 'DUR344341', 4004, 44, (200, 100), None),
}
ONLY = os.environ.get('DT_BOT')


class Parse(unittest.TestCase):
    def setUp(self):
        import dollar_trail as dt
        self.dt = dt

    def cfg(self, **kv):
        c = configparser.ConfigParser(inline_comment_prefixes=(';', '#'))
        c.read_dict({'DollarTrail': kv})
        return c

    def test_formats(self):
        r = self.dt.parse_rules(self.cfg(MNQ='400 150', MES='$100 / $50', M2K='off'), ['MNQ', 'MES', 'M2K', 'MYM'])
        self.assertEqual(r, {'MNQ': (400.0, 150.0), 'MES': (100.0, 50.0)})

    def test_bad_values_refused(self):
        for bad in ('400', '400 150 1', '-1 50', 'abc def'):
            with self.assertRaises(ValueError, msg=bad):
                self.dt.parse_rules(self.cfg(MNQ=bad), ['MNQ'])

    def test_no_section(self):
        self.assertEqual(self.dt.parse_rules(configparser.ConfigParser(), ['MNQ']), {})


def bot_case(key):
    fname, modname, acct, port, cid, mnq_rule, mes_rule = BOTS[key]
    import test_ibkr_adapter as T
    spec = importlib.util.spec_from_file_location(modname, os.path.join(HERE, fname))
    M = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(M)
    v1 = M.v1

    class Case(unittest.TestCase):
        def setUp(self):
            self.tmp = tempfile.mkdtemp()
            parent = {'WTA2': v1, 'ORB2': getattr(M, 'orb', None), 'ORBv3': getattr(M, 'v2', None),
                      'ST2': getattr(M, 'st1', None)}[key]
            self.parent = parent
            parent.configure_paths('paper')
            for k in ('ACTIVE_TRADES_FILE', 'BOXES_FILE', 'DAILY_RISK_FILE'):
                setattr(v1, k, os.path.join(self.tmp, os.path.basename(getattr(v1, k))))
            v1.TRADE_LOG_DIR = self.tmp
            cfg = configparser.ConfigParser(inline_comment_prefixes=(';', '#'), interpolation=None)
            files = [os.path.join(HERE, 'WTA-Bot-IBKR.cfg')]
            if key != 'WTA2':
                files.append(M.ORIG_CONFIG_FILE)
            files.append(M.CONFIG_FILE)
            cfg.read(files, encoding='utf-8')
            self.s = parent.Settings(cfg)
            self.s.symbols = ['MNQ']
            self.s.email_enabled = False
            self.s.report_dir = self.tmp
            self.c = T.make_client(self.tmp)
            if key in ('ORB2', 'ORBv3'):
                self.c.__class__ = M.orb1.OrbIbkrClient if key == 'ORBv3' else M.orb.OrbIbkrClient
            self.c.book_tag = {'WTA2': '', 'ORB2': 'orb', 'ORBv3': 'orbv2', 'ST2': 'supertrend'}[key]
            bot_cls = {'WTA2': 'WtaIbkrBot', 'ORB2': 'OrbIbkrBot', 'ORBv3': 'OrbV2IbkrBot',
                       'ST2': 'SupertrendIbkrBot'}[key]
            self.bot = getattr(parent, bot_cls)(self.c, self.s, trade_log=v1.TradeLog(directory=self.tmp))

        def set_price(self, bid, ask):
            self.c.app.prices[1] = (bid, ask)
            for rid, con in list(self.c._tick_req.items()):
                if con == 1:
                    self.c._on_tick(rid, 1, bid)
                    self.c._on_tick(rid, 2, ask)

        def open_long(self):
            kw = dict(stop_loss=20800.0, take_profit=21900.0)
            if key == 'ST2':
                kw = dict(trailing_distance=30.0, require_stop=False)
            r = self.c.market_order('MNQ', 1, tag=v1.BOT_TAG, **kw)
            self.bot.active[r.trade_id] = {
                'trade_id': r.trade_id, 'instrument': 'MNQ', 'wta_symbol': 'MNQ', 'direction': 'LONG',
                'units': 1.0, 'entry': r.fill_price, 'stop_loss': kw.get('stop_loss'),
                'risk_price': 200.25 if key != 'ST2' else 0.0, 'risk_usd': 400.5,
                'trailing_armed': key == 'ST2', 'mfe_price': 0.0, 'box': 'x', 'granularity': 'M5'}
            self.bot.log.append({'row_type': 'TRADE', 'trade_id': r.trade_id, 'instrument': 'MNQ',
                                 'wta_symbol': 'MNQ', 'direction': 'LONG', 'date': 'x'})
            return r.trade_id, r.fill_price

        def trail(self, tid):
            oid = self.c.book[tid]['orders'].get('TRAIL')
            return (oid, self.c.app.placed[oid][1]) if oid is not None and self.c._working(oid) else (None, None)

        # ---------------------------------------------------------------
        def test_wiring(self):
            self.assertEqual(self.s.dollar_trail.get('MNQ'), tuple(float(x) for x in mnq_rule))
            self.assertEqual(self.s.dollar_trail.get('MES'), None if mes_rule is None
                             else tuple(float(x) for x in mes_rule))
            self.assertTrue(v1.FILE_TAG.startswith(M.FILE_PREFIX + '-paper'), v1.FILE_TAG)
            self.assertIsInstance(self.bot, M.dt.DollarTrailMixin)
            # the account, Gateway port and clientId come from the ORIGINAL bot's cfg (reused)
            client_cls = {'WTA2': v1.IbkrClient, 'ORB2': getattr(M, 'OrbIbkrClient2', None),
                          'ORBv3': getattr(M, 'OrbIbkrClient3', None), 'ST2': getattr(M, 'IbkrClient2', None)}[key]
            paths = v1.CONFIG_FILE if key == 'WTA2' else [os.path.join(HERE, 'WTA-Bot-IBKR.cfg'), M.CONFIG_FILE]
            c = client_cls.from_config(paths, platform='paper', state_dir=self.tmp)
            self.assertEqual((c.account_id, c.port, c.client_id), (acct, port, cid))
            self.assertIn('DollarTrail', c.config.sections())

        def test_arms_at_the_dollar_threshold_and_keeps_the_exits(self):
            arm, dist = mnq_rule
            tid, fill = self.open_long()
            before_oid, before = self.trail(tid)
            below = fill + arm / 2 - 0.75                 # MNQ $2/pt: just under the arm
            self.set_price(below, below + 0.25)
            self.bot.monitor()
            st = self.bot.active[tid]
            self.assertFalse(st.get('dt_armed'))
            self.assertLess(st['mfe_usd'], arm)
            self.assertEqual(self.trail(tid)[0], before_oid)          # nothing new yet
            above = fill + arm / 2 + 0.25
            self.set_price(above, above + 0.25)
            self.bot.monitor()
            st = self.bot.active[tid]
            self.assertTrue(st['dt_armed'])
            self.assertGreaterEqual(st['mfe_usd'], arm)
            oid, tr = self.trail(tid)
            self.assertIsNotNone(oid)
            self.assertEqual((tr.orderType, tr.auxPrice), ('TRAIL', dist / 2))
            self.assertEqual(tr.ocaGroup, self.c.book[tid]['oca'])
            self.assertEqual(tr.trailStopPrice, above - dist / 2)
            if key == 'ST2':
                self.assertEqual(oid, before_oid)                     # the 30-pt trail changed in place
                self.assertEqual(before.auxPrice if before else None, 30.0)
            else:
                for role in ('SL', 'TP'):                             # hard stop + target stay
                    self.assertTrue(self.c._working(self.c.book[tid]['orders'][role]), role)
            n = len(self.c.app.placed)
            self.bot.monitor()                                        # armed once only
            self.assertEqual(len(self.c.app.placed), n)

        def test_dropped_trail_is_re_armed(self):
            arm, dist = mnq_rule
            tid, fill = self.open_long()
            above = fill + arm / 2 + 1
            self.set_price(above, above + 0.25)
            self.bot.monitor()
            oid, _ = self.trail(tid)
            self.c.app.drop_silently(oid)
            self.c._orders_refreshed_at = 0               # the 60-s open-order re-read is due
            self.bot.monitor()                            # notices the drop, re-arms (or re-places it)
            self.bot.monitor()
            new_oid, tr = self.trail(tid)
            self.assertIsNotNone(new_oid)
            self.assertNotEqual(new_oid, oid)
            self.assertEqual(tr.auxPrice, dist / 2)

        def test_close_books_trailing_stop(self):
            arm, dist = mnq_rule
            tid, fill = self.open_long()
            above = fill + arm / 2 + 1
            self.set_price(above, above + 0.25)
            self.bot.monitor()
            oid, tr = self.trail(tid)
            self.c.book[tid]['opened_epoch'] -= 60
            self.c.app._fill(oid, tr.trailStopPrice)
            self.bot.monitor()
            self.assertNotIn(tid, self.bot.active)
            row = [r for r in self.bot.log.read() if r.get('trade_id') == tid][-1]
            self.assertEqual(row['exit_reason'], 'trailing stop')
            self.assertTrue(all(os.path.basename(f).startswith(M.FILE_PREFIX) for f in self.bot.log.files()))

        if key in ('ORB2', 'ORBv3'):
            def test_bar_trail_skipped_for_dollar_symbols(self):
                tid, _ = self.open_long()
                sl_before = self.c.book[tid]['sl_price']
                self.assertIsNone(self.bot.manage_trails('MNQ', 'MNQ', None))   # df never touched
                self.assertEqual(self.c.book[tid]['sl_price'], sl_before)

    Case.__name__ = f"Bot_{key}"
    return Case


if __name__ == '__main__':
    arg = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith('-') else None
    if arg:
        suite = unittest.TestLoader().loadTestsFromTestCase(bot_case(arg))
        sys.exit(0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1)
    ok = unittest.TextTestRunner(verbosity=2).run(unittest.TestLoader().loadTestsFromTestCase(Parse)).wasSuccessful()
    for k in BOTS:
        print(f"\n===== {k} =====", flush=True)
        ok &= subprocess.call([sys.executable, os.path.abspath(__file__), k]) == 0
    print("\nALL PASSED" if ok else "\nFAILURES")
    sys.exit(0 if ok else 1)
