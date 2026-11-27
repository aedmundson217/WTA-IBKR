#!/usr/bin/env python3
r"""
WTA-Bot2-IBKR.py — WTA-Bot-IBKR.py with a DOLLAR trailing stop (USER 2026-11-12).

Everything is WTA-Bot-IBKR.py's (loaded as a library, not copied): signals, gates, sizing, hard
stop + TP2 OCA bracket, flips, 16:15 flatten, report, email. ONLY the trail differs:

  WTA-Bot-IBKR   at +0.25R an IBKR TRAIL 0.5R behind                ([Exits] R-29/R-30)
  WTA-Bot2-IBKR  at +$arm unrealised profit an IBKR TRAIL $distance behind  ([DollarTrail])
                 MNQ $200 / $100  (1 contract = arm at +100 pts, trail 50 pts)
                 MES $100 / $50   (1 contract = arm at +20 pts,  trail 10 pts)
  The hard stop and TP2 stay working beside the trail (one OCA group). A symbol with no
  [DollarTrail] entry keeps the R-based trail. See dollar_trail.py.

SAME ACCOUNT, SAME BOOK (USER: "reuse Account ID and API key; the 2 bots will not run at the
same time"): WTA-Bot-IBKR.cfg is read first, then WTA-Bot2-IBKR.cfg. Gateway, account, clientId,
AI key, trade tag (WTA-Bot-IBKR), trade book and state files are WTA-Bot-IBKR's, so either bot
picks up the other's open trades. STOP THE ORIGINAL FIRST: with the same clientId, a second copy cannot connect - it
keeps retrying the Gateway (harmless) until the original stops; the shared instance lock
then stops a second copy that does get in.
Its OWN log / trade log / report: WTA2-IBKR-<platform>-YYYY-MM-DD.log,
WTA2-IBKR-<platform>_trade_log_yymmdd.csv, WTA-IBKR_reports\WTA2-IBKR-<platform>_report_*.html.

Usage (bot venv):  WTA-Bot2-IBKR.py [--paper | --live] [--once | --status | --dry-run]
"""
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

WTA_FILE = os.path.join(HERE, 'WTA-Bot-IBKR.py')
BASE_CONFIG_FILE = os.path.join(HERE, 'WTA-Bot-IBKR.cfg')
CONFIG_FILE = os.path.join(HERE, 'WTA-Bot2-IBKR.cfg')

v1 = sys.modules.get('wta_bot_ibkr')
if v1 is None:
    _spec = importlib.util.spec_from_file_location('wta_bot_ibkr', WTA_FILE)
    v1 = importlib.util.module_from_spec(_spec)
    sys.modules['wta_bot_ibkr'] = v1
    _spec.loader.exec_module(v1)

import dollar_trail as dt  # noqa: E402
from ibkr_adapter import IbkrError  # noqa: E402

logger = v1.logger
dt.logger = logger
FILE_PREFIX = 'WTA2-IBKR'
v1.REPORT_TITLE = 'WTA-Bot2 IBKR'          # BOT_TAG stays 'WTA-Bot-IBKR': same trades, same book
_orig_configure_paths = v1.configure_paths


def configure_paths(platform):
    """WTA-Bot-IBKR's state files (shared), this bot's own log / trade-log / report names."""
    _orig_configure_paths(platform)
    v1.FILE_TAG = f"{FILE_PREFIX}-{platform}"


class DailyFileHandler(v1.DailyFileHandler):
    def _path(self, day):
        return os.path.join(self.directory, f"{FILE_PREFIX}-{v1.PLATFORM}-{day:%Y-%m-%d}.log")


def parse_risk_caps(cfg, symbols):
    """[RiskCap] Enabled = true|false, <symbol> = <max 1R in $>  (USER 2026-11-18).
    Returns ({symbol: cap}, enabled, {symbol: cap as configured}). Disabled -> no caps applied."""
    sec = 'RiskCap'
    enabled = cfg.getboolean(sec, 'Enabled', fallback=False) if cfg.has_section(sec) else False
    configured = {}
    for sym in symbols:
        raw = (cfg.get(sec, sym, fallback='') or '').strip() if cfg.has_section(sec) else ''
        if raw and raw.lower() not in ('off', 'none', '0'):
            configured[sym.upper()] = float(raw)
    return (configured if enabled else {}), enabled, configured


def risk_cap_text(s):
    if s.risk_caps:
        return 'ON: skip 1R > ' + ', '.join(f"{k} ${v:,.0f}" for k, v in s.risk_caps.items())
    if s.risk_caps_configured:
        return 'OFF (' + ', '.join(f"{k} ${v:,.0f}" for k, v in s.risk_caps_configured.items()) + ' disabled)'
    return 'none'


