@echo off
REM WTA-Bot on IBKR via IB Gateway — LIVE (port 4001). REAL MONEY.
REM Sends nothing unless [IBKR] AllowLiveOrders = true in WTA-Bot-IBKR.cfg.
call C:\Projects\b-team\ibkr_mcp_server\venv\Scripts\activate.bat
cd /d C:\Projects\AI-Trading\WTA-IBKR
python C:\Projects\AI-Trading\WTA-IBKR\WTA-Bot-IBKR.py --live %*
