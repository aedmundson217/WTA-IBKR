# Install Guide — WTA-Bot-IBKR & Supertrend-Bot-IBKR

Both bots trade **MNQ and MES micro futures** (the quarterly contract, chosen and rolled
automatically) on Interactive Brokers through **IB Gateway**, using IBKR's official TWS API.

| | WTA-Bot-IBKR | Supertrend-Bot-IBKR |
|---|---|---|
| Strategy | WTA arrow/box (M5 bars, gates, SL + TP2, trail) | H1 Supertrend flips (10, hl2, ×3) |
| Paper account | DUR342638 | DUR344341 (linked account) |
| Gateway API port (paper / live) | 4002 / 4001 | 4004 / 4001* |
| API client ID (paper / live) | 42 / 41 | 44 / 43 |
| Launcher | `WTA-Bot-IBKR.bat` | `Supertrend-Bot-IBKR.bat` |

\* Supertrend has no live account configured yet. Each bot **must** have its own IBKR account
(see Part 5). IBKR nets each contract into one position per account, so two bots on one account
block each other.

> **Live safety.** A bot on a live account sends **nothing** unless `[IBKR] AllowLiveOrders = true`.
> At connect, the bot also refuses to run if a paper platform lands on a live account, or the
> reverse. Test everything on paper first.

---

## Part 1 — Software on this PC

### 1.1 Python environment

The launchers use the shared venv `C:\Projects\b-team\ibkr_mcp_server\venv` (Python 3.13).
It needs `numpy` and `pandas`:

```bat
C:\Projects\b-team\ibkr_mcp_server\venv\Scripts\python.exe -m pip install numpy pandas
```

> The venv also contains the PyPI package `ibapi` 9.81. That version is too old and the bots
> **do not use it**. See 1.2.

### 1.2 IBKR TWS API (official, 10.30+)

1. Download the **TWS API** for Windows ("Stable" or "Latest") from
   <https://interactivebrokers.github.io/>.
2. Install it to `C:\TWS API`.
3. Check that this folder exists: `C:\TWS API\source\pythonclient\ibapi`

The bots load the API from `[IBKR] ApiPath = C:\TWS API\source\pythonclient`. You don't need to
pip-install it.

### 1.3 IB Gateway

1. Download **IB Gateway** ("Stable", Windows) from interactivebrokers.com → Trading → IB Gateway.
2. Install it. On this PC it is in `C:\ibgateway\1050`.

IB Gateway is a lightweight, API-only login, and TWS does **not** need to be running. You run
**one Gateway per IBKR username**. Today that's two: one for WTA and one for Supertrend.

### 1.4 Shared code the bots import

| Needed file | Used by |
|---|---|
| `C:\Projects\AI-Trading\WTA-Oanda\wta_oanda_signals.py` | WTA-Bot-IBKR (signal wrapper) |
| `C:\Projects\AI-Trading\PMD\signal_engine.py` | WTA-Bot-IBKR (`[Signals] EnginePath`) |
| `C:\Projects\AI-Trading\WTA-Oanda\SuperTrend_Signal_Engine.py` | Supertrend-Bot-IBKR |
| `C:\Projects\AI-Trading\WTA-Oanda\WTA-Bot-OANDA.cfg` | both (email sender + app password, `[Email] CredentialsFrom`) |

To keep WTA-Oanda somewhere else, set the environment variable `WTA_SIGNALS_DIR`.

### 1.5 Bot files (`C:\Projects\AI-Trading\WTA-IBKR`)

```
ibkr_adapter.py               IBKR broker layer (shared)
WTA-Bot-IBKR.py / .cfg        WTA bot + settings
WTA-Bot-IBKR.bat / -Live.bat  launchers (paper / live)
Supertrend-Bot-IBKR.py / .cfg Supertrend bot + settings (layered on WTA-Bot-IBKR.cfg)
Supertrend-Bot-IBKR.bat / -Live.bat
test_ibkr_adapter.py          20 offline tests
test_supertrend_ibkr.py       11 offline tests
```

### 1.6 Run the offline tests

The tests use no Gateway and place no orders. Run them **separately**:

