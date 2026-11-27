@echo off
REM ORB-Bot2-IBKR (ORB-Bot-IBKR + dollar trail) on MNQ / MES via IB Gateway — PAPER (4006). Extra args pass through, e.g. --dry-run
REM Do NOT run at the same time as ORB-Bot-IBKR (same account, clientId and trade book).
call C:\Projects\b-team\ibkr_mcp_server\venv\Scripts\activate.bat
cd /d C:\Projects\AI-Trading\WTA-IBKR
python C:\Projects\AI-Trading\WTA-IBKR\ORB-Bot2-IBKR.py --paper %*
