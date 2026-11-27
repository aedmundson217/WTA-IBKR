#!/usr/bin/env python3
r"""
ORB-Bot2-Nano-IBKR.py — ORB-Bot2-IBKR (NY ORB) on the E-nano NNQ / NES, ITS OWN account (USER 2026-11-23).

Everything is ORB-Bot2-IBKR.py's (ORB-Bot-IBKR.py + the dollar trail), loaded as a library: 15-min
NY opening range, 1 x ATR14 stop, volume filter, max 2 entries/day, 14:00 last entry, 16:00 flatten,
IBKR server-side dollar TRAIL. What changes:
  * CONFIG  WTA-Bot-IBKR.cfg, ORB-Bot-IBKR.cfg, then ORB-Bot2-Nano-IBKR.cfg (ORB-Bot2-IBKR.cfg is NOT
            read; its MNQ / MES trail lives here at 1/10 for NNQ / NES).
  * OWN ACCOUNT  refuses to start while PaperAccountId is blank (DUR374366 on Gateway 4020).
  * OWN EVERYTHING  clientId 60 paper / 59 live; tag ORB2N-IBKR; trade book ibkr_trades_orb2nano_<acct>.json;
            state *_orb2nano_ibkr_<platform>.json; logs ORB2N-IBKR-<platform>-YYYY-MM-DD.log; reports
            ORB2N-IBKR_reports\. Runs beside ORB-Bot2 without sharing anything.

Usage (bot venv):  ORB-Bot2-Nano-IBKR.py [--paper | --live] [--status | --dry-run | --signals | --once]
"""
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

bot2 = sys.modules.get('orb_bot2_ibkr')
if bot2 is None:
    _spec = importlib.util.spec_from_file_location('orb_bot2_ibkr', os.path.join(HERE, 'ORB-Bot2-IBKR.py'))
    bot2 = importlib.util.module_from_spec(_spec)
    sys.modules['orb_bot2_ibkr'] = bot2
    _spec.loader.exec_module(bot2)
orb, v1 = bot2.orb, bot2.v1

ORB1_CONFIG_FILE = bot2.ORIG_CONFIG_FILE              # ORB-Bot-IBKR.cfg
BOT2_CONFIG_FILE = bot2.CONFIG_FILE                   # ORB-Bot2-IBKR.cfg — NOT read
CONFIG_FILE = os.path.join(HERE, 'ORB-Bot2-Nano-IBKR.cfg')
FILE_PREFIX = BOT_TAG = 'ORB2N-IBKR'
BOOK_TAG = 'orb2nano'
logger = v1.logger

orb.BOT_TAG = v1.BOT_TAG = BOT_TAG                    # read at call time (order tags, report)
v1.REPORT_TITLE = 'ORB-Bot2 Nano IBKR'


def configure_paths(platform):
    v1.configure_paths(platform)
    v1.FILE_TAG = f"{FILE_PREFIX}-{platform}"
    v1.ACTIVE_TRADES_FILE = os.path.join(HERE, f'active_trades_{BOOK_TAG}_ibkr_{platform}.json')
    v1.BOXES_FILE = os.path.join(HERE, f'boxes_{BOOK_TAG}_ibkr_{platform}.json')
    v1.DAILY_RISK_FILE = os.path.join(HERE, f'daily_risk_{BOOK_TAG}_ibkr_{platform}.json')


class DailyFileHandler(v1.DailyFileHandler):
    def _path(self, day):
        return os.path.join(self.directory, f"{FILE_PREFIX}-{v1.PLATFORM}-{day:%Y-%m-%d}.log")


class OrbNanoClient(bot2.OrbIbkrClient2):
    @classmethod
    def from_config(cls, cfg_path, *a, **kw):
        """-> [WTA-Bot-IBKR.cfg, ORB-Bot-IBKR.cfg, ORB-Bot2-Nano-IBKR.cfg], own book, own account."""
        paths = [cfg_path] if isinstance(cfg_path, str) else list(cfg_path)
        own = paths[-1]
        paths = [orb.BASE_CONFIG_FILE, ORB1_CONFIG_FILE, own]
        kw['book_tag'] = BOOK_TAG
        client = super(bot2.OrbIbkrClient2, cls).from_config(paths, *a, **kw)
        if not client.account_id:
            pre = 'Live' if client.platform == 'live' else 'Paper'
            raise ValueError(f"ORB-Bot2-Nano needs its own IBKR {client.platform} account: set [IBKR] "
                             f"{pre}AccountId (and {pre}Port) in {os.path.basename(own)}")
        return client


class OrbNanoBot(bot2.OrbIbkrBot2):
    def report_about(self):
        desc, facts = super().report_about()
        return desc + " <b>Nano:</b> E-nano NNQ / NES on its own account.", facts


# orb.main() looks these names up at call time
orb.configure_paths = configure_paths
orb.DailyFileHandler = DailyFileHandler
orb.OrbIbkrClient = OrbNanoClient
orb.OrbIbkrBot = OrbNanoBot
orb.CONFIG_FILE = CONFIG_FILE


if __name__ == '__main__':
    try:
        sys.exit(orb.main())
    except KeyboardInterrupt:
        logger.info("🛑 Stopped by user — open trades keep their IBKR stop / trail until the next run or the flatten")
        sys.exit(0)
