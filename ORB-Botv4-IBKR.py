#!/usr/bin/env python3
"""
ORB-Botv4-IBKR.py — ORB-Botv3-IBKR on the ASIAN session only (USER 2026-11-17).

Everything is ORB-Botv3-IBKR.py's, which is ORB-Botv2-IBKR.py plus the dollar trail. Both are
loaded as libraries, not copied: the v2 range-stop breakout, EMA288 trend filter, TP2 target,
16:15 flatten, and the IBKR server-side dollar TRAIL (MNQ $400/$150, MES $100/$50).
What v4 changes:
  * CONFIG  WTA-Bot-IBKR.cfg, then ORB-Botv4-IBKR.cfg, and NOT ORB-Botv2-IBKR.cfg, so the NY and
            London sessions are not inherited. ORB-Botv4-IBKR.cfg sets Session.ASIA = 19:00 03:00
            08:00 (ORB_Botv2 OANDA's session) and every other ORB setting.
  * OWN ACCOUNT  It refuses to start while [IBKR] PaperAccountId (or LiveAccountId) is blank, and
            refuses an account WTA / Supertrend / ORB / ORBv2-v3 use, unless AllowSharedAccount.
  * OWN EVERYTHING  clientId 54 paper / 53 live; tag ORBv4-IBKR; trade book
            ibkr_trades_orbv4_<account>.json; state *_orbv4_ibkr_<platform>.json; logs
            ORBv4-IBKR-<platform>-YYYY-MM-DD.log; trade log ORBv4-IBKR-<platform>_trade_log_*.csv;
            reports in ORBv4-IBKR_reports\\. Runs at the same time as ORB-Botv3 without sharing anything.

Backtest (backtests\\backtest_orb_sessions.py, 2026-06-16..11-17, 1 contract, dollar trail on
5-min bars, no margin modelled): ASIA +$4,951 / 144 trades vs ORB-Botv3 NY+LDN +$1,815.
Paper first. Asian entries (03:00-08:00 ET) fall in IBKR's overnight-margin hours.

Usage (bot venv):  ORB-Botv4-IBKR.py [--paper | --live] [--status | --dry-run | --signals [--days N] | --once]
"""
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

V3_FILE = os.path.join(HERE, 'ORB-Botv3-IBKR.py')
v3 = sys.modules.get('orb_botv3_ibkr')
if v3 is None:
    _spec = importlib.util.spec_from_file_location('orb_botv3_ibkr', V3_FILE)
    v3 = importlib.util.module_from_spec(_spec)
    sys.modules['orb_botv3_ibkr'] = v3
    _spec.loader.exec_module(v3)
v2, orb1, v1 = v3.v2, v3.orb1, v3.v1

V2_CONFIG_FILE = v3.ORIG_CONFIG_FILE                   # ORB-Botv2-IBKR.cfg — NOT read by v4
CONFIG_FILE = os.path.join(HERE, 'ORB-Botv4-IBKR.cfg')
FILE_PREFIX = 'ORBv4-IBKR'
BOT_TAG = 'ORBv4-IBKR'
BOOK_TAG = 'orbv4'
logger = v1.logger

# v1 / v2 read these module globals at call time
v1.BOT_TAG = v2.BOT_TAG = BOT_TAG
v1.REPORT_TITLE = 'ORB-Botv4 IBKR'


def configure_paths(platform):
    """v1's per-platform names, re-pointed at ORB-Botv4's own files (nothing shared with v2/v3)."""
    v1.configure_paths(platform)
    v1.FILE_TAG = f"{FILE_PREFIX}-{platform}"
    v1.ACTIVE_TRADES_FILE = os.path.join(HERE, f'active_trades_{BOOK_TAG}_ibkr_{platform}.json')
    v1.BOXES_FILE = os.path.join(HERE, f'boxes_{BOOK_TAG}_ibkr_{platform}.json')
    v1.DAILY_RISK_FILE = os.path.join(HERE, f'daily_risk_{BOOK_TAG}_ibkr_{platform}.json')


