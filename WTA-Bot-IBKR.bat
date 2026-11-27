@echo off
REM WTA-Bot on IBKR via IB Gateway — PAPER (port 4002). Extra args pass through, e.g. --dry-run
call C:\Projects\b-team\ibkr_mcp_server\venv\Scripts\activate.bat
cd /d C:\Projects\AI-Trading\WTA-IBKR
python C:\Projects\AI-Trading\WTA-IBKR\WTA-Bot-IBKR.py --paper %*
