#!/usr/bin/env python3
r"""
WTA-Bot3.py — WTA-Bot2-IBKR on 1-HOUR signals, one contract per bot, each on ITS OWN account
(USER 2026-11-17). One file, two configs:

  WTA-Bot3-MES-H1.cfg   MES only   clientId 50 paper / 49 live   Gateway 4014 (placeholder)
  WTA-Bot3-MNQ-H1.cfg   MNQ only   clientId 52 paper / 51 live   Gateway 4012 (placeholder)

Everything is WTA-Bot2-IBKR.py's, which is WTA-Bot-IBKR.py plus the dollar trail. Both are loaded
as libraries, not copied: the WTA signals, gates, ADX, sizing, hard stop + TP2 OCA bracket, flips,
09:30-15:45 entries, 16:15 flatten, report and email. Signals run on H1 bars ([Signals] Granularity
= H1). Exits are still IBKR-side and follow price: the hard stop, TP2, and the dollar TRAIL
(MNQ $200/$100, MES $100/$50) armed from live bid/ask every monitor cycle.

CONFIG  WTA-Bot-IBKR.cfg, then the variant cfg (WTA-Bot2-IBKR.cfg is NOT read; each variant
        carries its own [DollarTrail]). Pass the variant with --config (the .bat files do).
OWN ACCOUNT  It refuses to start while [IBKR] PaperAccountId (or LiveAccountId) is blank, and
        refuses an account any other IBKR bot uses (WTA, Supertrend, ORB, ORBv2/v3, ORBv4, the
        other WTA-Bot3 variant) unless [IBKR] AllowSharedAccount = true.
OWN EVERYTHING  per variant: trade tag WTA3-<SYM>-H1-IBKR; trade book ibkr_trades_wta3_<sym>_h1_<acct>.json;
        state *_wta3_<sym>_h1_ibkr_<platform>.json; logs WTA3-<SYM>-H1-IBKR-<platform>-YYYY-MM-DD.log;
        trade log / report WTA3-<SYM>-H1-IBKR-<platform>_*; reports in WTA3-IBKR_reports\.

Backtest (backtests\backtest_wta_tf_m5exits.py, 2026-06-17..11-17, 1 contract, $ trail on 5-min
bars): H1 MES +$864 / 31 trades, H1 MNQ -$1,710 / 22 trades. Paper only.

Usage (bot venv):  WTA-Bot3.py --config WTA-Bot3-MES-H1.cfg [--paper | --live] [--once | --status | --dry-run]
"""
import configparser
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

BOT2_FILE = os.path.join(HERE, 'WTA-Bot2-IBKR.py')
bot2 = sys.modules.get('wta_bot2_ibkr')
if bot2 is None:
    _spec = importlib.util.spec_from_file_location('wta_bot2_ibkr', BOT2_FILE)
    bot2 = importlib.util.module_from_spec(_spec)
    sys.modules['wta_bot2_ibkr'] = bot2
    _spec.loader.exec_module(bot2)
v1 = bot2.v1
from ibkr_adapter import IbkrClient  # noqa: E402

BASE_CONFIG_FILE = bot2.BASE_CONFIG_FILE                 # WTA-Bot-IBKR.cfg
VARIANT_FILES = {'MES-H1': os.path.join(HERE, 'WTA-Bot3-MES-H1.cfg'),
                 'MNQ-H1': os.path.join(HERE, 'WTA-Bot3-MNQ-H1.cfg'),
                 # USER 2026-11-23: WTA on 5-min signals, E-nano NNQ / NES, own account DUR374365 / 4018
                 'NANO-M5': os.path.join(HERE, 'WTA-Bot3-NANO-M5.cfg')}
logger = v1.logger

