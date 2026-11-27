@echo off
REM ORB-Botv3-IBKR (ORB-Botv2-IBKR + dollar trail) on MNQ / MES via IB Gateway — PAPER (4008). Extra args pass through, e.g. --dry-run
REM Do NOT run at the same time as ORB-Botv2-IBKR (same account, clientId and trade book).
call C:\Projects\b-team\ibkr_mcp_server\venv\Scripts\activate.bat
cd /d C:\Projects\AI-Trading\WTA-IBKR
python C:\Projects\AI-Trading\WTA-IBKR\ORB-Botv3-IBKR.py --paper %*
