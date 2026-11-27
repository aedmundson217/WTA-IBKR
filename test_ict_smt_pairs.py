#!/usr/bin/env python3
"""Unit tests for ICT-Silver-Bullet's configurable SMT pairs ([ICT] SMTPairs) and per-contract
tick (E-nano NNQ / NES = 0.5). NO Gateway, NO orders.

    python test_ict_smt_pairs.py
"""
import configparser
import importlib.util
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
_spec = importlib.util.spec_from_file_location('ict_sb', os.path.join(HERE, 'ICT-Silver-Bullet.py'))
B = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(B)
ict = B.ict


def settings(symbols, pairs=None, smt=True):
    cfg = configparser.ConfigParser(inline_comment_prefixes=(';', '#'), interpolation=None)
    cfg.read([B.BASE_CONFIG_FILE, B.CONFIG_FILE], encoding='utf-8')
    cfg.set('Trading', 'SymbolsToTrade', symbols)
    cfg.set('ICT', 'SMT', 'true' if smt else 'false')
    if pairs is None:
        cfg.remove_option('ICT', 'SMTPairs')
    else:
        cfg.set('ICT', 'SMTPairs', pairs)
    return B.Settings(cfg)


class Spec:
    def __init__(self, tick):
        self.min_tick = tick


class Client:
    def __init__(self, ticks):
        self.ticks = ticks

    def instrument(self, name):
        return Spec(self.ticks.get(name))


class ParsePairs(unittest.TestCase):
    def test_pairs_are_symmetric(self):
        self.assertEqual(B.parse_smt_pairs('MNQ:MES, nnq:nes'),
                         {'MNQ': 'MES', 'MES': 'MNQ', 'NNQ': 'NES', 'NES': 'NNQ'})

    def test_separators(self):
        self.assertEqual(B.parse_smt_pairs('"NNQ/NES"'), {'NNQ': 'NES', 'NES': 'NNQ'})
        self.assertEqual(B.parse_smt_pairs(''), {})

    def test_bad(self):
        for bad in ('MNQ', 'MNQ:MNQ', 'MNQ:MES:NNQ', 'MNQ:MES, MNQ:NNQ', ':MES'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                B.parse_smt_pairs(bad)


class SettingsValidation(unittest.TestCase):
    def test_default_is_mnq_mes(self):
        s = settings('MNQ,MES')
        self.assertEqual(s.smt_partner['MNQ'], 'MES')
        self.assertIn('SMT on (MNQ/MES)', s.text())

    def test_nanos(self):
        s = settings('NNQ,NES', 'NNQ:NES')
        self.assertEqual((s.smt_partner['NNQ'], s.smt_partner['NES']), ('NES', 'NNQ'))
        self.assertEqual(s.instrument_map['NNQ'], 'NNQ')                # mapped in WTA-Bot-IBKR.cfg
        self.assertIn('SMT on (NNQ/NES)', s.text())

    def test_all_four(self):
        s = settings('MNQ,MES,NNQ,NES', 'MNQ:MES, NNQ:NES')
        self.assertEqual(s.smt_pairs_text(), 'MNQ/MES, NNQ/NES')

    def test_nanos_without_their_pair_refused(self):
        with self.assertRaisesRegex(ValueError, 'NES has no partner'):
            settings('NNQ,NES')                                         # default MNQ:MES only

    def test_partner_must_be_traded(self):
        with self.assertRaisesRegex(ValueError, "partner NES must also be"):
            settings('NNQ', 'NNQ:NES')

    def test_smt_off_needs_no_pair(self):
        settings('NNQ', smt=False)


class Tick(unittest.TestCase):
    def test_params_for_uses_contract_tick(self):
        p = ict.Params()
        c = Client({'NNQ': 0.5, 'MNQ': 0.25})
        self.assertEqual(B.params_for(c, p, 'NNQ').tick, 0.5)
        self.assertEqual(B.params_for(c, p, 'MNQ').tick, 0.25)
        self.assertEqual(B.params_for(c, p, 'XXX').tick, ict.TICK)      # unknown -> default
        self.assertEqual(p.tick, ict.TICK)                              # shared params untouched

    def test_positional_params_unchanged(self):                         # the backtests call it this way
        self.assertEqual(ict.Params(1.0, 'edge', 'liq', True).tick, 0.25)


if __name__ == '__main__':
    unittest.main(verbosity=2)
