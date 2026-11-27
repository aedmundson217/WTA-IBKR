#!/usr/bin/env python3
r"""
ORB-Bot2-IBKR.py — ORB-Bot-IBKR.py with a DOLLAR trailing stop (USER 2026-11-12).

Everything is ORB-Bot-IBKR.py's (loaded as a library, not copied): the Pine "MNQ ORB Momentum v2"
signal, 1 x ATR hard stop placed on fill, max 2 entries a day, 16:00 flatten, report, email.
ONLY the trail differs:

  ORB-Bot-IBKR   at +0.5R the stop -> breakeven, then 0.5R behind each M5 bar (stop modified)
  ORB-Bot2-IBKR  at +$arm unrealised profit an IBKR server-side TRAIL $distance behind joins the
                 hard stop's OCA group ([DollarTrail]); no breakeven move, no bar-close trail
                 MNQ $200 / $100  (1 contract = arm at +100 pts, trail 50 pts; USER 2026-11-13, was $400/$150)
                 MES $100 / $50   (1 contract = arm at +20 pts,  trail 10 pts)
  A symbol with no [DollarTrail] entry keeps the bar-close R trail. See dollar_trail.py.

SAME ACCOUNT, SAME BOOK (USER: "reuse Account ID and API key; the 2 bots will not run at the
same time"): WTA-Bot-IBKR.cfg, then ORB-Bot-IBKR.cfg, then ORB-Bot2-IBKR.cfg. Account DUR347991 /
Gateway 4006, clientId 46/45, AI key, trade tag ORB-IBKR, trade book and state files are
ORB-Bot-IBKR's, so either bot picks up the other's open trades. The instance lock is shared:
STOP THE ORIGINAL FIRST: with the same clientId, a second copy cannot connect - it
keeps retrying the Gateway (harmless) until the original stops; the shared instance lock
then stops a second copy that does get in.
Own log / trade log / report: ORB2-IBKR-<platform>-*.log, ORB2-IBKR-<platform>_trade_log_*.csv,
ORB2-IBKR-<platform>_report_*.html.

Usage (bot venv):  ORB-Bot2-IBKR.py [--paper | --live] [--status | --dry-run | --signals [--days N] | --once]
  --signals replays ORB-Bot-IBKR's Pine R trail (the replay is not changed).
"""
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

ORB1_FILE = os.path.join(HERE, 'ORB-Bot-IBKR.py')
orb = sys.modules.get('orb_bot_ibkr')
if orb is None:
    _spec = importlib.util.spec_from_file_location('orb_bot_ibkr', ORB1_FILE)
    orb = importlib.util.module_from_spec(_spec)
    sys.modules['orb_bot_ibkr'] = orb
    _spec.loader.exec_module(orb)
v1 = orb.v1

import dollar_trail as dt  # noqa: E402

ORIG_CONFIG_FILE = orb.CONFIG_FILE                     # ORB-Bot-IBKR.cfg
CONFIG_FILE = os.path.join(HERE, 'ORB-Bot2-IBKR.cfg')
FILE_PREFIX = 'ORB2-IBKR'
logger = v1.logger
dt.logger = logger
v1.REPORT_TITLE = 'ORB-Bot2 IBKR'                      # BOT_TAG stays 'ORB-IBKR': same trades, same book
_orig_configure_paths = orb.configure_paths


def configure_paths(platform):
    _orig_configure_paths(platform)                    # ORB-Bot-IBKR's state files (shared)
    v1.FILE_TAG = f"{FILE_PREFIX}-{platform}"          # own trade log + report names


class DailyFileHandler(v1.DailyFileHandler):
    def _path(self, day):
        return os.path.join(self.directory, f"{FILE_PREFIX}-{v1.PLATFORM}-{day:%Y-%m-%d}.log")


class OrbIbkrClient2(orb.OrbIbkrClient):
    @classmethod
    def from_config(cls, cfg_path, *a, **kw):
        """[WTA-Bot-IBKR.cfg, ORB-Bot2-IBKR.cfg] -> [..., ORB-Bot-IBKR.cfg, ORB-Bot2-IBKR.cfg]."""
        paths = [cfg_path] if isinstance(cfg_path, str) else list(cfg_path)
        if ORIG_CONFIG_FILE not in paths:
            paths.insert(len(paths) - 1, ORIG_CONFIG_FILE)
        return super().from_config(paths, *a, **kw)


class Settings(orb.Settings):
    def __init__(self, cfg):
        super().__init__(cfg)
        self.dollar_trail = dt.parse_rules(cfg, self.symbols)

    def text(self):
        return super().text() + f" | DOLLAR TRAIL {dt.rules_text(self.dollar_trail, self.symbols)}"


class OrbIbkrBot2(dt.DollarTrailMixin, orb.OrbIbkrBot):
    def __init__(self, client, settings, *a, **kw):
        super().__init__(client, settings, *a, **kw)
        logger.info(f"💲 Dollar trail: {dt.rules_text(settings.dollar_trail, settings.symbols)} "
                    f"(hard stop stays working; replaces the 0.5R bar-close trail)")

    def manage_trails(self, sym, name, df):
        if sym in self.s.dollar_trail:
            return                                     # the dollar trail replaces the bar-close trail
        super().manage_trails(sym, name, df)

    def monitor(self):
        super().monitor()                              # books stop / trail fills, re-places dropped stops
        if not self.active:
            return
        open_trades = {t['id']: t for t in self._bot_trades()}
        prices = self.client.pricing(*sorted({st['instrument'] for st in self.active.values()}))
        self.dollar_trail_monitor(open_trades, prices)

    def report_about(self):
        desc, facts = super().report_about()
        desc += (f" <b>ORB-Bot2:</b> the bar-close trail is replaced by a dollar trail — "
                 f"{dt.rules_text(self.s.dollar_trail, self.s.symbols)} (IBKR server-side TRAIL).")
        return desc, facts


# orb.main() looks these names up at call time
orb.configure_paths = configure_paths
orb.DailyFileHandler = DailyFileHandler
orb.OrbIbkrClient = OrbIbkrClient2
orb.Settings = Settings
orb.OrbIbkrBot = OrbIbkrBot2
orb.CONFIG_FILE = CONFIG_FILE


if __name__ == '__main__':
    try:
        sys.exit(orb.main())
    except KeyboardInterrupt:
        logger.info("🛑 Stopped by user — open trades keep their IBKR stop / trail until the next run or the flatten")
        sys.exit(0)
