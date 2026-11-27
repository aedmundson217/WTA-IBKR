# User Guide — WTA-Bot-IBKR & Supertrend-Bot-IBKR

Setup is in **INSTALL_GUIDE.md**; the day-to-day short version is **QUICKSTART.md**.

---

## 1. What each bot does

### WTA-Bot-IBKR — WTA arrow/box strategy, M5

- **Signal.** At each M5 bar close the bot reads IBKR bars and runs the WTA Pine v1.6 port
  (`C:\Projects\AI-Trading\PMD\signal_engine.py`).
  - **Direction** = the most recent BUY/SELL arrow.
  - **Levels** = that arrow's box: Entry = the arrow bar's close, Stop = the last swing,
    TP1–TP3. All are computed on IBKR's prices.
- **Entry.** Every WTA_RULES.md gate (R-10/11/12/14/15/16/24/25/27/40/62…), ADX ≥ 19
  (adaptive), and a margin check (≤ 75% of available funds). The gates are re-checked on a fresh
  quote at submit. Each new box is logged as `📦 MNQ: new LONG box …`.
  - A box whose TP1 was already hit is **spent** (R-15) and is skipped.
- **Exit.**
  - On fill: a hard stop and a **TP2** take profit, in one OCA group.
  - At +0.25R: an IBKR server-side **trailing stop** 0.5R behind replaces the hard stop.
  - An opposite arrow closes the trade and reverses it.
  - After a trail exit, one re-entry is allowed per box (R-44).
- **Size.** 1 contract per trade (`[Sizing] FuturesContracts`). At most 2 open trades (MNQ + MES).

### Supertrend-Bot-IBKR — Supertrend flips, H1

- **Signal.** Supertrend(ATR 10, hl2, ×3.0) on complete H1 bars.
  - Trend −1 → +1 = **BUY**: close any short, open a long.
  - +1 → −1 = **SELL**: close any long, open a short.
  - Scans run 10 s after each hour closes.
- **Exit.** A **30-point IBKR trailing stop** is attached on fill (`TrailingStopEnabled = true`).
  The trade closes at whichever comes first: the trail, the opposite flip, or the 16:15 flatten.
  Stop loss, take profit and entry limit are **off**.
- **Startup.** A flip is acted on only if its bar closed within 1 bar before the bot started
  (`StartupGraceBars = 1`). Restarting mid-day never chases an old flip.
- **Size.** 1 contract per trade.

### Shared by both

| Item | Value |
|---|---|
| Contracts | MNQ, MES: nearest **quarterly** (H/M/U/Z), rolled 8 days before expiry (Thursday before the 3rd-Friday expiry). An open trade stays on its own contract. |
| Entry window | **09:30–15:45 ET**, Mon–Fri. Outside it, signals are recorded but **no trade opens**. Supertrend still *closes* on an opposite flip. |
| Flatten | **16:15 ET**: every bot trade is closed, then the daily report is emailed. |
| Foreign positions | A position the bot didn't open is **never touched**, and that contract isn't traded while it's open. |
| Stop the bot | Ctrl-C. Open trades keep their IBKR-side stop/TP/trail, and they're re-adopted on restart. |

---

## 2. Starting, stopping, checking

| Task | Command (run in `C:\Projects\AI-Trading\WTA-IBKR`) |
|---|---|
| Start WTA (paper) | `WTA-Bot-IBKR.bat` |
| Start Supertrend (paper) | `Supertrend-Bot-IBKR.bat` |
| Dry run (all gates, **no orders**) | `WTA-Bot-IBKR.bat --dry-run` / `Supertrend-Bot-IBKR.bat --dry-run` |
| WTA state, then exit | `<venv python> WTA-Bot-IBKR.py --paper --status` |
| Supertrend trends + last flips | `<venv python> Supertrend-Bot-IBKR.py --paper --signals` |
| Supertrend state, then exit | `<venv python> Supertrend-Bot-IBKR.py --paper --status` |
| One cycle, then exit | `... --once` |
| Stop | Ctrl-C in its window |

`<venv python>` = `C:\Projects\b-team\ibkr_mcp_server\venv\Scripts\python.exe`

Each bot holds a lock file (e.g. `.ibkr_paper-DUR342638.lock`), so the same bot can't run twice
on one account. The lock is released when the process exits.

> `--status` and `--signals` connect with the bot's own client ID. Run them **while the bot is
> stopped**, or IBKR rejects the duplicate client ID.

---

## 3. Reading the console / log

**Heartbeat (every 15 min):**

```
💓 alive Mon 12:07 ET | IBKR connected | TRADING — scanning 2 symbols; entries close 15:45 ET in 3h37m | ... | open trades 0
💓 alive Mon 03:05 ET | IBKR connected | idle — session closed; entries open Mon 09:30 ET in 6h24m
💓 alive Mon 12:46 ET | IBKR connected | entries OPEN | next H1 scan 13:00:10 | EP off, SL off, TP off, trail 30pt | open trades 0
```

**Common lines:**

| Line | Meaning |
|---|---|
| `📦 MNQ: new LONG box 03:35 \| Stop … Entry … TP1 …` | WTA found a new arrow/box |
| `⏭️ MNQ: [R-15] box spent — own TP1 hit` | Box skipped by a gate; the rule ID is shown |
| `🕐 H1 scan 13:00:10: MNQ UP, MES DOWN` | Supertrend's hourly read |
| `🔁 MNQ: badge flipped … closing and reversing` | WTA reversal |
| `🔌 IBKR reconnected` | Gateway came back. Normal after its daily restart. |
| `❌ IB Gateway is not accepting API connections … retrying in 30s` | Gateway down or logged out |
| `❌ … No bid/ask` / `[354]` / `[162]` / `[10197]` | **No market data**. See section 6. |

