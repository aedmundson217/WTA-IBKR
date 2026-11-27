"""WTA-Bot3: WTA-Bot2 on H1 signals, MES-H1 / MNQ-H1 variants, each on its own account (2026-11-17).
Run on its own (it re-points shared module globals):  python test_wta_bot3.py"""
import configparser
import importlib.util
import os
import re
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
_spec = importlib.util.spec_from_file_location('wta_bot3', os.path.join(HERE, 'WTA-Bot3.py'))
W3 = importlib.util.module_from_spec(_spec)
sys.modules['wta_bot3'] = W3
_spec.loader.exec_module(W3)
v1 = W3.v1

CASES = {'MES-H1': ('MES', 50, 49, 4016, (100.0, 50.0)),     # USER 2026-11-23: DUR374363 on 4016
         'MNQ-H1': ('MNQ', 52, 51, 4012, (200.0, 100.0))}


def layered(key):
    cfg = configparser.ConfigParser(inline_comment_prefixes=(';', '#'))
    cfg.read([W3.BASE_CONFIG_FILE, W3.VARIANT_FILES[key]], encoding='utf-8')
    return cfg


def cfg_copy(key, account):
    """A temp copy of the variant cfg (same file name) with PaperAccountId set."""
    d = tempfile.mkdtemp()
    p = os.path.join(d, os.path.basename(W3.VARIANT_FILES[key]))
    txt = open(W3.VARIANT_FILES[key], encoding='utf-8').read()
    assert re.search(r'(?m)^PaperAccountId *=', txt)
    open(p, 'w', encoding='utf-8').write(re.sub(r'(?m)^PaperAccountId *=.*$', f'PaperAccountId = {account}', txt))
    return d, p


class Variants(unittest.TestCase):
    def test_variant_from_the_cfg_name(self):
        self.assertEqual(W3.variant_of(r'C:\x\WTA-Bot3-MES-H1.cfg'), 'MES-H1')
        self.assertEqual(W3.variant_of('wta-bot3-mnq-h1.cfg'), 'MNQ-H1')
        for bad in ('', 'WTA-Bot2-IBKR.cfg', 'WTA-Bot-IBKR.cfg'):
            with self.assertRaises(ValueError):
                W3.variant_of(bad)

    def test_settings_per_variant(self):
        for key, (sym, *_ , rule) in CASES.items():
            W3.set_variant(key)
            s = W3.Settings(layered(key))
            self.assertEqual(s.symbols, [sym], key)
            self.assertEqual((s.granularity, s.candle_count), ('H1', 576), key)
            self.assertEqual(s.dollar_trail, {sym: rule}, key)
            self.assertEqual(s.ai_key, f'02171972-WTA-BOT3-{key}')
            self.assertEqual((s.entry_start, s.no_new_entries_after, s.flatten_at), ((9, 30), (15, 45), (16, 15)))
            self.assertEqual(s.adx_mode, 'gate')
            self.assertTrue(s.report_dir.endswith('WTA3-IBKR_reports'))

    def test_blank_account_refused(self):
        for key in CASES:
            d, p = cfg_copy(key, '')
            try:
                with self.assertRaises(ValueError) as e:
                    W3.IbkrClient3.from_config(p, platform='paper', state_dir=d)
                self.assertIn('needs its own IBKR paper account', str(e.exception))
            finally:
                shutil.rmtree(d, ignore_errors=True)

    def test_nano_m5_variant(self):
        # USER 2026-11-23: NNQ / NES on M5, DUR374365 on 4018, trails + cap at 1/10
        W3.set_variant('NANO-M5')
        cfg = layered('NANO-M5')
        s = W3.Settings(cfg)
        self.assertEqual((s.symbols, s.granularity), (['NNQ', 'NES'], 'M5'))
        self.assertEqual(s.dollar_trail, {'NNQ': (20.0, 10.0), 'NES': (10.0, 5.0)})
        self.assertEqual(s.risk_caps, {'NNQ': 50.0})
        self.assertEqual((cfg.get('IBKR', 'PaperAccountId'), cfg.getint('IBKR', 'PaperPort'),
                          cfg.getint('IBKR', 'PaperClientId')), ('DUR374365', 4018, 58))
        self.assertEqual(W3.BOOK_TAG, 'wta3_nano_m5')

    def test_own_ids_port_book_files_and_tag(self):
        for key, (sym, paper_id, live_id, port, _) in CASES.items():
            d, p = cfg_copy(key, 'DUR900001')
            try:
                c = W3.IbkrClient3.from_config(p, platform='paper', state_dir=d)
                self.assertEqual((c.client_id, c.port, c.account_id), (paper_id, port, 'DUR900001'), key)
                self.assertFalse(c.allow_live_orders)
                tag = f"wta3_{sym.lower()}_h1"
                self.assertIn(tag, os.path.basename(c.book_path))
                self.assertFalse(c.config.has_option('DollarTrail', 'MNQ' if sym == 'MES' else 'MES'))
                W3.configure_paths('paper')
                self.assertEqual(v1.FILE_TAG, f'WTA3-{key}-IBKR-paper')
                for f in (v1.ACTIVE_TRADES_FILE, v1.BOXES_FILE, v1.DAILY_RISK_FILE):
                    self.assertIn(f'_{tag}_ibkr_paper.json', f)
                self.assertEqual(v1.BOT_TAG, f'WTA3-{key}-IBKR')
                live = W3.IbkrClient3.__mro__[1].from_config([W3.BASE_CONFIG_FILE, p], platform='live', state_dir=d)
                self.assertEqual(live.client_id, live_id)
            finally:
                shutil.rmtree(d, ignore_errors=True)

    def test_refuses_every_other_bots_account(self):
        hits = lambda acct, syms: [b for b, _ in W3.shared_account_conflicts(  # noqa: E731
            acct, 'paper', syms, W3.VARIANT_FILES['MES-H1'])]
        self.assertEqual(hits('DUR342638', ['MES']), ['WTA-Bot-IBKR / WTA-Bot2-IBKR'])
        self.assertEqual(hits('DUR344341', ['MES']), ['Supertrend-Bot-IBKR / Supertrend-Bot2-IBKR'])
        self.assertEqual(hits('DUR347991', ['MES']), ['ORB-Bot-IBKR / ORB-Bot2-IBKR'])
        self.assertEqual(hits('DUR348001', ['MES']), ['ORB-Botv2-IBKR / ORB-Botv3-IBKR'])
        self.assertEqual(hits('DUR900001', ['MES']), [])     # blank ORBv4 / WTA3 cfgs hold no account
        with self.assertRaises(ValueError) as e:
            d, p = cfg_copy('MES-H1', 'DUR342638')
            try:
                W3.IbkrClient3.from_config(p, platform='paper', state_dir=d)
            finally:
                shutil.rmtree(d, ignore_errors=True)
        self.assertIn('Refusing to start', str(e.exception))

    def test_main_wiring(self):
        self.assertIs(v1.IbkrClient, W3.IbkrClient3)
        self.assertIs(v1.WtaIbkrBot, W3.WtaBot3)
        self.assertIs(v1.Settings, W3.Settings)
        self.assertIs(v1.configure_paths, W3.configure_paths)
        self.assertEqual(v1.CONFIG_FILE, '')                 # --config must name the variant
        self.assertTrue(issubclass(W3.WtaBot3, W3.bot2.WtaIbkrBot2))


if __name__ == '__main__':
    unittest.main()
