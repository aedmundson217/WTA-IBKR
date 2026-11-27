#!/usr/bin/env python3
r"""
ORB-Botv3-IBKR.py — ORB-Botv2-IBKR.py with a DOLLAR trailing stop (USER 2026-11-12).

Everything is ORB-Botv2-IBKR.py's (loaded as a library, not copied): the NY 09:30-10:00 range,
first break, EMA288 trend filter, range stop + TP2 OCA bracket placed on fill, 16:15 flatten,
report, email. ONLY the trail differs:

  ORB-Botv2-IBKR  at +0.5R the stop -> breakeven, then 0.5R behind each M5 bar (stop modified)
  ORB-Botv3-IBKR  at +$arm unrealised profit an IBKR server-side TRAIL $distance behind joins the
                  stop/TP2 OCA group ([DollarTrail]); no breakeven move, no bar-close trail
                  MNQ $400 / $150  (1 contract = arm at +200 pts, trail 75 pts)
                  MES $100 / $50   (1 contract = arm at +20 pts,  trail 10 pts)
  A symbol with no [DollarTrail] entry keeps ORBv2's bar-close trail. See dollar_trail.py.
  1-year backtest (MNQ, 173 trades): current trail -$1,791, $400/$150 +$2,314 (the MNQ value
  was picked on that same year — in-sample).

SAME ACCOUNT, SAME BOOK (USER: "reuse Account ID and API key; the 2 bots will not run at the
same time"): WTA-Bot-IBKR.cfg, then ORB-Botv2-IBKR.cfg, then ORB-Botv3-IBKR.cfg. Account DUR348001
/ Gateway 4008, clientId 48/47, AI key, trade tag ORBv2-IBKR, trade book and state files are
ORB-Botv2-IBKR's, so either bot picks up the other's open trades. The instance lock is shared:
STOP THE ORIGINAL FIRST: with the same clientId, a second copy cannot connect - it
keeps retrying the Gateway (harmless) until the original stops; the shared instance lock
then stops a second copy that does get in.
Own log / trade log / report: ORBv3-IBKR-<platform>-*.log, ORBv3-IBKR-<platform>_trade_log_*.csv,
ORBv3-IBKR-<platform>_report_*.html.

Usage (bot venv):  ORB-Botv3-IBKR.py [--paper | --live] [--status | --dry-run | --signals [--days N] | --once]
  --signals replays ORBv2's R trail (the replay is not changed).
"""
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

V2_FILE = os.path.join(HERE, 'ORB-Botv2-IBKR.py')
v2 = sys.modules.get('orb_botv2_ibkr')
if v2 is None:
    _spec = importlib.util.spec_from_file_location('orb_botv2_ibkr', V2_FILE)
    v2 = importlib.util.module_from_spec(_spec)
    sys.modules['orb_botv2_ibkr'] = v2
    _spec.loader.exec_module(v2)
orb1, v1 = v2.orb1, v2.v1

import dollar_trail as dt  # noqa: E402

ORIG_CONFIG_FILE = v2.CONFIG_FILE                      # ORB-Botv2-IBKR.cfg
CONFIG_FILE = os.path.join(HERE, 'ORB-Botv3-IBKR.cfg')
FILE_PREFIX = 'ORBv3-IBKR'
logger = v1.logger
dt.logger = logger
v1.REPORT_TITLE = 'ORB-Botv3 IBKR'                     # BOT_TAG stays 'ORBv2-IBKR': same trades, same book
_orig_configure_paths = v2.configure_paths


def configure_paths(platform):
    _orig_configure_paths(platform)                    # ORB-Botv2-IBKR's state files (shared)
    v1.FILE_TAG = f"{FILE_PREFIX}-{platform}"          # own trade log + report names


class DailyFileHandler(v1.DailyFileHandler):
    def _path(self, day):
        return os.path.join(self.directory, f"{FILE_PREFIX}-{v1.PLATFORM}-{day:%Y-%m-%d}.log")


class OrbIbkrClient3(orb1.OrbIbkrClient):
    @classmethod
    def from_config(cls, cfg_path, *a, **kw):
        """[WTA-Bot-IBKR.cfg, ORB-Botv3-IBKR.cfg] -> [..., ORB-Botv2-IBKR.cfg, ORB-Botv3-IBKR.cfg]."""
        paths = [cfg_path] if isinstance(cfg_path, str) else list(cfg_path)
        if ORIG_CONFIG_FILE not in paths:
            paths.insert(len(paths) - 1, ORIG_CONFIG_FILE)
        return super().from_config(paths, *a, **kw)


class Settings(v2.Settings):
    def __init__(self, cfg):
        super().__init__(cfg)
        self.dollar_trail = dt.parse_rules(cfg, self.symbols)

    def text(self):
        return super().text() + f" | DOLLAR TRAIL {dt.rules_text(self.dollar_trail, self.symbols)}"


class OrbV3IbkrBot(dt.DollarTrailMixin, v2.OrbV2IbkrBot):
    def __init__(self, client, settings, *a, **kw):
        super().__init__(client, settings, *a, **kw)
        logger.info(f"💲 Dollar trail: {dt.rules_text(settings.dollar_trail, settings.symbols)} "
                    f"(range stop + TP2 stay working; replaces the 0.5R bar-close trail)")

    def manage_trails(self, sym, name, df):
        if sym in self.s.dollar_trail:
            return                                     # the dollar trail replaces the bar-close trail
        super().manage_trails(sym, name, df)

    def monitor(self):
        super().monitor()                              # books stop / target / trail fills
        if not self.active:
            return
        open_trades = {t['id']: t for t in self._bot_trades()}
        prices = self.client.pricing(*sorted({st['instrument'] for st in self.active.values()}))
        self.dollar_trail_monitor(open_trades, prices)

    def report_about(self):
        desc, facts = super().report_about()
        desc += (f" <b>ORB-Botv3:</b> the bar-close trail is replaced by a dollar trail — "
                 f"{dt.rules_text(self.s.dollar_trail, self.s.symbols)} (IBKR server-side TRAIL).")
        return desc, facts


# v2.main() looks these names up at call time (it builds the client through orb1.OrbIbkrClient)
v2.configure_paths = configure_paths
v2.DailyFileHandler = DailyFileHandler
orb1.OrbIbkrClient = OrbIbkrClient3
v2.Settings = Settings
v2.OrbV2IbkrBot = OrbV3IbkrBot
v2.CONFIG_FILE = CONFIG_FILE


if __name__ == '__main__':
    try:
        sys.exit(v2.main())
    except KeyboardInterrupt:
        logger.info("🛑 Stopped by user — open trades keep their IBKR stop / TP2 / trail until the next run or the flatten")
        sys.exit(0)