# Every other IBKR bot, by its LAYERED cfg (the "2/v3" wrappers share their original's account)
OTHER_BOTS = (
    ('WTA-Bot-IBKR / WTA-Bot2-IBKR', ('WTA-Bot-IBKR.cfg',)),
    ('Supertrend-Bot-IBKR / Supertrend-Bot2-IBKR', ('WTA-Bot-IBKR.cfg', 'Supertrend-Bot-IBKR.cfg')),
    ('ORB-Bot-IBKR / ORB-Bot2-IBKR', ('WTA-Bot-IBKR.cfg', 'ORB-Bot-IBKR.cfg')),
    ('ORB-Botv2-IBKR / ORB-Botv3-IBKR', ('WTA-Bot-IBKR.cfg', 'ORB-Botv2-IBKR.cfg')),
    ('ORB-Botv4-IBKR', ('WTA-Bot-IBKR.cfg', 'ORB-Botv4-IBKR.cfg')),
    ('WTA-Bot3 MES-H1', ('WTA-Bot-IBKR.cfg', 'WTA-Bot3-MES-H1.cfg')),
    ('WTA-Bot3 MNQ-H1', ('WTA-Bot-IBKR.cfg', 'WTA-Bot3-MNQ-H1.cfg')),
    ('WTA-Bot3 NANO-M5', ('WTA-Bot-IBKR.cfg', 'WTA-Bot3-NANO-M5.cfg')),
    ('ICT-Silver-Bullet', ('WTA-Bot-IBKR.cfg', 'ICT-Silver-Bullet.cfg')),
    ('ORB-Bot2-Nano-IBKR', ('WTA-Bot-IBKR.cfg', 'ORB-Bot-IBKR.cfg', 'ORB-Bot2-Nano-IBKR.cfg')),
    ('ORB-Botv3-Nano-IBKR', ('WTA-Bot-IBKR.cfg', 'ORB-Botv2-IBKR.cfg', 'ORB-Botv3-Nano-IBKR.cfg')),
    ('ICT-Silver-Bullet-Nano', ('WTA-Bot-IBKR.cfg', 'ICT-Silver-Bullet-Nano.cfg')),
)

VARIANT = None          # 'MES-H1' / 'MNQ-H1', set when the cfg is read
FILE_PREFIX = BOT_TAG = BOOK_TAG = ''


def _unq(v):
    return (v or '').strip().strip('"\'').strip()


def variant_of(path):
    """'...\\WTA-Bot3-MES-H1.cfg' -> 'MES-H1' (ValueError for anything else)."""
    name = os.path.splitext(os.path.basename(str(path)))[0]
    for key, p in VARIANT_FILES.items():
        if os.path.basename(p).lower() == os.path.basename(str(path)).lower():
            return key
    raise ValueError(f"WTA-Bot3 needs --config "
                     f"{' / '.join(os.path.basename(p) for p in VARIANT_FILES.values())} (got {name!r})")


def set_variant(key):
    global VARIANT, FILE_PREFIX, BOT_TAG, BOOK_TAG
    VARIANT = key
    FILE_PREFIX = f"WTA3-{key}-IBKR"                     # WTA3-MES-H1-IBKR
    BOT_TAG = FILE_PREFIX
    BOOK_TAG = f"wta3_{key.lower().replace('-', '_')}"   # wta3_mes_h1
    v1.BOT_TAG = BOT_TAG                                 # v1 reads these globals at call time
    v1.REPORT_TITLE = f"WTA-Bot3 {key.replace('-', ' ')} IBKR"


def shared_account_conflicts(account, platform, symbols, own_cfg, bots=OTHER_BOTS, directory=HERE):
    """[(bot, [contracts])] this bot would share on the same IBKR account. WTA-Bot-IBKR.cfg sets
    an account, so a blank layered account means that bot's cfg blanks it on purpose (ORB-Botv4,
    the WTA-Bot3 variants before their account exists): it cannot start, so it is skipped."""
    out = []
    pre = 'Live' if platform == 'live' else 'Paper'
    for bot, files in bots:
        paths = [os.path.join(directory, f) for f in files]
        if os.path.basename(paths[-1]).lower() == os.path.basename(own_cfg).lower() or not os.path.isfile(paths[-1]):
            continue
        cfg = configparser.ConfigParser(inline_comment_prefixes=(';', '#'), interpolation=None)
        cfg.read(paths, encoding='utf-8')
        other = _unq(cfg.get('IBKR', f'{pre}AccountId', fallback=''))
        syms = {s.strip().upper() for s in
                _unq(cfg.get('Trading', 'SymbolsToTrade', fallback=v1.DEFAULT_SYMBOLS)).split(',') if s.strip()}
        if not other or (account and other != account):
            continue
        both = sorted(syms & {s.upper() for s in symbols})
        if both:
            out.append((bot, both))
    return out


