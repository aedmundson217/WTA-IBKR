@echo off
REM ICT-Silver-Bullet — ICT NY-AM Silver Bullet + SMT on MNQ / MES via IB Gateway — PAPER ONLY.
REM Active 09:30-16:00 ET, closes out at 16:00 ET and sends the daily report. Extra args pass through, e.g. --dry-run
call C:\Projects\b-team\ibkr_mcp_server\venv\Scripts\activate.bat
cd /d C:\Projects\AI-Trading\WTA-IBKR
python C:\Projects\AI-Trading\WTA-IBKR\ICT-Silver-Bullet.py --paper %*
