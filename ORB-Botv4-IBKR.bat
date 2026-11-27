@echo off
REM ORB-Botv4-IBKR (ORB-Botv3 on the ASIAN session only) on MNQ / MES via IB Gateway — PAPER. Extra args pass through, e.g. --dry-run
REM Its OWN account + Gateway: set [IBKR] PaperAccountId / PaperPort in ORB-Botv4-IBKR.cfg first (it refuses to start otherwise).
REM Shares nothing with ORB-Botv2 / ORB-Botv3 (own clientId 54, trade book, state, logs) — can run alongside them.
call C:\Projects\b-team\ibkr_mcp_server\venv\Scripts\activate.bat
cd /d C:\Projects\AI-Trading\WTA-IBKR
python C:\Projects\AI-Trading\WTA-IBKR\ORB-Botv4-IBKR.py --paper %*
