# Quickstart — WTA-Bot-IBKR & Supertrend-Bot-IBKR (paper)

This assumes the one-time setup in **INSTALL_GUIDE.md** is done: TWS API, IB Gateway, both
paper accounts, the CME market data subscription shared to paper, and the linked account for
Supertrend.

| Bot | Paper account | Gateway port | Starts with |
|---|---|---|---|
| WTA-Bot-IBKR | DUR342638 | 4002 | `WTA-Bot-IBKR.bat` |
| Supertrend-Bot-IBKR | DUR344341 | 4004 | `Supertrend-Bot-IBKR.bat` |

## Every trading day

**1. Log in both IB Gateways** (IB API → Paper Trading):
- WTA's paper username → API port **4002**
- Supertrend's paper username → API port **4004**

Leave **Read-Only API unticked** in both.

**2. Keep those usernames logged out everywhere else.** That means Client Portal, IBKR Mobile,
TWS, and the IBKR UI. A second session takes the market data away from the bot.

**3. Optional pre-check** (read-only, bots stopped):

```bat
cd /d C:\Projects\AI-Trading\WTA-IBKR
C:\Projects\b-team\ibkr_mcp_server\venv\Scripts\python.exe Supertrend-Bot-IBKR.py --paper --signals
```

**4. Start the bots**, each in its own terminal window:

```bat
C:\Projects\AI-Trading\WTA-IBKR\WTA-Bot-IBKR.bat
```

```bat
C:\Projects\AI-Trading\WTA-IBKR\Supertrend-Bot-IBKR.bat
```

You can start them any time, even overnight: they don't open trades before 09:30 ET.

**5. Confirm** that each window shows:

```
✅ IBKR PAPER connected — account DUR342638      (or DUR344341)
📄 MNQ -> MNQZ6 quarterly ...   📄 MES -> MESZ6 quarterly ...
💓 alive ... | IBKR connected | ...
```

The bot should also log **no** `[321]`, `[354]`, `[162]`, `[10197]` or `No bid/ask` errors.

**6. Let them run.**
- Entries happen 09:30–15:45 ET.
- At 16:15 ET everything is flattened and the daily report is emailed.
- Watch the dashboard at <http://127.0.0.1:5055>.

**7. Stop:** Ctrl-C in each window. Open trades keep their IBKR-side stops and trails.

## If something's wrong

| You see | Do |
|---|---|
| `not accepting API connections … retrying in 30s` | Log the Gateway in or check its port. The bot reconnects by itself. |
| `[162]` / `[10197]` / `No bid/ask` | Log out of other sessions for that username (use **Log Out**, not just close). |
| `[354] not subscribed` | Market data isn't shared to paper: INSTALL_GUIDE 2.2, then re-login the Gateway. |
| `[321] Read-Only` | Untick Read-Only API in that Gateway. |
| `Account … is not on this Gateway login` | Wrong Gateway/port for that bot: check `PaperPort` / `PaperAccountId`. |
| Bot silent > 15 min | Ctrl-C and start it again. |

More detail is in **USER_GUIDE.md**.
