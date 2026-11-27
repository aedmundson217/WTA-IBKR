@echo off
REM ORB-Botv2-IBKR — ORB v2 (range-stop opening-range breakout) on MNQ / MES via IB Gateway — PAPER. Extra args pass through, e.g. --dry-run
call C:\Projects\b-team\ibkr_mcp_server\venv\Scripts\activate.bat
cd /d C:\Projects\AI-Trading\WTA-IBKR
python C:\Projects\AI-Trading\WTA-IBKR\ORB-Botv2-IBKR.py --paper %*
