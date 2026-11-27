@echo off
REM ORB-Botv2-IBKR — MNQ / MES via IB Gateway — LIVE. REAL MONEY.
REM Sends nothing unless [IBKR] AllowLiveOrders = true.
call C:\Projects\b-team\ibkr_mcp_server\venv\Scripts\activate.bat
cd /d C:\Projects\AI-Trading\WTA-IBKR
python C:\Projects\AI-Trading\WTA-IBKR\ORB-Botv2-IBKR.py --live %*