class Settings(v1.Settings):
    def __init__(self, cfg):
        super().__init__(cfg)
        self.dollar_trail = dt.parse_rules(cfg, self.symbols)
        self.risk_caps, self.risk_cap_enabled, self.risk_caps_configured = parse_risk_caps(cfg, self.symbols)


class WtaIbkrBot2(dt.DollarTrailMixin, v1.WtaIbkrBot):
    def __init__(self, client, settings, *a, **kw):
        super().__init__(client, settings, *a, **kw)
        self._cap_sym = None
        self._cap_hit = None
        logger.info(f"💲 Dollar trail: {dt.rules_text(settings.dollar_trail, settings.symbols)} "
                    f"(hard stop + TP2 stay working)")
        logger.info(f"🧱 Risk cap: {risk_cap_text(settings)}")

    # ---- [RiskCap]: skip an entry whose 1R (|fill - stop| x size x $/pt) is above the symbol's cap
    def try_enter(self, cand, session):
        self._cap_sym, self._cap_hit = cand['sym'].upper(), None
        try:
            return super().try_enter(cand, session)
        finally:
            self._cap_sym = self._cap_hit = None

    def units_for(self, name, fill, stop):
        units = super().units_for(name, fill, stop)
        cap = self.s.risk_caps.get(self._cap_sym) if self._cap_sym else None
        if cap and units > 0:
            risk = units * abs(fill - stop) * self.client.quote_home_rate(name)
            if risk > cap:
                self._cap_hit = (risk, cap)
                return 0.0                       # v1.try_enter then skips with SIZE, relabelled below
        return units

    def _skip_once(self, name, sym, rule, reason):
        if rule == 'SIZE' and self._cap_hit:
            risk, cap = self._cap_hit
            rule, reason = 'MAX-RISK', f"stop too wide for the risk cap (1R ${risk:,.2f} > ${cap:,.0f})"
        return super()._skip_once(name, sym, rule, reason)

    def monitor(self):
        """v1.monitor with the R-30 arm replaced by the dollar arm for symbols that have a rule."""
        if not self.active:
            return
        self._guard_exits()
        open_trades = {t['id']: t for t in self._bot_trades()}
        prices = self.client.pricing(*sorted({st['instrument'] for st in self.active.values()}))
        trail_values = self._trail_values(open_trades)
        for tid, st in list(self.active.items()):
            if tid not in open_trades:
                self.record_closed(tid)
                continue
            if self.dollar_rule(st) is not None:
                if st.get('trailing_armed'):
                    self._log_trail_move(tid, st, trail_values.get(tid))
                continue
            self._r_trail(tid, st, open_trades, prices, trail_values)
        self.dollar_trail_monitor(open_trades, prices)
        self._save_state()

    def _r_trail(self, tid, st, open_trades, prices, trail_values):
        """WTA-Bot-IBKR's own R-29/R-30 trail, for a symbol without a [DollarTrail] rule."""
        if st.get('trailing_armed') and 'trailingStopLossOrder' not in open_trades[tid]:
            logger.error(f"   🛡️ Trade {tid}: its trailing stop is no longer working at IBKR — re-arming it")
            st['trailing_armed'] = False
        p = prices.get(st['instrument'])
        if st.get('trailing_armed'):
            self._log_trail_move(tid, st, trail_values.get(tid))
        if p is None or st.get('trailing_armed') or not st.get('risk_price'):
            if p is not None:
                self._track_mfe(st, p)
            return
        mfe = self._track_mfe(st, p)
        R = st['risk_price']
        if mfe < self.s.trail_arm_r * R:
            return
        dist = self.s.trail_r * R
        if dist <= p.spread:
            return
        try:
            self.client.activate_trailing(tid, dist, cancel_stop_loss=self.s.trail_cancels_hard_stop,
                                          instrument=st['instrument'])
            st['trailing_armed'] = True
            st['trail_distance'] = dist
        except IbkrError as e:
            logger.error(f"❌ Trail arm failed on {tid}: {e} — hard stop still in place")


# v1.main() looks these names up at call time
v1.configure_paths = configure_paths
v1.DailyFileHandler = DailyFileHandler
v1.Settings = Settings
v1.WtaIbkrBot = WtaIbkrBot2
v1.CONFIG_FILE = [BASE_CONFIG_FILE, CONFIG_FILE]


if __name__ == '__main__':
    try:
        sys.exit(v1.main())
    except KeyboardInterrupt:
        logger.info("🛑 Stopped by user — open trades keep their IBKR-side stops / TP / trail")
        sys.exit(0)
