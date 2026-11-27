"""ORB-Botv4-IBKR: ORB-Botv3 on the Asian session only, on its own account (2026-11-17).
Run on its own (it re-points shared module globals):  python test_orb_v4_ibkr.py"""
import configparser
import importlib.util
import os
import re
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
_spec = importlib.util.spec_from_file_location('orb_botv4_ibkr', os.path.join(HERE, 'ORB-Botv4-IBKR.py'))
V4 = importlib.util.module_from_spec(_spec)
sys.modules['orb_botv4_ibkr'] = V4
_spec.loader.exec_module(V4)
v2, v1 = V4.v2, V4.v1
ET = ZoneInfo('America/New_York')


def load_cfg(account=None, sets=None):
    cfg = configparser.ConfigParser(inline_comment_prefixes=(';', '#'))
    cfg.read([v2.BASE_CONFIG_FILE, V4.CONFIG_FILE], encoding='utf-8')
    if account is not None:
        cfg.set('IBKR', 'PaperAccountId', account)
    for (sec, k), v in (sets or {}).items():
        cfg.set(sec, k, str(v))
    return cfg


def cfg_file(account):
    """A temp copy of ORB-Botv4-IBKR.cfg with PaperAccountId set."""
    d = tempfile.mkdtemp()
    p = os.path.join(d, 'ORB-Botv4-IBKR.cfg')
    txt = re.sub(r'(?m)^PaperAccountId *=.*$', f'PaperAccountId = {account}',
                 open(V4.CONFIG_FILE, encoding='utf-8').read())
    open(p, 'w', encoding='utf-8').write(txt)
    return d, p


def local(day, hh, mm):
    return datetime(*day, hh, mm, tzinfo=ET).astimezone().replace(tzinfo=None)


def bar(t, o, h, l, c, v=1000.0):
    return {'time': t, 'open': o, 'high': h, 'low': l, 'close': c, 'volume': v, 'complete': True}


class Config(unittest.TestCase):
    def test_asia_is_the_only_session(self):
        s = V4.Settings(load_cfg())
        self.assertEqual(s.sessions, [('ASIA', (19, 0), (3, 0), (8, 0), '')])
        self.assertEqual(s.symbols, ['MNQ', 'MES'])
        self.assertEqual((s.stop_mode, s.take_profit_level, s.use_trend, s.trend_len), ('range', 'tp2', True, 288))
        self.assertEqual(s.flatten_at, (16, 15))
        self.assertEqual(s.dollar_trail, {'MNQ': (400.0, 150.0), 'MES': (100.0, 50.0)})
        self.assertEqual(s.ai_key, '02171972-ORBV4-IBKR')
        self.assertTrue(s.report_dir.endswith('ORBv4-IBKR_reports'))
        self.assertIn('ORBv4 (ASIA)', s.text())

    def test_v2_cfg_sessions_not_inherited_even_if_passed(self):
        d, p = cfg_file('DUR900001')
        try:
            c = V4.orb1.OrbIbkrClient.from_config([v2.BASE_CONFIG_FILE, V4.V2_CONFIG_FILE, p],
                                                  platform='paper', state_dir=d, book_tag='orbv2')
            s = V4.Settings(c.config)
            self.assertEqual([x[0] for x in s.sessions], ['ASIA'])
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_blank_account_refused(self):
        d, p = cfg_file('')
        try:
            with self.assertRaises(ValueError) as e:
                V4.orb1.OrbIbkrClient.from_config([v2.BASE_CONFIG_FILE, p], platform='paper',
                                                  state_dir=d, book_tag='orbv2')
            self.assertIn('own IBKR paper account', str(e.exception))
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_configured_account_and_port(self):
        # USER 2026-11-17: DUR367727 on IB Gateway 4010
        cfg = load_cfg()
        self.assertEqual((cfg.get('IBKR', 'PaperAccountId'), cfg.getint('IBKR', 'PaperPort')), ('DUR367727', 4010))
        self.assertEqual(V4.shared_account_conflicts('DUR367727', 'paper', ['MNQ', 'MES']), [])

    def test_own_client_id_port_and_book(self):
        d, p = cfg_file('DUR900001')
        try:
            c = V4.orb1.OrbIbkrClient.from_config([v2.BASE_CONFIG_FILE, p], platform='paper',
                                                  state_dir=d, book_tag='orbv2')
            self.assertEqual((c.client_id, c.port, c.account_id), (54, 4010, 'DUR900001'))
            self.assertIn('orbv4', os.path.basename(c.book_path))
            self.assertFalse(c.allow_live_orders)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_own_file_names_and_tag(self):
        V4.configure_paths('paper')
        self.assertEqual(v1.FILE_TAG, 'ORBv4-IBKR-paper')
        for f in (v1.ACTIVE_TRADES_FILE, v1.BOXES_FILE, v1.DAILY_RISK_FILE):
            self.assertIn('_orbv4_ibkr_paper.json', f)
        self.assertEqual((v1.BOT_TAG, v2.BOT_TAG), ('ORBv4-IBKR', 'ORBv4-IBKR'))
        self.assertEqual(v2.CONFIG_FILE, V4.CONFIG_FILE)
        self.assertIs(v2.OrbV2IbkrBot, V4.OrbV4IbkrBot)
        self.assertIs(v2.shared_account_conflicts, V4.shared_account_conflicts)

    def test_refuses_every_other_bots_account(self):
        self.assertEqual([b for b, _ in V4.shared_account_conflicts('DUR348001', 'paper', ['MNQ', 'MES'])],
                         ['ORB-Botv2-IBKR / ORB-Botv3-IBKR'])
        self.assertEqual([b for b, _ in V4.shared_account_conflicts('DUR342638', 'paper', ['MNQ'])],
                         ['WTA-Bot-IBKR'])
        self.assertEqual([b for b, _ in V4.shared_account_conflicts('DUR347991', 'paper', ['MNQ'])],
                         ['ORB-Bot-IBKR'])
        self.assertEqual(V4.shared_account_conflicts('DUR900001', 'paper', ['MNQ', 'MES']), [])


class Signals(unittest.TestCase):
    def test_asian_range_break_after_0300(self):
        """Range 19:00-03:00 (100..110, crossing midnight), break at 03:30 closing 112 -> LONG, ASIA."""
        s = V4.Settings(load_cfg(sets={('ORBv2', 'UseTrend'): 'false'}))
        bars, t = [], local((2026, 11, 9), 18, 0)
        while t < local((2026, 11, 9), 19, 0):
            bars.append(bar(t, 105, 106, 104, 105)); t += timedelta(minutes=5)
        while t < local((2026, 11, 10), 3, 0):
            bars.append(bar(t, 105, 110, 100, 105)); t += timedelta(minutes=5)
        while t < local((2026, 11, 10), 3, 30):
            bars.append(bar(t, 105, 108, 102, 106)); t += timedelta(minutes=5)
        bars.append(bar(t, 106, 112.5, 105.5, 112, 3000)); t += timedelta(minutes=5)
        bars.append(bar(t, 112, 113, 111, 112))
        df = v2.orbv2_frame(bars, s)
        brk = df[df['new_buy'] | df['new_sell']]
        self.assertEqual(len(brk), 1)
        r = brk.iloc[0]
        self.assertTrue(r['new_buy'])
        self.assertEqual(r['session'], 'ASIA')
        self.assertEqual((r['et'].hour, r['et'].minute), (3, 30))
        self.assertEqual((float(r['stop']), float(r['tp2'])), (100.0, 136.0))   # range low; 2R off 112


if __name__ == '__main__':
    unittest.main()