class DailyFileHandler(v1.DailyFileHandler):
    def _path(self, day):
        return os.path.join(self.directory, f"{FILE_PREFIX}-{v1.PLATFORM}-{day:%Y-%m-%d}.log")


class OrbIbkrClient4(v3.OrbIbkrClient3):
    @classmethod
    def from_config(cls, cfg_path, *a, **kw):
        """[WTA-Bot-IBKR.cfg, ORB-Botv4-IBKR.cfg] as given: skips ORB-Botv3's insertion of
        ORB-Botv2-IBKR.cfg (its NY / LDN sessions) and uses ORB-Botv4's own trade book."""
        paths = [cfg_path] if isinstance(cfg_path, str) else list(cfg_path)
        paths = [p for p in paths if os.path.abspath(p) != os.path.abspath(V2_CONFIG_FILE)]
        kw['book_tag'] = BOOK_TAG
        client = super(v3.OrbIbkrClient3, cls).from_config(paths, *a, **kw)
        if not client.account_id:
            pre = 'Live' if client.platform == 'live' else 'Paper'
            raise ValueError(f"ORB-Botv4 needs its own IBKR {client.platform} account: set [IBKR] "
                             f"{pre}AccountId (and {pre}Port for its Gateway) in ORB-Botv4-IBKR.cfg")
        return client


# Every other IBKR bot's layered cfg (the "2/v3" wrappers share their original's account)
OTHER_BOTS = tuple(v2.OTHER_BOTS) + (
    ('ORB-Botv2-IBKR / ORB-Botv3-IBKR', (v2.BASE_CONFIG_FILE, V2_CONFIG_FILE)),
    ('WTA-Bot3 MES-H1', (v2.BASE_CONFIG_FILE, os.path.join(HERE, 'WTA-Bot3-MES-H1.cfg'))),
    ('WTA-Bot3 MNQ-H1', (v2.BASE_CONFIG_FILE, os.path.join(HERE, 'WTA-Bot3-MNQ-H1.cfg'))),
)
_orig_conflicts = v2.shared_account_conflicts


def _layered_account(paths, platform):
    cfg = v2.configparser.ConfigParser(inline_comment_prefixes=(';', '#'), interpolation=None)
    cfg.read([p for p in paths if os.path.isfile(p)], encoding='utf-8')
    pre = 'Live' if platform == 'live' else 'Paper'
    return (cfg.get('IBKR', f'{pre}AccountId', fallback='') or '').strip().strip('"\'').strip()


def shared_account_conflicts(account, platform, symbols, bots=OTHER_BOTS):
    """v2's check, skipping a bot whose cfg blanks its account on purpose (a WTA-Bot3 variant
    before its account exists): it cannot start, so it holds no account."""
    bots = [b for b in bots if os.path.isfile(b[1][-1]) and _layered_account(b[1], platform)]
    return _orig_conflicts(account, platform, symbols, bots=bots)


class Settings(v3.Settings):
    def text(self):
        return 'ORBv4 (ASIA) ' + super().text()


class OrbV4IbkrBot(v3.OrbV3IbkrBot):
    def report_about(self):
        desc, facts = super().report_about()
        desc += f" <b>ORB-Botv4:</b> ORB-Botv3 on its own account, session {self.s.session_text()} ET only."
        return desc, facts


# v2.main() looks these names up at call time
v2.CONFIG_FILE = CONFIG_FILE
v2.configure_paths = configure_paths
v2.DailyFileHandler = DailyFileHandler
v2.shared_account_conflicts = shared_account_conflicts
orb1.OrbIbkrClient = OrbIbkrClient4
v2.Settings = Settings
v2.OrbV2IbkrBot = OrbV4IbkrBot


if __name__ == '__main__':
    try:
        sys.exit(v2.main())
    except KeyboardInterrupt:
        logger.info("🛑 Stopped by user — open trades keep their IBKR stop / TP2 / trail until the next run or the flatten")
        sys.exit(0)
