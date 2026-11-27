"""
dollar_trail.py — the DOLLAR trailing stop shared by the "2/v3" IBKR bots (USER 2026-11-12):

    WTA-Bot2-IBKR.py         MNQ $200 / $100    MES $100 / $50
    ORB-Bot2-IBKR.py         MNQ $400 / $150    MES $100 / $50
    ORB-Botv3-IBKR.py        MNQ $400 / $150    MES $100 / $50
    Supertrend-Bot2-IBKR.py  MNQ $200 / $100    MES (unchanged: 30-point trail from the fill)

RULE  "<arm> <distance>" per symbol in the bot's [DollarTrail] cfg section, in US dollars of
      UNREALISED PROFIT ON THE WHOLE POSITION (contracts x multiplier x points; MNQ $2/pt,
      MES $5/pt, so 1 contract MNQ $200/$100 = arm at +100 points, trail 50 points behind).
      Once the trade's best unrealised profit (MFE, read from IBKR's bid/ask every monitor
      cycle) reaches <arm>, an IBKR server-side TRAIL order of <distance> joins the trade's OCA
      group (ibkr_adapter.activate_trailing): the hard stop and any take profit STAY working,
      the first of them to fill cancels the rest. A symbol with no rule keeps its bot's own trail.

Picked from a 1-year backtest (2025-11 .. 2026-11, 1 contract, 1-minute exits) of each bot vs
its current trail — see the session notes; NOT validated live. Paper first.

The mixin needs a v1.WtaIbkrBot subclass (self.s / self.client / self.active / _track_mfe) and
self.s.dollar_trail = parse_rules(cfg, symbols).
"""
import logging
from math import isnan

from ibkr_adapter import IbkrError

logger = None                       # each bot sets dollar_trail.logger = v1.logger
SECTION = 'DollarTrail'


def _log():
    return logger or logging.getLogger()


def parse_rules(cfg, symbols):
    """{SYMBOL: (arm_usd, distance_usd)} from [DollarTrail]. A value is 'arm distance'
    ('400 150', '$400 / $150'); blank / off / none = no dollar trail for that symbol."""
    rules = {}
    if not cfg.has_section(SECTION):
        return rules
    for sym in symbols:
        raw = (cfg.get(SECTION, sym, fallback='') or '').strip().strip('"\'')
        if not raw or raw.lower() in ('off', 'none', 'false', '0'):
            continue
        parts = raw.replace('$', ' ').replace('/', ' ').replace(',', ' ').split()
        try:
            arm, dist = (float(x) for x in parts)
        except ValueError:
            raise ValueError(f"[{SECTION}] {sym} = {raw!r}: expected '<arm $> <trail $>', e.g. 200 100")
        if arm <= 0 or dist <= 0:
            raise ValueError(f"[{SECTION}] {sym} = {raw!r}: both amounts must be > 0")
        rules[sym.upper()] = (arm, dist)
    return rules


def rules_text(rules, symbols=None):
    syms = symbols or sorted(rules)
    return ', '.join(f"{s} +${rules[s][0]:,.0f} -> trail ${rules[s][1]:,.0f}" if s in rules
                     else f"{s} bot's own trail" for s in syms)


def modify_trail(client, trade_id, distance):
    """Change the trailing amount of trade_id's working TRAIL order in place (same order id =
    IBKR's modify; the OCA group is untouched, so no cancel cascade). The new trail is measured
    from the current bid (long) / ask (short). No TRAIL working -> activate_trailing.
    Raises IbkrError if IBKR refuses (the old trail keeps working)."""
    c = client
    c._assert_can_write()
    c._ensure()
    t = c.book[str(trade_id)]
    oid = t['orders'].get('TRAIL')
    if not c._working(oid):
        return c.activate_trailing(trade_id, distance, cancel_stop_loss=False, instrument=t['instrument'])
    spec = c._spec_for_trade(t)
    long_ = t['units'] > 0
    qty = abs(float(t.get('current_units', t['units'])))
    dist = max(c._px(t['instrument'], distance), spec.min_tick)
    tk = c._quote(spec)
    ref = tk['bid'] if long_ else tk['ask']
    order = c._base_order('SELL' if long_ else 'BUY', qty, 'TRAIL', auxPrice=dist, tif='GTC',
                          outsideRth=True, ocaGroup=t['oca'], ocaType=1, orderRef=c._ref(t, 'TRAIL'))
    if not isnan(ref):
        order.trailStopPrice = c._px(t['instrument'], ref - dist if long_ else ref + dist)
    rec = c._orders[oid]
    with c._cv:
        rec['error'] = None
    c.app.placeOrder(oid, spec.contract, order)
    c._wait(lambda: rec.get('error') is not None, 1.5)
    if rec.get('error') is not None:
        code, msg = rec['error']
        with c._cv:
            rec['error'] = None
        raise IbkrError(f"trail change to {dist} refused [{code}] {msg}", error_code=str(code) or 'MODIFY_REJECTED')
    with c._cv:
        rec['order'] = order
    t['trail_distance'] = dist
    t['trail_extreme'] = None if isnan(ref) else ref
    t['trail_value'] = getattr(order, 'trailStopPrice', None)
    c._save_book()
    _log().info(f"   🔧 IBKR trade {trade_id}: TRAIL order {oid} now {dist} behind")
    return {'trail_order': oid}


