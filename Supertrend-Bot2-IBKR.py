#!/usr/bin/env python3
r"""
Supertrend-Bot2-IBKR.py — Supertrend-Bot-IBKR.py with a DOLLAR trail on MNQ (USER 2026-11-12).

Everything is Supertrend-Bot-IBKR.py's (loaded as a library, not copied): H1 Supertrend flips,
flips open 09:30-15:45 ET, the opposite flip closes, 16:15 flatten, report, email, and the
30-POINT IBKR TRAIL attached on fill. ONLY this is added:

  MNQ  $200 / $100: once the trade's best unrealised profit reaches +$200 (1 contract = +100 pts),
       the working 30-point trail is CHANGED IN PLACE to $100 (50 pts) behind the current price.
       Note this WIDENS the trail (30 -> 50 pts), exactly as backtested (2025-11..2026-11, MNQ:
       30-pt trail -$3,090, 30-pt then $200/$100 -$2,972 — practically the same).
  MES  unchanged — the 30-point trail only (USER: "keep Supertrend MES at 30 points"; the
       backtest had $100/$50 worse on MES).
  Configured in [DollarTrail] of Supertrend-Bot2-IBKR.cfg; see dollar_trail.py.

SAME ACCOUNT, SAME BOOK (USER: "reuse Account ID and API key; the 2 bots will not run at the
same time"): WTA-Bot-IBKR.cfg, then Supertrend-Bot-IBKR.cfg, then Supertrend-Bot2-IBKR.cfg.
Account DUR344341 / Gateway 4004, clientId 44/43, AI key, trade tag Supertrend-IBKR, trade book
and state files are Supertrend-Bot-IBKR's, so either bot picks up the other's open trades. The
STOP THE ORIGINAL FIRST: with the same clientId, a second copy cannot connect - it
keeps retrying the Gateway (harmless) until the original stops; the shared instance lock
then stops a second copy that does get in. Own log / trade log / report: Supertrend2-IBKR-<platform>-*.

Usage (bot venv):  Supertrend-Bot2-IBKR.py [--paper | --live] [--status | --dry-run | --signals | --once]
"""
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

ST_FILE = os.path.join(HERE, 'Supertrend-Bot-IBKR.py')
st1 = sys.modules.get('supertrend_bot_ibkr')
if st1 is None:
    _spec = importlib.util.spec_from_file_location('supertrend_bot_ibkr', ST_FILE)
    st1 = importlib.util.module_from_spec(_spec)
    sys.modules['supertrend_bot_ibkr'] = st1
    _spec.loader.exec_module(st1)
v1 = st1.v1

import dollar_trail as dt  # noqa: E402

ORIG_CONFIG_FILE = st1.CONFIG_FILE                     # Supertrend-Bot-IBKR.cfg
CONFIG_FILE = os.path.join(HERE, 'Supertrend-Bot2-IBKR.cfg')
FILE_PREFIX = 'Supertrend2-IBKR'
logger = v1.logger
dt.logger = logger
v1.REPORT_TITLE = 'Supertrend-Bot2 IBKR'               # BOT_TAG stays 'Supertrend-IBKR'
_orig_configure_paths = st1.configure_paths


def configure_paths(platform):
    _orig_configure_paths(platform)                    # Supertrend-Bot-IBKR's state files (shared)
    v1.FILE_TAG = f"{FILE_PREFIX}-{platform}"


class DailyFileHandler(v1.DailyFileHandler):
    def _path(self, day):
        return os.path.join(self.directory, f"{FILE_PREFIX}-{v1.PLATFORM}-{day:%Y-%m-%d}.log")


class IbkrClient2(st1.IbkrClient):
    @classmethod
    def from_config(cls, cfg_path, *a, **kw):
        """[WTA-Bot-IBKR.cfg, Supertrend-Bot2-IBKR.cfg] -> [..., Supertrend-Bot-IBKR.cfg, Supertrend-Bot2-IBKR.cfg]."""
        paths = [cfg_path] if isinstance(cfg_path, str) else list(cfg_path)
        if ORIG_CONFIG_FILE not in paths:
            paths.insert(len(paths) - 1, ORIG_CONFIG_FILE)
        return super().from_config(paths, *a, **kw)


class Settings(st1.Settings):
    def __init__(self, cfg):
        super().__init__(cfg)
        self.dollar_trail = dt.parse_rules(cfg, self.symbols)

    def exits_text(self):
        return super().exits_text() + f" | then {dt.rules_text(self.dollar_trail, self.symbols)}"


class SupertrendIbkrBot2(dt.DollarTrailMixin, st1.SupertrendIbkrBot):
    DOLLAR_TRAIL_MAY_WIDEN = True                      # 30-pt trail -> $100 (50 pts on 1 MNQ), as backtested

    def __init__(self, client, settings, *a, **kw):
        super().__init__(client, settings, *a, **kw)
        logger.info(f"💲 Dollar trail: {dt.rules_text(settings.dollar_trail, settings.symbols)} "
                    f"(the 30-point trail runs until a symbol's arm)")

    def monitor(self):
        super().monitor()                              # books exits, re-places a dropped trail, MFE
        if not self.active:
            return
        open_trades = {t['id']: t for t in self._bot_trades()}
        prices = self.client.pricing(*sorted({st['instrument'] for st in self.active.values()}))
        self.dollar_trail_monitor(open_trades, prices)

    def report_about(self):
        desc, facts = super().report_about()
        desc += (f" <b>Supertrend-Bot2:</b> {dt.rules_text(self.s.dollar_trail, self.s.symbols)} "
                 f"(the 30-point trail is changed in place at the arm).")
        return desc, facts


# st1.main() looks these names up at call time
st1.configure_paths = configure_paths
st1.DailyFileHandler = DailyFileHandler
st1.IbkrClient = IbkrClient2
st1.Settings = Settings
st1.SupertrendIbkrBot = SupertrendIbkrBot2
st1.CONFIG_FILE = CONFIG_FILE


if __name__ == '__main__':
    try:
        sys.exit(st1.main())
    except KeyboardInterrupt:
        logger.info("🛑 Stopped by user — open trades keep their IBKR trail until the next run or the flatten")
        sys.exit(0)
