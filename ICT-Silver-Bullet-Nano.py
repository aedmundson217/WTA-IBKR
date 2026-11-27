#!/usr/bin/env python3
r"""
ICT-Silver-Bullet-Nano.py — ICT-Silver-Bullet on the E-nano NNQ / NES (SMT pair NNQ:NES), ITS OWN
account (USER 2026-11-23).

Everything is ICT-Silver-Bullet.py's, loaded as a library: Silver Bullet + SMT, 1-min bars, entries
09:30-11:00, 16:00 flatten. What changes:
  * CONFIG  WTA-Bot-IBKR.cfg, then ICT-Silver-Bullet-Nano.cfg (the full ICT section, NNQ / NES).
  * OWN ACCOUNT  DUR386924 on Gateway 4024; refuses a blank account (ICT's own check).
  * OWN EVERYTHING  clientId 64 paper / 63 live; tag ICT-SBN-IBKR; trade book ibkr_trades_ictsbnano_<acct>.json;
            state *_ictsbnano_ibkr_<platform>.json; logs ICT-SBN-IBKR-<platform>-YYYY-MM-DD.log;
            reports ICT-SBN-IBKR_reports\. Runs beside ICT-Silver-Bullet without sharing anything.

Usage (bot venv):  ICT-Silver-Bullet-Nano.py [--paper] [--status | --dry-run | --signals | --once]
"""
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

ict = sys.modules.get('ict_silver_bullet')
if ict is None:
    _spec = importlib.util.spec_from_file_location('ict_silver_bullet', os.path.join(HERE, 'ICT-Silver-Bullet.py'))
    ict = importlib.util.module_from_spec(_spec)
    sys.modules['ict_silver_bullet'] = ict
    _spec.loader.exec_module(ict)
v1 = ict.v1

CONFIG_FILE = os.path.join(HERE, 'ICT-Silver-Bullet-Nano.cfg')
FILE_PREFIX = BOT_TAG = 'ICT-SBN-IBKR'
BOOK_TAG = 'ictsbnano'
logger = v1.logger

ict.BOT_TAG = v1.BOT_TAG = BOT_TAG                     # read at call time (order tags, report)
v1.REPORT_TITLE = 'ICT Silver Bullet Nano IBKR'


def configure_paths(platform):
    v1.configure_paths(platform)
    v1.FILE_TAG = f"{FILE_PREFIX}-{platform}"
    v1.ACTIVE_TRADES_FILE = os.path.join(HERE, f'active_trades_{BOOK_TAG}_ibkr_{platform}.json')
    v1.BOXES_FILE = os.path.join(HERE, f'boxes_{BOOK_TAG}_ibkr_{platform}.json')
    v1.DAILY_RISK_FILE = os.path.join(HERE, f'daily_risk_{BOOK_TAG}_ibkr_{platform}.json')


class DailyFileHandler(v1.DailyFileHandler):
    def _path(self, day):
        return os.path.join(self.directory, f"{FILE_PREFIX}-{v1.PLATFORM}-{day:%Y-%m-%d}.log")


class IctNanoClient(ict.IctClient):
    @classmethod
    def from_config(cls, cfg_path, *a, **kw):
        kw['book_tag'] = BOOK_TAG                      # ICT's main passes 'ictsb'
        return super().from_config(cfg_path, *a, **kw)


# ict.main() looks these names up at call time
ict.CONFIG_FILE = CONFIG_FILE
ict.configure_paths = configure_paths
ict.DailyFileHandler = DailyFileHandler
ict.IctClient = IctNanoClient


if __name__ == '__main__':
    try:
        sys.exit(ict.main())
    except KeyboardInterrupt:
        logger.info("🛑 Stopped by user — open trades keep their IBKR stop / target until the next run or the flatten")
        sys.exit(0)
