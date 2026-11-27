#!/usr/bin/env python3
r"""
ORB-Botv3-Nano-IBKR.py — ORB-Botv3-IBKR (London + NY ORB) on the E-nano NNQ / NES, ITS OWN account
(USER 2026-11-23).

Everything is ORB-Botv3-IBKR.py's (ORB-Botv2-IBKR.py + the dollar trail), loaded as a library: the
LDN 03:00-04:00 and NY 09:30-10:00 range breaks, range stop, EMA288 trend, TP2, 16:15 flatten,
MaxRiskUsd cap, IBKR server-side dollar TRAIL. What changes:
  * CONFIG  WTA-Bot-IBKR.cfg, ORB-Botv2-IBKR.cfg (sessions + ORB rules), then ORB-Botv3-Nano-IBKR.cfg
            (ORB-Botv3-IBKR.cfg is NOT read; its trail and $700 cap live here at 1/10 for NNQ / NES).
  * OWN ACCOUNT  refuses to start while PaperAccountId is blank (DUR385470 on Gateway 4022).
  * OWN EVERYTHING  clientId 62 paper / 61 live; tag ORBv3N-IBKR; trade book ibkr_trades_orbv3nano_<acct>.json;
            state *_orbv3nano_ibkr_<platform>.json; logs ORBv3N-IBKR-<platform>-YYYY-MM-DD.log;
            reports ORBv3N-IBKR_reports\. Runs beside ORB-Botv3 / v4 without sharing anything.

Usage (bot venv):  ORB-Botv3-Nano-IBKR.py [--paper | --live] [--status | --dry-run | --signals | --once]
"""
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

v3 = sys.modules.get('orb_botv3_ibkr')
if v3 is None:
    _spec = importlib.util.spec_from_file_location('orb_botv3_ibkr', os.path.join(HERE, 'ORB-Botv3-IBKR.py'))
    v3 = importlib.util.module_from_spec(_spec)
    sys.modules['orb_botv3_ibkr'] = v3
    _spec.loader.exec_module(v3)
v2, orb1, v1 = v3.v2, v3.orb1, v3.v1

V2_CONFIG_FILE = v3.ORIG_CONFIG_FILE                   # ORB-Botv2-IBKR.cfg — sessions, read
CONFIG_FILE = os.path.join(HERE, 'ORB-Botv3-Nano-IBKR.cfg')
FILE_PREFIX = BOT_TAG = 'ORBv3N-IBKR'
BOOK_TAG = 'orbv3nano'
logger = v1.logger

v1.BOT_TAG = v2.BOT_TAG = BOT_TAG                      # read at call time (order tags, report)
v1.REPORT_TITLE = 'ORB-Botv3 Nano IBKR'


def configure_paths(platform):
    v1.configure_paths(platform)
    v1.FILE_TAG = f"{FILE_PREFIX}-{platform}"
    v1.ACTIVE_TRADES_FILE = os.path.join(HERE, f'active_trades_{BOOK_TAG}_ibkr_{platform}.json')
    v1.BOXES_FILE = os.path.join(HERE, f'boxes_{BOOK_TAG}_ibkr_{platform}.json')
    v1.DAILY_RISK_FILE = os.path.join(HERE, f'daily_risk_{BOOK_TAG}_ibkr_{platform}.json')


class DailyFileHandler(v1.DailyFileHandler):
    def _path(self, day):
        return os.path.join(self.directory, f"{FILE_PREFIX}-{v1.PLATFORM}-{day:%Y-%m-%d}.log")


class OrbV3NanoClient(v3.OrbIbkrClient3):
    @classmethod
    def from_config(cls, cfg_path, *a, **kw):
        """-> [WTA-Bot-IBKR.cfg, ORB-Botv2-IBKR.cfg, ORB-Botv3-Nano-IBKR.cfg], own book, own account."""
        paths = [cfg_path] if isinstance(cfg_path, str) else list(cfg_path)
        own = paths[-1]
        paths = [v2.BASE_CONFIG_FILE, V2_CONFIG_FILE, own]
        kw['book_tag'] = BOOK_TAG
        client = super(v3.OrbIbkrClient3, cls).from_config(paths, *a, **kw)
        if not client.account_id:
            pre = 'Live' if client.platform == 'live' else 'Paper'
            raise ValueError(f"ORB-Botv3-Nano needs its own IBKR {client.platform} account: set [IBKR] "
                             f"{pre}AccountId (and {pre}Port) in {os.path.basename(own)}")
        return client


class Settings(v3.Settings):
    def text(self):
        return 'NANO ' + super().text()


class OrbV3NanoBot(v3.OrbV3IbkrBot):
    def report_about(self):
        desc, facts = super().report_about()
        return desc + " <b>Nano:</b> ORB-Botv3 on the E-nano NNQ / NES, its own account.", facts


# v2.main() looks these names up at call time
v2.CONFIG_FILE = CONFIG_FILE
v2.configure_paths = configure_paths
v2.DailyFileHandler = DailyFileHandler
orb1.OrbIbkrClient = OrbV3NanoClient
v2.Settings = Settings
v2.OrbV2IbkrBot = OrbV3NanoBot


if __name__ == '__main__':
    try:
        sys.exit(v2.main())
    except KeyboardInterrupt:
        logger.info("🛑 Stopped by user — open trades keep their IBKR stop / TP2 / trail until the next run or the flatten")
        sys.exit(0)
