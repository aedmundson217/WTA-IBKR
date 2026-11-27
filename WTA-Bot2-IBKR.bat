@echo off
REM WTA-Bot2-IBKR (WTA-Bot-IBKR + dollar trail) on MNQ / MES via IB Gateway — PAPER (4002). Extra args pass through, e.g. --dry-run
REM Do NOT run at the same time as WTA-Bot-IBKR (same account, clientId and trade book).
call C:\Projects\b-team\ibkr_mcp_server\venv\Scripts\activate.bat
cd /d C:\Projects\AI-Trading\WTA-IBKR
python C:\Projects\AI-Trading\WTA-IBKR\WTA-Bot2-IBKR.py --paper %*