---

## 4. Files

All files are in `C:\Projects\AI-Trading\WTA-IBKR`. `<p>` = `paper` or `live`.

| File | WTA-Bot-IBKR | Supertrend-Bot-IBKR |
|---|---|---|
| Daily log | `WTA-Bot-IBKR-<p>-YYYY-MM-DD.log` | `Supertrend-IBKR-<p>-YYYY-MM-DD.log` |
| Trade log (CSV, daily) | `WTA-IBKR-<p>_trade_log_yymmdd.csv` | `Supertrend-IBKR-<p>_trade_log_yymmdd.csv` |
| Daily HTML report | `WTA-IBKR_reports\` | `Supertrend-IBKR_reports\` |
| Trade book (bot's own trades) | `ibkr_trades_<account>.json` | `ibkr_trades_supertrend_<account>.json` |
| Runtime state | `active_trades_ibkr_<p>.json`, `boxes_…`, `daily_risk_…` | `…_supertrend_ibkr_<p>.json` |

> State and trade-book files are **live data**. Don't edit or delete them while a bot runs. Why
> they matter: IBKR nets each contract into one position, and the trade book is how a bot knows
> which part of that position is its own.

**Dashboard:** the read-only IBKR Bot Performance Dashboard is at <http://127.0.0.1:5055>
(`C:\Projects\AI-Trading\IBKR-Dashboard\IBKR-Dashboard.bat`).

---

## 5. Settings you're most likely to change

Edit the `.cfg`, then restart the bot. Supertrend reads `WTA-Bot-IBKR.cfg` first, then
`Supertrend-Bot-IBKR.cfg` on top of it.

| Setting | File → section | Now |
|---|---|---|
| Symbols | `[Trading] SymbolsToTrade` | `MNQ,MES` |
| Contracts per trade | `[Sizing] FuturesContracts` | 1 |
| Entry window / flatten | `[Session] EntryStartET`, `NoNewEntriesAfterET`, `FlattenAtET` | 09:30 / 15:45 / 16:15 |
| Session hours on/off | `[Session] RestrictToSessionHours` | true (false = trade 24h, **no flatten**) |
| WTA take profit | WTA `[Exits] TakeProfitLevel` | tp2 |
| WTA trail | WTA `[Exits] TrailArmRMultiple` / `TrailDistanceRMultiple` | 0.25R / 0.5R |
| WTA ADX gate | WTA `[Gates] AdxMode` (`gate`/`shadow`/`off`) | gate |
| WTA margin cap | WTA `[Gates] MaxMarginUtilisation` | 0.75 |
| Supertrend trail | Supertrend `[Supertrend] TrailingStopEnabled` / `TrailingStopPips` | true / 30 points |
| Supertrend SL / TP | Supertrend `[Supertrend] StopLossEnabled`, `TakeProfitEnabled` | off |
| Supertrend signal-only | Supertrend `[Supertrend] SignalOnly` | false. **true ignores every exit switch.** |
| Dry run | `[Safety] DryRun` | false |
| Accounts / ports | `[IBKR] PaperAccountId`, `PaperPort` | WTA DUR342638 @ 4002; Supertrend DUR344341 @ 4004 |

For MNQ/MES, every "Pips" value means **index points**. 1 point = $2 on MNQ and $5 on MES.

---

## 6. Market data: keeping the bots fed

The bots use the **CME Real-Time** subscription, shared from each live username to its paper
account (INSTALL_GUIDE Part 2.2). The usual way it breaks:

1. **Someone logs in with the same username** somewhere else: Client Portal, IBKR Mobile, a TWS
   window, or the IBKR UI of the paper account. IBKR gives real-time data to one session only, so
   the bot's Gateway loses it. Signs: `[162] … different IP address`, `[10197] … competing live
   session`, `No bid/ask`.
   **Fix:** **Log Out** of the other session (closing the app is not enough). The bot recovers
   within a minute. If not, restart that Gateway.
2. **Subscription not shared with paper, or just added.** Sign: `[354] … not subscribed`.
   **Fix:** enable sharing, then log the Gateway out and back in.

**What a data outage costs.** Signals keep arriving, but entries fail. By the time data returns,
a WTA box may already be **spent** (R-15) and is correctly skipped. Open trades stay protected,
because their stops and trails live on IBKR's servers.

To view the account while the bots run, use the dashboard or a **separate IBKR username**
(Client Portal → Settings → Users & Access Rights).

---

## 7. Going live (only when deliberately decided)

1. Log a **live** Gateway in on port **4001**. Supertrend needs its own live account and Gateway
   port.
2. Set `[IBKR] LiveAccountId` and, deliberately, `AllowLiveOrders = true`.
3. Start with `WTA-Bot-IBKR-Live.bat` / `Supertrend-Bot-IBKR-Live.bat`.

Without `AllowLiveOrders = true`, the live bots connect and log but **send nothing**.

---

## 8. Things to know

- The trailing distances (WTA 0.5R, Supertrend 30 points) are **not backtested**. Treat them as
  starting values.
- Both Gateways auto-restart daily. Expect a short disconnect, then `🔌 IBKR reconnected`.
- A bot that goes silent (no log lines, no heartbeat for >15 min) while connected should be
  restarted: Ctrl-C, then start it again. It re-adopts its open trades from the trade book.
- On a contract roll, new trades use the next quarter while open trades finish on the old one.
