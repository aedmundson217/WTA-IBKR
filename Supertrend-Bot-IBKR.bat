@echo off
REM Supertrend-Bot-IBKR — MNQ / MES via IB Gateway — PAPER. Extra args pass through, e.g. --dry-run
call C:\Projects\b-team\ibkr_mcp_server\venv\Scripts\activate.bat
cd /d C:\Projects\AI-Trading\WTA-IBKR
python C:\Projects\AI-Trading\WTA-IBKR\Supertrend-Bot-IBKR.py --paper %*
