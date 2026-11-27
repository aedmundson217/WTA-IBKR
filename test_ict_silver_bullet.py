#!/usr/bin/env python3
"""
Offline replay test for ICT-Silver-Bullet.py — NO Gateway, NO orders (DryRun forced).

A FakeClient serves the cached 1-min bars (backtests\\ict\\data) as if live: candles() returns only
bars complete at the fake clock, price() walks each forming bar open -> extreme -> extreme. The bot's
real cycle() runs every 5 s from 09:30 to 11:05 ET for each test day, and the entries it would send
are compared with the backtest's fills for the same days (backtests\\ict\\trades_v0.csv).

    python test_ict_silver_bullet.py [--days N]      (default: the last 60 trading days)
"""
import argparse
import configparser
import importlib.util
import os
import sys
import tempfile
from datetime import datetime, timedelta

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
_spec = importlib.util.spec_from_file_location('ict_sb', os.path.join(HERE, 'ICT-Silver-Bullet.py'))
B = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(B)
v1, ict = B.v1, B.ict
DATA = os.path.join(HERE, 'backtests', 'ict', 'data')
PV = {'MNQ': 2.0, 'MES': 5.0}


class Spec:
    def __init__(self, sym):
        self.pip_size = self.tick_size = self.min_tick = 0.25
        self.local_symbol = sym + 'Z6'


class Quote:
    def __init__(self, px):
        self.bid, self.ask = px, px + 0.25
        self.spread = 0.25


class FakeClient:
    def __init__(self, frames):
        self.frames = frames                     # sym -> df epoch,o,h,l,c,volume
        self.clock = None

    def _now_epoch(self):
        return int(self.clock.astimezone().timestamp())

    def candles(self, name, granularity='M1', count=500):
        df = self.frames[name]
        now = self._now_epoch()
        df = df[df.epoch <= now].tail(count)                 # include the forming bar, flagged incomplete
        return [{'time': datetime.fromtimestamp(int(r.epoch)), 'open': r.o, 'high': r.h, 'low': r.l,
                 'close': r.c, 'volume': r.volume, 'complete': r.epoch + 60 <= now} for r in df.itertuples()]

    def candles_span(self, name, duration, timeout=120.0):
        return self.candles(name, 'M1', 6000)

    def price(self, name):
        df = self.frames[name]
        now = self._now_epoch()
        bar = df[df.epoch <= now].iloc[-1]
        sec = now - int(bar.epoch)
        up = bar.c >= bar.o
        path = [bar.o, bar.l if up else bar.h, bar.h if up else bar.l]
        return Quote(path[min(2, sec // 20)])

    def instrument(self, name):
        return Spec(name)

    def _px(self, name, px):
        return round(px / 0.25) * 0.25

    round_price = _px

    def quote_home_rate(self, name):
        return PV[name]

    def open_trades(self, instrument=None):
        return []

    def is_connected(self):
        return True


class FakeLog:
    def __init__(self):
        self.rows = []

    def append(self, row):
        self.rows.append(row)

    def read(self):
        return self.rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--days', type=int, default=60)
    args = ap.parse_args()
    tmp = tempfile.mkdtemp(prefix='ictsb_test_')
    B.configure_paths('paper')
    v1.ACTIVE_TRADES_FILE = os.path.join(tmp, 'a.json')
    v1.BOXES_FILE = os.path.join(tmp, 'b.json')
    v1.DAILY_RISK_FILE = os.path.join(tmp, 'd.json')

    cfg = configparser.ConfigParser(inline_comment_prefixes=(';', '#'), interpolation=None)
    cfg.read([B.BASE_CONFIG_FILE, B.CONFIG_FILE], encoding='utf-8')
    s = B.Settings(cfg)
    s.dry_run = True
    s.heartbeat_minutes = 0
    names = {sym: s.instrument_map[sym] for sym in s.symbols}

    frames = {}
    for sym in s.symbols:
        f = sorted(p for p in os.listdir(DATA) if p.startswith(f'{sym}_M1_'))[-1]
        frames[names[sym]] = pd.read_csv(os.path.join(DATA, f))[['epoch', 'o', 'h', 'l', 'c', 'volume']]
    client = FakeClient(frames)
    exp = pd.read_csv(os.path.join(HERE, 'backtests', 'ict', 'trades_v0.csv'))

    et_dates = sorted(set(ict.prepare(frames[names['MNQ']]).query('mins >= 570 and mins < 960').date.astype(str)))
    test_days = et_dates[-args.days:]
    got, flat_calls = [], []
    for d in test_days:
        base = datetime.fromisoformat(f"{d} 09:30:00")     # machine local time = ET
        client.clock = base
        log = FakeLog()
        bot = B.IctSilverBulletBot(client, s, now_fn=lambda: client.clock, trade_log=log)
        bot.ensure_connected = lambda: True
        bot.flatten_all = lambda reason: flat_calls.append((d, reason))
        bot.daily_report = lambda: None
        base = datetime.fromisoformat(f"{d} 09:30:00")     # machine local time = ET
        for k in range(0, (95 * 60) // 5):
            client.clock = base + timedelta(seconds=5 * k)
            bot.cycle()
        client.clock = datetime.fromisoformat(f"{d} 16:00:05")
        bot.cycle()
        bot.cycle()                                         # second call must not flatten again
        for r in log.rows:
            got.append({'date': d, 'sym': r['wta_symbol'], 'key': r['box'], 'time_et': r['time_et']})

    got = pd.DataFrame(got, columns=['date', 'sym', 'key', 'time_et'])
    exp = exp[exp.date.isin(test_days)].copy()
    exp['key'] = exp.side + '|' + exp.entry.map(lambda x: f"{x:.2f}") + '|' + exp.stop.map(lambda x: f"{x:.2f}")
    e = set(zip(exp.date, exp.sym, exp.key))
    g = set(zip(got.date, got.sym, got.key))
    print(f"test days {test_days[0]} .. {test_days[-1]} ({len(test_days)})")
    print(f"backtest fills {len(e)} | bot dry-run entries {len(g)} | matched {len(e & g)}")
    for x in sorted(e - g):
        print('  backtest only:', x)
    for x in sorted(g - e):
        print('  bot only     :', x)
    print('flatten calls', len(flat_calls), 'for', len(test_days), 'days')
    ok = (e == g) and len(flat_calls) == len(test_days)
    print('PASS' if ok else 'DIFFERENCES — see above')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