class IbkrClient3(IbkrClient):
    @classmethod
    def from_config(cls, cfg_path, platform=None, state_dir=None, book_tag=''):
        """--config <variant cfg> -> [WTA-Bot-IBKR.cfg, <variant cfg>], own book, own account."""
        paths = [cfg_path] if isinstance(cfg_path, str) else list(cfg_path)
        own = paths[-1]
        set_variant(variant_of(own))
        paths = [BASE_CONFIG_FILE, own]
        client = super().from_config(paths, platform=platform, state_dir=state_dir, book_tag=BOOK_TAG)
        pre = 'Live' if client.platform == 'live' else 'Paper'
        if not client.account_id:
            raise ValueError(f"WTA-Bot3 {VARIANT} needs its own IBKR {client.platform} account: set [IBKR] "
                             f"{pre}AccountId (and {pre}Port for its Gateway) in {os.path.basename(own)}")
        cfg = client.config
        syms = [s.strip().upper() for s in _unq(cfg.get('Trading', 'SymbolsToTrade', fallback='')).split(',')
                if s.strip()]
        shared = shared_account_conflicts(client.account_id, client.platform, syms, own)
        if shared:
            who = '; '.join(f"{b} ({', '.join(s)})" for b, s in shared)
            msg = (f"account {client.account_id} is also used by {who}. IBKR nets each contract into one "
                   f"position, so the bots would block each other.")
            if not cfg.getboolean('IBKR', 'AllowSharedAccount', fallback=False):
                raise ValueError(f"{msg} Give WTA-Bot3 {VARIANT} its own account in {os.path.basename(own)} "
                                 f"(or set [IBKR] AllowSharedAccount = true). Refusing to start.")
            logger.warning(f"⚠️ SHARED ACCOUNT (AllowSharedAccount = true): {msg}")
        return client


def configure_paths(platform):
    """v1's per-platform names, re-pointed at this variant's own files (nothing shared)."""
    bot2._orig_configure_paths(platform)                 # WTA-Bot-IBKR's: sets PLATFORM
    v1.FILE_TAG = f"{FILE_PREFIX}-{platform}"
    v1.ACTIVE_TRADES_FILE = os.path.join(HERE, f'active_trades_{BOOK_TAG}_ibkr_{platform}.json')
    v1.BOXES_FILE = os.path.join(HERE, f'boxes_{BOOK_TAG}_ibkr_{platform}.json')
    v1.DAILY_RISK_FILE = os.path.join(HERE, f'daily_risk_{BOOK_TAG}_ibkr_{platform}.json')


class DailyFileHandler(bot2.DailyFileHandler):
    def _path(self, day):
        return os.path.join(self.directory, f"{FILE_PREFIX}-{v1.PLATFORM}-{day:%Y-%m-%d}.log")


class Settings(bot2.Settings):
    def __init__(self, cfg):
        super().__init__(cfg)
        want = VARIANT.rsplit('-', 1)[-1] if VARIANT else 'H1'     # MES-H1 -> H1, NANO-M5 -> M5
        if self.granularity != want:
            logger.warning(f"⚠️ WTA-Bot3 {VARIANT}: [Signals] Granularity is {self.granularity}, not {want}")


class WtaBot3(bot2.WtaIbkrBot2):
    def __init__(self, client, settings, *a, **kw):
        super().__init__(client, settings, *a, **kw)
        logger.info(f"🕐 WTA-Bot3 {VARIANT}: {settings.symbols} on {settings.granularity} signals, own account "
                    f"{client.account_id}, tag {BOT_TAG}")


# v1.main() looks these names up at call time
v1.IbkrClient = IbkrClient3
v1.configure_paths = configure_paths
v1.DailyFileHandler = DailyFileHandler
v1.Settings = Settings
v1.WtaIbkrBot = WtaBot3
v1.CONFIG_FILE = ''                                 # no default: --config must name the variant (the .bat files do)


if __name__ == '__main__':
    try:
        sys.exit(v1.main())
    except KeyboardInterrupt:
        logger.info("🛑 Stopped by user — open trades keep their IBKR-side stops / TP / trail")
        sys.exit(0)