```bat
cd /d C:\Projects\AI-Trading\WTA-IBKR
C:\Projects\b-team\ibkr_mcp_server\venv\Scripts\python.exe test_ibkr_adapter.py
C:\Projects\b-team\ibkr_mcp_server\venv\Scripts\python.exe test_supertrend_ibkr.py
```

Both should end in `OK`.

---

## Part 2 — IBKR account setup

### 2.1 Paper trading account

Each IBKR account can have **one** paper account.

1. Log in to **Client Portal** (interactivebrokers.com → Log In) with the **live** username.
2. Open **Settings → Account Settings → Paper Trading Account**.
3. Create the paper account, or open it if one exists. Note two things:
   - the **paper username**, which is different from the live one;
   - the **paper account ID**, which starts with `DU`, e.g. `DUR342638`.
4. Set the paper password. The paper account may take a few minutes to activate.

### 2.2 Market data subscription (required)

Without real-time CME data, the bots get no bid/ask and **cannot enter**. The logs then show
error `354 Requested market data is not subscribed` and `No bid/ask from IBKR for MNQ`.

**A. Subscribe on the live username**

1. In Client Portal (live login), open **Settings → User Settings → Market Data Subscriptions**.
2. Click **Configure** (gear icon) → **North America**.
3. Tick **CME Real-Time (NP, L2)**. NP means non-professional. MNQ and MES both trade on CME.
4. Complete the subscriber questionnaire and agreements. Answer **non-professional** if that
   applies to you, because professional rates are much higher.
5. Confirm. The fee is about **USD 12.10/month**, waived in any month your commissions reach
   USD 20.

**B. Share it with the paper account**

Paper accounts have no subscriptions of their own. They borrow the live username's.

1. Open **Settings → Account Settings → Paper Trading Account**.
2. Turn on **"Share real-time market data subscriptions with paper trading account"** → Save.
3. The change takes effect at the paper user's **next login**, and IBKR can take up to 24 hours.
   **Restart that IB Gateway** (log out, then log in again) after enabling it.

**C. Do this for every account a bot uses**

That means the main account (WTA) and the linked account (Supertrend). Check each username's own
Market Data Subscriptions page.

> ⚠️ **Rule: one session per username.** IBKR streams real-time data to **one** session per
> username at a time. A live session takes priority over a paper session that borrows its data.
> While a bot trades, **don't** log the same username in to Client Portal market pages, IBKR
> Mobile, IBKR Desktop or a TWS window. Use **Log Out** in the app; closing it isn't enough. If
> you do, the bot loses data and logs:
> - `162 ... Trading TWS session is connected from a different IP address`
> - `10197 No market data during competing live session`
>
> To watch the account during the day, add a separate username (Settings → Users & Access
> Rights) or use the IBKR Dashboard at <http://127.0.0.1:5055>.

### 2.3 Linked account (a second account for the second bot)

**Why:** IBKR allows only one paper account per account, and nets each contract into one position.
WTA and Supertrend both trade MNQ/MES, so they need **two accounts**. Supertrend refuses to start
on WTA's account unless `AllowSharedAccount = true`, which is not recommended.

1. Log in to **Client Portal** with the **live** username. Do this **outside market hours**,
   because logging in takes market data away from a running bot.
2. Open **Settings → Account Settings** and find **Open a Linked Account** (also labelled
   *Add Account* / *Additional Account* in some portal versions).
3. Pick the account type (individual, same owner) and complete the application. Most details are
   copied from the existing account. Approval can take one or more business days.
4. When the linked account is approved, log in to Client Portal **as the linked account's user**.
   Create its **paper trading account** (2.1). Note its paper username and `DU…` ID. Ours is
   **DUR344341**.
5. Set up **market data** for the linked account's user (2.2 A–B). Check that **CME Real-Time**
   is listed for that user, and enable **sharing with paper**.
6. Put the new account in `Supertrend-Bot-IBKR.cfg`:

   ```ini
   [IBKR]
   PaperAccountId = DUR344341
   PaperPort = 4004          ; its own Gateway — see Part 3
   AllowSharedAccount = false
   ```