class DollarTrailMixin:
    """Put BEFORE the bot class: class Bot(DollarTrailMixin, OrbIbkrBot). Call
    dollar_trail_monitor(open_trades, prices) from monitor(), after exits are booked."""

    # a trail already working with a distance <= this one is kept (it is tighter); a subclass
    # that WANTS to widen an existing trail (Supertrend: 30 pts -> 50 pts) sets True
    DOLLAR_TRAIL_MAY_WIDEN = False

    def dollar_symbol(self, st):
        if st.get('wta_symbol'):
            return st['wta_symbol'].upper()
        inv = {v: k for k, v in self.s.instrument_map.items()}
        return inv.get(st['instrument'], st['instrument']).upper()

    def dollar_rule(self, st):
        return (getattr(self.s, 'dollar_trail', None) or {}).get(self.dollar_symbol(st))

    def usd_per_point(self, st):
        """$ per 1.0 price move on the whole position (quote_home_rate = multiplier for USD futures)."""
        return self.client.quote_home_rate(st['instrument']) * abs(float(st['units']))

    def dollar_trail_monitor(self, open_trades, prices):
        changed = False
        for tid, st in list(self.active.items()):
            rule = self.dollar_rule(st)
            if rule is None or tid not in open_trades:
                continue
            arm_usd, dist_usd = rule
            if (st.get('dt_armed') and not self.s.dry_run
                    and 'trailingStopLossOrder' not in open_trades[tid]):
                _log().error(f"   🛡️ Trade {tid}: its dollar trail is no longer working at IBKR — re-arming it")
                st['dt_armed'] = False
            p = prices.get(st['instrument'])
            if p is None:
                continue
            per_pt = self.usd_per_point(st)
            if per_pt <= 0:
                continue
            mfe_px = self._track_mfe(st, p)
            st['mfe_usd'] = round(mfe_px * per_pt, 2)
            changed = True
            if st.get('dt_armed') or st['mfe_usd'] < arm_usd:
                continue
            self._dollar_arm(tid, st, open_trades[tid], dist_usd / per_pt, arm_usd, dist_usd)
        if changed:
            self._save_state()

    def _dollar_arm(self, tid, st, trade, dist, arm_usd, dist_usd):
        sym = self.dollar_symbol(st)
        what = (f"{sym} trade {tid} reached +${st['mfe_usd']:,.2f} (arm ${arm_usd:,.0f}) — "
                f"trailing ${dist_usd:,.0f} ({dist:g} points) behind")
        if self.s.dry_run:
            _log().info(f"🧪 DRY RUN — {what}")
            st['dt_armed'] = True
            return
        current = (trade.get('trailingStopLossOrder') or {}).get('distance')
        try:
            cur = float(current) if current not in (None, '', 'None') else None
        except (TypeError, ValueError):
            cur = None
        try:
            if cur is None:
                self.client.activate_trailing(tid, dist, cancel_stop_loss=False, instrument=st['instrument'])
            elif cur > dist + 1e-9 or self.DOLLAR_TRAIL_MAY_WIDEN:
                modify_trail(self.client, tid, dist)
            else:
                _log().info(f"   {sym} trade {tid}: its working trail ({cur:g}) is already tighter than "
                            f"{dist:g} — kept")
            st['dt_armed'] = True
            st['trailing_armed'] = True
            st['trail_distance'] = dist
            _log().info(f"🎯 {what}")
        except IbkrError as e:
            _log().error(f"❌ Dollar-trail arm failed on {tid}: {e} — the existing stop stays; retrying next cycle")