If the linked account shares one login with the main account, a single Gateway lists both `DU…`
accounts after a re-login, and you can leave `PaperPort` at 4002. When the linked account has
**its own username**, as ours does, it needs its **own Gateway** on its own port (Part 3).

---

## Part 3 — IB Gateway configuration (one per username)

Start IB Gateway, choose **IB API** and **Paper Trading**, and log in with the paper username.
Then open **Configure → Settings → API → Settings**:

| Setting | WTA Gateway | Supertrend Gateway |
|---|---|---|
| Enable ActiveX and Socket Clients | ✅ | ✅ |
| **Socket port** | **4002** | **4004** (must differ: two Gateways can't share a port) |
| **Read-Only API** | ☐ **unticked** | ☐ **unticked** |
| Trusted IPs | 127.0.0.1 | 127.0.0.1 |

Click **Apply → OK**.

Also check these:
- **Paper disclaimer.** On the first API connection, a paper Gateway may show a notice (error
  `10141`). Accept it in the Gateway window.
- **Daily restart.** In **Configure → Settings → Lock and Exit**, set the auto-restart time. Pick
  one outside 09:30–16:15 ET, e.g. 23:45. The bots reconnect automatically every 30 seconds
  (`ReconnectSeconds`).

Check that a Gateway is listening, in PowerShell:

```powershell
Get-NetTCPConnection -State Listen | Where-Object LocalPort -in 4002,4004
```

---

## Part 4 — Email reports

At the 16:15 ET flatten, each bot emails its daily report with that day's trade log attached.

- The sender and Gmail **app password** are read at run time from
  `[Email] CredentialsFrom = C:\Projects\AI-Trading\WTA-Oanda\WTA-Bot-OANDA.cfg`. The password lives
  in one place only; don't copy it into these cfgs.
- Precedence: `[Email] AppPassword` → env `WTA_IBKR_EMAIL_PASSWORD` → `CredentialsFrom`.
- Recipient: `[Email] ReceiveEmailTo`.
- Supertrend inherits all of `[Email]` from `WTA-Bot-IBKR.cfg`.

---

## Part 5 — Verify before trading (read-only checks)

Run these with both Gateways logged in. They read data and **place no orders**:

```bat
cd /d C:\Projects\AI-Trading\WTA-IBKR
C:\Projects\b-team\ibkr_mcp_server\venv\Scripts\python.exe WTA-Bot-IBKR.py --paper --status
C:\Projects\b-team\ibkr_mcp_server\venv\Scripts\python.exe Supertrend-Bot-IBKR.py --paper --signals
```

Expect:
- `✅ IBKR PAPER connected — account DUR342638` (WTA) / `DUR344341` (Supertrend)
- `MNQ -> MNQZ6 quarterly ...` and `MES -> MESZ6 quarterly ...`
- `NetLiq ...`
- For Supertrend: each contract's trend (UP/DOWN) and recent flips.
- **No** `321` (Read-Only), `354` (not subscribed), `162`/`10197` (competing session).

Then follow the **Quickstart Guide** to start the bots.

---

## Troubleshooting

| Message in the log | Cause | Fix |
|---|---|---|
| `502 Couldn't connect to TWS` / "not accepting API connections" | Gateway not running, wrong port, or socket clients off | Start/log in the Gateway; check the port (Part 3) |
| `321 ... API interface is currently in Read-Only mode` | Read-Only API ticked | Untick it in the Gateway API settings (no bot restart needed) |
| `354 Requested market data is not subscribed` / `No bid/ask` | No CME subscription, or not shared with paper | Part 2.2, then restart that Gateway |
| `162 ... connected from a different IP address` / `10197 competing live session` | Same username logged in elsewhere | Log out of Client Portal / Mobile / TWS for that username |
| `Account DU… is not on this Gateway login` | The bot is pointed at the wrong Gateway | Check `PaperPort` / `PaperAccountId`, or re-log the Gateway |
| `10141` paper disclaimer | First API use of a paper login | Accept the notice in the Gateway window |
| Supertrend exits with code 4 "shared account" | Supertrend pointed at WTA's account | Give it its linked account (Part 2.3) |
| Bash `python` → `No module named 'numpy'` | Wrong interpreter | Use the venv python (above) or the `.bat` |
